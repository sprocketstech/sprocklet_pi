"""A simulated chain: cogs as the firmware behaves. Port of esphome-sprocklets/tests/chain_test.cpp."""
from __future__ import annotations

from typing import List, Optional

from sprocklet_pi.chain import ChainPort
from sprocklet_pi.protocol import PROGRAM_ADDRESS


class Clock:
    def __init__(self, start: int = 0):
        self.now = start


class SimCog:
    """Boots when its CPGM goes high, listens at PROGRAM_ADDRESS, releases the next once it has an address."""

    def __init__(self, device_id: int = 0xDEAD, version: int = 1):
        self.id = device_id
        self.version = version
        self.plugged = True
        self.powered = False
        self.hung = False
        self.address = 0
        self.boot_at = 0
        self.registers = {}  # register -> byte, for everything above the header


class SimChain(ChainPort):
    def __init__(self, clock: Clock, plugged: int = 0, device_id: int = 0xDEAD):
        self.clock = clock
        self.cogs: List[SimCog] = [SimCog(device_id) for _ in range(plugged)]
        self.pin = False
        self.resets = 0
        self.glitches = 0  # this many transactions fail
        self.writes = []   # (address, register, bytes) for every acknowledged write

    def settle(self) -> None:
        now = self.clock.now
        upstream = self.pin
        for c in self.cogs:
            run = upstream and c.plugged
            if run and not c.powered:
                c.boot_at = now + 5
                c.address = 0
                c.registers = {}
            if not run:
                c.address = 0
            c.powered = run
            upstream = run and c.address != 0

    def at(self, a: int) -> Optional[SimCog]:
        self.settle()
        if self.glitches > 0:
            self.glitches -= 1
            return None
        found = None
        for c in self.cogs:
            if (c.powered and not c.hung and self.clock.now >= c.boot_at
                    and (c.address if c.address else PROGRAM_ADDRESS) == a):
                assert found is None, "two cogs on one address"
                found = c
        return found

    def cpgm(self, high: bool) -> None:
        if not high:
            self.resets += 1
            for c in self.cogs:
                c.hung = False
        self.pin = high
        self.settle()

    def write(self, address: int, register: int, data: bytes) -> bool:
        c = self.at(address)
        if c is None:
            return False
        if address == PROGRAM_ADDRESS and register == 0xFF:
            c.address = data[0]
            self.settle()
        else:
            for i, b in enumerate(data):
                c.registers[register + i] = b
        self.writes.append((address, register, bytes(data)))
        return True

    def read(self, address: int, register: int, count: int) -> Optional[bytes]:
        c = self.at(address)
        if c is None:
            return None
        if register == 0xFF:
            return bytes([c.address])
        header = c.id.to_bytes(2, "big") + c.version.to_bytes(2, "big") + bytes([c.address])
        return bytes(header[register + i] if register + i < 5 else c.registers.get(register + i, 0)
                     for i in range(count))

    def brownout(self, i: int) -> None:
        self.cogs[i].powered = False
        self.cogs[i].address = 0
        self.settle()
