"""Runs a configured chain: addressing at start, monitoring, recovery, settings, and fault reporting.

    from sprocklet_pi import Controller, LED5V
    porch = LED5V(0, "porch")
    with Controller([porch]) as ctl:
        porch.on(brightness=128)
        ...

All bus traffic for settings happens in the controller's thread; Cog.set() from any thread is safe.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Union

from .chain import Chain, ChainPort
from .cog import Cog

log = logging.getLogger("sprocklet")


def now_ms() -> int:
    return time.monotonic_ns() // 1_000_000


@dataclass(frozen=True)
class Health:
    """The fault report of sprocklets_spec/protocol/i2c.md#fault-reporting."""
    fault: bool            # a cog is offline, or held in its load-off state after a reset loop
    unstable: bool         # resets in the last hour reached the threshold
    resets_last_hour: int
    detail: str            # e.g. "cog 3: offline"; "OK" when neither fault nor unstable


class Controller:
    def __init__(self, cogs: Sequence[Cog], bus: Union[int, object] = 1, cpgm: Union[str, int] = "GPIO4",
                 reset_threshold: int = 3, port: Optional[ChainPort] = None):
        """cogs: in plug order, position 0 first (the cog plugged into C-RPI-01). Positions must have no gaps.
        port: replaces the Pi hardware (for tests)."""
        for i, cog in enumerate(cogs):
            if cog.position != i:
                raise ValueError("cog %r has position %d, expected %d: list cogs in plug order, without gaps"
                                 % (cog.name, cog.position, i))
        if port is None:
            from .hardware import PiBoard
            port = PiBoard(bus, cpgm)
        self.port = port
        self.cogs: List[Cog] = list(cogs)
        self.chain = Chain(port)
        self.chain.reset_threshold = reset_threshold
        for cog in self.cogs:
            cog.port = port
            self.chain.add(cog)
        self._listeners: List[Callable[[Health], None]] = []
        self._health: Optional[Health] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._settled = threading.Event()

    # ---- lifecycle ------------------------------------------------------------------------------------

    def begin(self, now: Optional[int] = None) -> None:
        """Reset the chain and start addressing. start() does this in its own thread."""
        self.chain.start(now_ms() if now is None else now)

    def step(self, now: Optional[int] = None) -> None:
        """One pass: the chain, then waiting settings. start() calls this in a loop."""
        now = now_ms() if now is None else now
        for cog in self.cogs:
            if cog.take_release_request():
                cog.release()
        self.chain.tick(now)
        if not self.chain.busy():
            for cog in self.cogs:
                if cog.writable and not cog.bus_failed and cog.pending():
                    cog.sync()
            self._report()
        if self.chain.settled():
            self._settled.set()

    def start(self) -> "Controller":
        if self._thread is not None:
            raise RuntimeError("already started")
        self.begin()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="sprocklet", daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:
                log.exception("chain step failed")
                time.sleep(0.1)
            # Addressing retries every 5 ms; otherwise the chain acts every 500 ms at most.
            time.sleep(0.001 if self.chain.busy() else 0.005)

    def stop(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join()
            self._thread = None
        close = getattr(self.port, "close", None)
        if close is not None:
            close()

    def __enter__(self) -> "Controller":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def wait_settled(self, timeout: Optional[float] = None) -> bool:
        """Wait for the first address programming to finish (a few hundred ms for a full chain)."""
        return self._settled.wait(timeout)

    # ---- reporting ------------------------------------------------------------------------------------

    def health(self) -> Health:
        c = self.chain
        return Health(c.fault(), c.unstable(), c.resets_last_hour(), c.detail())

    def status(self, position: int) -> str:
        """online, offline, wrong device or unsupported version; "held" is reported by Health."""
        return self.chain.status(position)

    def on_health(self, listener: Callable[[Health], None]) -> None:
        """Called from the controller's thread whenever the fault report changes."""
        self._listeners.append(listener)

    def _report(self) -> None:
        h = self.health()
        if h == self._health:
            return
        if self._health is None or h.detail != self._health.detail or h.fault != self._health.fault:
            (log.warning if h.fault or h.unstable else log.info)("chain: %s", h.detail)
        self._health = h
        for listener in self._listeners:
            try:
                listener(h)
            except Exception:
                log.exception("health listener failed")
