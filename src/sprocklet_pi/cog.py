"""The controller side of one cog.

Sprocklet is a port of esphome-sprocklets/components/sprocklet/Sprocklet.h: what the Chain needs from a cog.
Cog drives any cog from its register map, by register name.

Threads: Controller runs the chain and all bus traffic for settings in its own thread. Cog.set() and
Cog.release() only record what to do; that thread sends it.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from .registers import Register, RegisterMap, Registry, default_registry

log = logging.getLogger("sprocklet")

Listener = Callable[["Cog", str, int, Optional[int]], None]


class DirtyValue:
    """A value that has to reach a cog. It stays dirty until clean() confirms it got there."""

    __slots__ = ("value", "dirty")

    def __init__(self, value: int, dirty: bool = True):
        self.value = value
        self.dirty = dirty

    def set(self, value: int) -> bool:
        # Setting the same value again must not drop an earlier change that wasn't sent yet.
        changed = value != self.value
        self.dirty = self.dirty or changed
        self.value = value
        return changed


class Sprocklet:
    def __init__(self, position: int, name: Optional[str] = None):
        self.position = position
        self.name = name or "cog%d" % position
        self.address: Optional[int] = None
        self.version = 0  # last version read from the cog; 0 = none yet
        self._held = False
        self._bus_failed = False

    @property
    def addressed(self) -> bool:
        return self.address is not None

    @property
    def device_id(self) -> int:
        raise NotImplementedError

    def attach(self, address: int, held: bool) -> None:
        """The cog answers at this address and has its default settings: send all of ours.
        With held, send only what turns its load off (it was stuck in a reset loop)."""
        self.address = address
        self._held = held
        self._bus_failed = False
        if held:
            self._on_load_off()
        else:
            self._on_restore()

    def detach(self) -> None:
        """The cog stopped answering."""
        self.address = None
        self._bus_failed = False
        self._on_detach()

    @property
    def held(self) -> bool:
        return self._held

    def release(self) -> None:
        if self._held:
            self._held = False
            if self.addressed:
                self._on_restore()

    @property
    def bus_failed(self) -> bool:
        """A transaction with this cog failed since the last call to clear_bus_failure()."""
        return self._bus_failed

    def clear_bus_failure(self) -> None:
        self._bus_failed = False

    def check(self, ok):
        """Pass every bus result through here, so the controller checks the chain after a failure."""
        self._bus_failed = self._bus_failed or ok is None or ok is False
        return ok

    def use_version(self, version: int) -> bool:
        """The cog runs firmware with this device_version. False if we don't know its registers."""
        self.version = version
        return self._select_registers(version)

    def poll(self) -> None:
        """Called about twice a second while the cog is addressed."""

    def sync(self) -> None:
        """Send whatever is still waiting to be sent."""

    @property
    def writable(self) -> bool:
        return self.addressed and not self._held

    def _select_registers(self, version: int) -> bool:
        raise NotImplementedError

    def _on_restore(self) -> None:
        raise NotImplementedError

    def _on_load_off(self) -> None:
        raise NotImplementedError

    def _on_detach(self) -> None:
        pass


class Cog(Sprocklet):
    """Any cog, driven by name from its register map.

    settings: register name -> value (a number, or one of the register's named values). They are sent when
    the cog is addressed, again whenever it resets, and whenever they change.
    Command registers (e.g. forget on G-DST-01) are not settings: set() sends them once, and never again.
    """

    #: Settings that turn the cog's load off, written instead of the settings while the cog is held after
    #: a reset loop.
    LOAD_OFF: Dict[str, int] = {}
    #: Settings sent before the others, in this order.
    FIRST: Sequence[str] = ()
    #: Writable registers the cog may also change itself (e.g. from its switch); polled like status.
    WATCH: Sequence[str] = ()
    #: Registers of more than one byte that the cog may change while they are read, but not again soon after.
    REREAD: Sequence[str] = ()
    #: Commands wait until the cog has had its address for this long: G-DST-01 ignores them for 5 s by its own
    #: clock, which may be 10 % slow.
    COMMAND_DELAY_S = 6.0

    def __init__(self, position: int, board: str, name: Optional[str] = None,
                 settings: Optional[Dict[str, Any]] = None, registry: Optional[Registry] = None):
        super().__init__(position, name)
        self.board = board
        self.registry = registry or default_registry()
        self._maps = self.registry.maps_for(board)
        self.map: RegisterMap = self._maps[max(self._maps)]
        self.port = None  # the ChainPort; set by Controller
        self._lock = threading.RLock()
        self._settings: Dict[str, DirtyValue] = {}
        self._values: Dict[str, int] = {}  # last values read by poll()
        self._listeners: List[Listener] = []
        self._release_requested = False
        self._commands: List[Tuple[str, int]] = []  # waiting to be sent, in order
        self._restored_at = 0.0
        for k, v in (settings or {}).items():
            self.set(k, v)

    @property
    def device_id(self) -> int:
        return self.map.device_id

    def _select_registers(self, version: int) -> bool:
        m = self._maps.get(version)
        if m is not None:
            self.map = m
        return m is not None

    # ---- settings -------------------------------------------------------------------------------------

    def set(self, name: str, value: Any) -> None:
        """Change a setting, or give a command. It reaches the cog from the controller's thread.

        A command is sent once. If the cog resets first, it is dropped. Raises IOError if the cog can't take
        one now."""
        reg = self.map.register(name)
        if reg.readonly or reg.header:
            raise ValueError("%s: %s is read-only" % (self.board, name))
        number = reg.encode(value)
        if reg.command:
            self._command(name, number)
            return
        with self._lock:
            dv = self._settings.get(name)
            if dv is None:
                self._settings[name] = DirtyValue(number)
                changed = True
            else:
                changed = dv.set(number)
            if changed and self.held:
                self._release_requested = True  # the user changed something: try again

    def _command(self, name: str, number: int) -> None:
        if self.port is None:
            raise ValueError("%s: %s is a command, not a setting; send it with set() while the chain runs"
                             % (self.board, name))
        with self._lock:
            if not self.writable:
                raise IOError("%s (position %d) can't take a command now" % (self.name, self.position))
            if (name, number) not in self._commands:
                self._commands.append((name, number))

    def _drop_commands(self) -> None:
        with self._lock:
            for name, number in self._commands:
                log.warning("%s (position %d) reset: %s = %d was not sent", self.name, self.position, name, number)
            self._commands.clear()

    def _send_commands(self) -> None:
        if time.monotonic() - self._restored_at < self.COMMAND_DELAY_S:
            return
        while self._commands:
            name, number = self._commands[0]
            reg = self.map.get(name)
            if reg is not None and not self._write(reg, number):
                return  # try again, unless the chain finds that the cog has reset
            self._commands.pop(0)

    def setting(self, name: str) -> Optional[int]:
        with self._lock:
            dv = self._settings.get(name)
            return None if dv is None else dv.value

    def settings(self) -> Dict[str, int]:
        with self._lock:
            return {k: v.value for k, v in self._settings.items()}

    def pending(self) -> bool:
        """Something is waiting to be sent."""
        with self._lock:
            return self._release_requested or bool(self._commands) or any(v.dirty for v in self._settings.values())

    def take_release_request(self) -> bool:
        with self._lock:
            r, self._release_requested = self._release_requested, False
            return r

    # ---- status ---------------------------------------------------------------------------------------

    def value(self, name: str) -> Optional[int]:
        """Last value of a status register (or a WATCH register) read by polling; None before the first."""
        return self._values.get(name)

    def on_change(self, listener: Listener) -> None:
        """listener(cog, register name, new value, old value or None). Called from the controller's thread."""
        self._listeners.append(listener)

    def _notify(self, name: str, new: int, old: Optional[int]) -> None:
        for listener in self._listeners:
            try:
                listener(self, name, new, old)
            except Exception:  # a listener must not stop the chain
                log.exception("listener failed")

    # ---- bus ------------------------------------------------------------------------------------------

    def read(self, name: str) -> int:
        """Read a register now. Raises IOError if the cog doesn't answer."""
        if not self.addressed:
            raise IOError("%s (position %d) is not addressed" % (self.name, self.position))
        reg = self.map.register(name)
        data = self._read(reg)
        if data is None:
            raise IOError("%s (position %d) did not answer" % (self.name, self.position))
        return reg.from_bytes(data)

    def _read(self, reg: Register) -> Optional[bytes]:
        data = self.check(self.port.read(self.address, reg.number, reg.size))
        if reg.name not in self.REREAD:
            return data
        # The bytes come in separate transactions. The high byte read again shows a change in between; the
        # next read is then good.
        while data is not None:
            again = self.check(self.port.read(self.address, reg.number, 1))
            if again is None:
                return None
            if again[0] == data[0]:
                return data
            data = self.check(self.port.read(self.address, reg.number, reg.size))
        return None

    def _write(self, reg: Register, number: int) -> bool:
        return bool(self.check(self.port.write(self.address, reg.number, reg.to_bytes(number))))

    def _publish(self, name: str) -> None:
        dv = self._settings.get(name)
        if dv is None or not dv.dirty:
            return
        reg = self.map.get(name)
        if reg is None:
            dv.dirty = False  # this firmware version doesn't have it
            return
        if self._write(reg, dv.value):
            dv.dirty = False

    def _order(self) -> List[str]:
        first = [n for n in self.FIRST if n in self._settings]
        return first + [n for n in self._settings if n not in first]

    def sync(self) -> None:
        if not self.writable:
            return
        with self._lock:
            for name in self._order():
                self._publish(name)
            self._send_commands()

    def _polled(self) -> Iterator[Register]:
        """The registers to poll. Each is read before the next one is asked for."""
        yield from self.map.status()
        yield from (r for r in (self.map.get(n) for n in self.WATCH) if r is not None)

    def poll(self) -> None:
        if not self.writable or self.bus_failed:
            return
        for reg in self._polled():
            data = self._read(reg)
            if data is None:
                return  # the chain checks the cog next
            new = reg.from_bytes(data)
            old = self._values.get(reg.name)
            self._values[reg.name] = new
            if reg.name in self.WATCH:
                with self._lock:
                    dv = self._settings.get(reg.name)
                    if dv is not None:
                        if dv.dirty:
                            continue  # ours is on its way
                        if old is None:
                            old = dv.value  # first read: compare with what we sent
                        dv.value = new  # changed on the cog itself: keep it, don't send it back
            if new != old:
                self._notify(reg.name, new, old)

    def _on_restore(self) -> None:
        with self._lock:
            self._drop_commands()  # meant for the cog as it was before
            self._restored_at = time.monotonic()
            for dv in self._settings.values():
                dv.dirty = True
        self.sync()

    def _on_detach(self) -> None:
        self._drop_commands()

    def _on_load_off(self) -> None:
        self._drop_commands()
        for name, value in self.LOAD_OFF.items():
            reg = self.map.get(name)
            if reg is not None:
                self._write(reg, value)

    def __repr__(self) -> str:
        return "<%s %s position=%d address=%s>" % (
            self.board, self.name, self.position, "-" if self.address is None else "0x%02x" % self.address)
