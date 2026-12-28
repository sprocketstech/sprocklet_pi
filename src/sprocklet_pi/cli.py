"""The `sprocklet` command.

    sprocklet scan                       reset the chain, address every cog, list them
    sprocklet get POSITION [REGISTER...] read registers of an addressed cog (all if none given)
    sprocklet set POSITION REGISTER VALUE
    sprocklet run CONFIG.yaml            run a configured chain: settings, monitoring, recovery, faults
    sprocklet maps [BOARD]               list the register maps this package knows
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from typing import List, Optional

from . import __version__
from .protocol import address_of
from .registers import RegisterMap, default_registry


def _port(args):
    from .hardware import PiBoard
    return PiBoard(args.bus, args.cpgm)


def _bus(args):
    from .hardware import I2CBus
    return I2CBus(args.bus)


def _identify(bus, position: int) -> RegisterMap:
    from .protocol import DEVICE_ID_REGISTER, DEVICE_VERSION_REGISTER, SET_ADDRESS_REGISTER
    address = address_of(position)
    a = bus.read(address, SET_ADDRESS_REGISTER, 1)
    if a is None or a[0] != address:
        raise SystemExit("no cog answers at 0x%02x (position %d). Run `sprocklet scan` first." % (address, position))
    device_id = int.from_bytes(bus.read(address, DEVICE_ID_REGISTER, 2) or b"\0\0", "big")
    version = int.from_bytes(bus.read(address, DEVICE_VERSION_REGISTER, 2) or b"\0\0", "big")
    rmap = default_registry().find(device_id, version)
    if rmap is None:
        raise SystemExit("cog at position %d: device 0x%04x version %d has no register map" % (position, device_id, version))
    return rmap


def cmd_scan(args) -> int:
    from .discover import discover
    port = _port(args)
    try:
        found = discover(port)
    finally:
        port.close()
    if not found:
        print("no cogs found")
        return 1
    print("pos  addr  device  version  board")
    for f in found:
        board = f.board or "unknown device"
        if f.board and not f.known_version:
            board += " (no register map for this version)"
        print("%3d  0x%02x  0x%04x  %7d  %s" % (f.position, f.address, f.device_id, f.version, board))
    print("\nIn a configuration, list them in this order.")
    return 0


def cmd_get(args) -> int:
    bus = _bus(args)
    try:
        rmap = _identify(bus, args.position)
        names = args.registers or rmap.names()
        address = address_of(args.position)
        for name in names:
            reg = rmap.register(name)
            data = bus.read(address, reg.number, reg.size)
            value = "no answer" if data is None else reg.describe(reg.from_bytes(data))
            print("%-20s %s" % (name, value))
    finally:
        bus.close()
    return 0


def cmd_set(args) -> int:
    bus = _bus(args)
    try:
        rmap = _identify(bus, args.position)
        reg = rmap.register(args.register)
        if reg.readonly or reg.header:
            raise SystemExit("%s is read-only" % args.register)
        number = reg.encode(args.value)
        if not bus.write(address_of(args.position), reg.number, reg.to_bytes(number)):
            raise SystemExit("the cog did not acknowledge the write")
        print("%s = %s" % (reg.name, reg.describe(number)))
    finally:
        bus.close()
    return 0


def cmd_run(args) -> int:
    from .config import controller_from_file
    ctl = controller_from_file(args.config)
    log = logging.getLogger("sprocklet")

    def changed(cog, name, new, old):
        reg = cog.map.get(name)
        log.info("%s (cog %d) %s = %s", cog.name, cog.position, name, reg.describe(new) if reg else new)

    for cog in ctl.cogs:
        cog.on_change(changed)
    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    with ctl:
        if ctl.wait_settled(5):
            for cog in ctl.cogs:
                log.info("cog %d %s: %s", cog.position, cog.name, ctl.status(cog.position))
        done.wait()
    return 0


def cmd_maps(args) -> int:
    reg = default_registry()
    boards = [args.board] if args.board else reg.boards()
    for board in boards:
        for version, rmap in sorted(reg.maps_for(board).items()):
            print("%s v%d (device 0x%04x)" % (board, version, rmap.device_id))
            if args.board:
                for r in sorted(rmap.registers.values(), key=lambda r: r.number):
                    flags = "cmd" if r.command else "ro" if r.readonly else "rw"
                    print("  %3d  %d  %-3s  %-20s %s" % (r.number, r.size, flags, r.name, r.description))
                    if r.values:
                        for k, v in sorted(r.values.items()):
                            print("               %d = %s" % (k, v))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="sprocklet", description="Drive a Sprocklets chain from a Raspberry Pi (C-RPI-01).")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--bus", type=int, default=1, help="I2C bus number, /dev/i2c-N (default 1)")
    p.add_argument("--cpgm", default="GPIO4", help="CPGM line name or CHIP:OFFSET (default GPIO4)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="reset the chain, address every cog, list them").set_defaults(func=cmd_scan)
    g = sub.add_parser("get", help="read registers of an addressed cog")
    g.add_argument("position", type=int)
    g.add_argument("registers", nargs="*")
    g.set_defaults(func=cmd_get)
    s = sub.add_parser("set", help="write one register of an addressed cog")
    s.add_argument("position", type=int)
    s.add_argument("register")
    s.add_argument("value")
    s.set_defaults(func=cmd_set)
    r = sub.add_parser("run", help="run a configured chain")
    r.add_argument("config")
    r.set_defaults(func=cmd_run)
    m = sub.add_parser("maps", help="list the known register maps")
    m.add_argument("board", nargs="?")
    m.set_defaults(func=cmd_maps)

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    try:
        return args.func(args)
    except (KeyError, ValueError) as e:
        print("error: %s" % (e.args[0] if e.args else e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
