"""Addresses the cogs, watches for cogs that reset, and brings them back.

A port of esphome-sprocklets/components/sprocklet/Chain.cpp; keep the two in step.
Spec: sprocklets_spec/protocol/i2c.md, "Address programming" and "Monitoring and recovery".
tick() never waits; it does at most a few bus transactions per call. Times are in milliseconds.
"""
from __future__ import annotations

from typing import List, Optional

from .protocol import (ADDRESS_OFFSET, ASSIGN_TIMEOUT_MS, DEVICE_ID_REGISTER, DEVICE_VERSION_REGISTER,
                       PROGRAM_ADDRESS, RESET_LOW_MS, RETRY_MS, SET_ADDRESS_REGISTER)

VERIFY_TRIES = 10
CONFIRM_TRIES = 3
CHECK_MS = 1000
OFFLINE_RETRY_MS = 30000
LOOP_RESETS = 3
LOOP_WINDOW_MS = 60000
HOLD_MS = 600000
HOUR_MS = 3600000
POLL_MS = 500
MAX_RESETS = 60  # enough for any threshold; the oldest are dropped

# States
RESET, ASSIGN, VERIFY, RUN, CONFIRM, SCAN = range(6)

# Cog status
OFFLINE, WRONG_DEVICE, UNKNOWN_VERSION, ONLINE = range(4)
STATUS_NAMES = {OFFLINE: "offline", WRONG_DEVICE: "wrong device", UNKNOWN_VERSION: "unsupported version",
                ONLINE: "online"}


class ChainPort:
    """The wires the chain needs; the board or a test provides them."""

    def cpgm(self, high: bool) -> None:
        raise NotImplementedError

    def write(self, address: int, register: int, data: bytes) -> bool:
        raise NotImplementedError

    def read(self, address: int, register: int, count: int) -> Optional[bytes]:
        """None when the cog doesn't answer."""
        raise NotImplementedError

    def write8(self, address: int, register: int, value: int) -> bool:
        return self.write(address, register, bytes([value]))

    def read8(self, address: int, register: int) -> Optional[int]:
        b = self.read(address, register, 1)
        return None if b is None else b[0]

    def read16(self, address: int, register: int) -> Optional[int]:
        b = self.read(address, register, 2)
        return None if b is None else int.from_bytes(b, "big")


class _Slot:
    __slots__ = ("cog", "status", "recent_resets", "first_reset", "last_reset", "hold")

    def __init__(self, cog):
        self.cog = cog
        self.status = OFFLINE
        self.recent_resets = 0  # at this position, each within LOOP_WINDOW_MS of the first
        self.first_reset = 0
        self.last_reset = 0
        self.hold = False


class Chain:
    def __init__(self, port: ChainPort):
        self._port = port
        self._cogs: List[_Slot] = []
        self._resets: List[int] = []  # times of the reset events in the last hour
        self._last_reset_position = 0
        self.reset_threshold = 3

        self._state = RUN
        self._entered = 0
        self._next_try = 0
        self._tries = 0
        self._index = 0          # cog being worked on
        self._present = 0        # cogs 0 to _present - 1 have an address
        self._reassigned = False
        # Positions below this worked until the current incident; failing to bring one back is worth
        # the one full reset. 0 = used up, or no incident.
        self._reset_below = 0
        self._settled = False
        self._fault = False
        self._last_check = 0
        self._last_poll = 0
        self._last_retry = 0

    # In chain order. Not after start().
    def add(self, cog) -> None:
        self._cogs.append(_Slot(cog))

    @property
    def cogs(self):
        return [s.cog for s in self._cogs]

    def status(self, index: int) -> str:
        return STATUS_NAMES[self._cogs[index].status]

    def busy(self) -> bool:
        """Addressing or recovery is running; call tick() as often as possible."""
        return self._state != RUN

    def settled(self) -> bool:
        """False until the first address programming is done."""
        return self._settled

    def fault(self) -> bool:
        """Valid as of the last time the chain wasn't busy, so a normal recovery doesn't show."""
        return self._fault

    def unstable(self) -> bool:
        return len(self._resets) >= self.reset_threshold

    def resets_last_hour(self) -> int:
        return len(self._resets)

    def _address_of(self, index: int) -> int:
        return ADDRESS_OFFSET + index

    def _answers(self, index: int) -> bool:
        return self._port.read8(self._address_of(index), SET_ADDRESS_REGISTER) == self._address_of(index)

    def _enter(self, state: int, now: int) -> None:
        self._state = state
        self._entered = self._next_try = now
        self._tries = 0

    def start(self, now: int) -> None:
        self._reset_chain(now)

    def _reset_chain(self, now: int) -> None:
        self._detach_from(0)
        self._port.cpgm(False)
        self._enter(RESET, now)

    def _detach_from(self, index: int) -> None:
        for s in self._cogs[index:]:
            s.status = OFFLINE
            s.cog.detach()
        if self._present > index:
            self._present = index

    def _assign(self, index: int, now: int) -> None:
        if index >= len(self._cogs):
            self._finish(now)
            return
        self._index = index
        self._reassigned = False
        self._enter(ASSIGN, now)

    def _assign_failed(self, now: int) -> None:
        if self._index < self._reset_below:
            self._reset_below = 0
            self._reset_chain(now)
            return
        self._finish(now)

    def _identify(self, now: int) -> bool:
        c = self._cogs[self._index]
        device_id = self._port.read16(self._address_of(self._index), DEVICE_ID_REGISTER)
        if device_id is None:
            return False
        version = self._port.read16(self._address_of(self._index), DEVICE_VERSION_REGISTER)
        if version is None:
            return False
        # The next cog is released whatever this one is, so carry on past one we can't use.
        self._present = self._index + 1
        if device_id != c.cog.device_id:
            c.status = WRONG_DEVICE
        elif not c.cog.use_version(version):
            c.status = UNKNOWN_VERSION
        else:
            c.status = ONLINE
            c.cog.attach(self._address_of(self._index), c.hold)
        self._assign(self._index + 1, now)
        return True

    def _finish(self, now: int) -> None:
        self._settled = True
        self._reset_below = 0
        self._last_check = self._last_poll = self._last_retry = now
        self._enter(RUN, now)
        self._update_fault()

    def _reset_detected(self, index: int, now: int) -> None:
        if len(self._resets) >= MAX_RESETS:
            self._resets.pop(0)
        self._resets.append(now)
        c = self._cogs[index]
        self._last_reset_position = c.cog.position

        if c.recent_resets == 0 or now - c.first_reset > LOOP_WINDOW_MS:
            c.recent_resets = 0
            c.first_reset = now
        c.recent_resets += 1
        c.last_reset = now
        # The user may have released it already; a new loop holds it again.
        c.hold = c.cog.held or c.recent_resets >= LOOP_RESETS

        self._reset_below = self._present
        self._detach_from(index)
        self._assign(index, now)

    def _update_fault(self) -> None:
        self._fault = any(s.status != ONLINE or s.cog.held for s in self._cogs)

    def _run(self, now: int) -> None:
        for c in self._cogs:
            if c.hold and not c.cog.held and c.status == ONLINE:
                c.hold = False  # released by the user
                c.recent_resets = 0
            if c.hold and now - c.last_reset >= HOLD_MS:
                c.hold = False
                c.recent_resets = 0
                c.cog.release()
        self._update_fault()

        for i in range(self._present):
            if self._cogs[i].cog.bus_failed:
                self._index = i
                self._enter(CONFIRM, now)
                return

        if self._present > 0 and now - self._last_check >= CHECK_MS:
            self._last_check = now
            # Any reset in the chain also resets the last cog.
            self._index = self._present - 1
            if not self._answers(self._index):
                self._enter(CONFIRM, now)
                self._next_try = now + RETRY_MS
                return

        if self._present < len(self._cogs) and now - self._last_retry >= OFFLINE_RETRY_MS:
            self._last_retry = now
            if self._present == 0:
                self._reset_chain(now)
            else:
                self._assign(self._present, now)
                if self._answers(self._present):
                    self._enter(VERIFY, now)  # it has its address, but we missed the acknowledge
            return

        if now - self._last_poll >= POLL_MS:
            self._last_poll = now
            for c in self._cogs:
                if c.status == ONLINE and not c.cog.bus_failed:
                    c.cog.poll()

    def tick(self, now: int) -> None:
        while self._resets and now - self._resets[0] >= HOUR_MS:
            self._resets.pop(0)
        if self._state == RUN:
            self._run(now)
            return
        if now < self._next_try:
            return
        self._next_try = now + RETRY_MS

        state = self._state
        if state == RESET:
            if now - self._entered >= RESET_LOW_MS:
                self._port.cpgm(True)
                self._assign(0, now)

        elif state == ASSIGN:
            if self._port.write8(PROGRAM_ADDRESS, SET_ADDRESS_REGISTER, self._address_of(self._index)):
                self._enter(VERIFY, now)
            elif now - self._entered >= ASSIGN_TIMEOUT_MS:
                self._assign_failed(now)

        elif state == VERIFY:
            if self._answers(self._index) and self._identify(now):
                return
            self._tries += 1
            if self._tries >= VERIFY_TRIES:
                if self._reassigned:
                    self._assign_failed(now)
                else:
                    self._reassigned = True
                    self._enter(ASSIGN, now)

        elif state == CONFIRM:
            if self._answers(self._index):
                # A glitch: send again what didn't arrive.
                cog = self._cogs[self._index].cog
                self._enter(RUN, now)
                if cog.bus_failed:
                    cog.clear_bus_failure()
                    cog.sync()
            else:
                self._tries += 1
                if self._tries >= CONFIRM_TRIES:
                    self._index = 0
                    self._enter(SCAN, now)

        elif state == SCAN:
            if self._answers(self._index):
                self._index += 1
                if self._index >= self._present:
                    self._enter(RUN, now)  # everything is back
                else:
                    self._enter(SCAN, now)
            else:
                self._tries += 1
                if self._tries > CONFIRM_TRIES:
                    self._reset_detected(self._index, now)

    def detail(self) -> str:
        for c in self._cogs:
            cause = ""
            if c.status == OFFLINE:
                cause = "offline"
            elif c.status == WRONG_DEVICE:
                cause = "wrong device"
            elif c.status == UNKNOWN_VERSION:
                cause = "unsupported version %d" % c.cog.version
            elif c.cog.held:
                cause = "reset loop"
            if self._fault and cause:
                return "cog %d: %s" % (c.cog.position, cause)
        if self.unstable():
            return "cog %d: repeated resets" % self._last_reset_position
        return "OK"
