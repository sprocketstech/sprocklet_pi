"""Cogs with more behaviour than their register map gives. Any other board works as a plain Cog.

Mirrors the ESPHome components in esphome-sprocklets/components/sprocklet_led5v, sprocklet_ledws,
sprocklet_gpio, sprocklet_dht and sprocklet_relay.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple, Type

from .cog import Cog
from .registers import Registry


class LED5V(Cog):
    """G-LED-5V: one 5 V LED (or LED string) with effects and an optional switch."""

    BOARD = "G-LED-5V"
    LOAD_OFF = {"led_state": 0}
    WATCH = ("led_state",)  # the switch action changes it on the cog itself

    def __init__(self, position: int, name: Optional[str] = None, settings: Optional[Dict[str, Any]] = None,
                 registry: Optional[Registry] = None):
        super().__init__(position, self.BOARD, name, settings, registry)

    def _order(self):
        names = list(self._settings)
        order = [n for n in ("effect",) if n in names]
        state = self._settings.get("led_state")
        # Turn off before changing the brightness, so the LED doesn't flash.
        if state is not None and state.value == 0:
            order.append("led_state")
        order += [n for n in ("brightness", "led_state", "sw_action") if n in names and n not in order]
        return order + [n for n in names if n not in order]

    def on(self, brightness: Optional[int] = None) -> None:
        if brightness is not None:
            self.set("brightness", brightness)
        self.set("led_state", 1)

    def off(self) -> None:
        self.set("led_state", 0)

    def effect(self, effect) -> None:
        """A number or a name from the register map, e.g. "A breathe effect"."""
        self.set("effect", effect)


class LEDWS(Cog):
    """G-LED-WS: a WS2812-type strip (up to 70 RGB or 50 RGBW LEDs) with an optional switch.

    Colours go to the strip in the order it expects (often GRB); converting is the host's job.
    """

    BOARD = "G-LED-WS"
    LOAD_OFF = {"led_state": 0}
    WATCH = ("led_state",)
    # Channels per LED decide how the cog reads the pixel bytes, so they go first.
    FIRST = ("led_type", "num_leds", "power_limit")
    # The cog sends a frame to the strip once the bus has been quiet for 5 ms; leave it time for that.
    FRAME_GAP_S = 0.012

    def __init__(self, position: int, name: Optional[str] = None, settings: Optional[Dict[str, Any]] = None,
                 registry: Optional[Registry] = None):
        super().__init__(position, self.BOARD, name, settings, registry)
        self._frame: Optional[bytes] = None
        self._frame_dirty = False
        self._last_frame = 0.0

    @property
    def channels(self) -> int:
        return 4 if self.setting("led_type") == 1 else 3

    @property
    def num_leds(self) -> int:
        n = self.setting("num_leds")
        return 1 if n is None else n  # the firmware default (G-LED-WS.sprk)

    def show(self, pixels: Iterable[int]) -> None:
        """Set every LED: channels bytes per LED, in the strip's order. Turns the strip on if anything is lit."""
        frame = bytes(pixels)
        expected = self.num_leds * self.channels
        if len(frame) != expected:
            raise ValueError("%s: frame has %d bytes, expected %d (%d LEDs x %d channels)"
                             % (self.name, len(frame), expected, self.num_leds, self.channels))
        with self._lock:
            self._frame = frame
            self._frame_dirty = True
            self.set("led_state", 1 if any(frame) else 0)

    def fill(self, color: Sequence[int]) -> None:
        """Every LED the same colour, given in the strip's channel order."""
        if len(color) != self.channels:
            raise ValueError("%s: colour needs %d channels" % (self.name, self.channels))
        self.show(bytes(color) * self.num_leds)

    def pending(self) -> bool:
        with self._lock:
            return self._frame_dirty or super().pending()

    def sync(self) -> None:
        if not self.writable:
            return
        with self._lock:
            for name in self._order():
                if name != "led_state":
                    self._publish(name)
            # A frame before switching on, so the old one doesn't show.
            if (self._frame_dirty and self._frame is not None and not self.bus_failed
                    and time.monotonic() - self._last_frame >= self.FRAME_GAP_S):
                start = self.map.register("pixel_start").number
                if self.check(self.port.write(self.address, start, self._frame)):
                    self._frame_dirty = False
                self._last_frame = time.monotonic()
            self._publish("led_state")

    def _on_restore(self) -> None:
        with self._lock:
            self._frame_dirty = self._frame is not None
        super()._on_restore()


class GPIO01(Cog):
    """G-GPIO-01: two 3.3 V pins, each a digital or analog input or an output; PWM on IO1 only.

    Set io1_mode and io2_mode. Results are in io1_state, io1_count and io1_analog (the same for io2).
    """

    BOARD = "G-GPIO-01"
    LOAD_OFF = {"io1_mode": 0, "io2_mode": 0}
    # Outputs before modes, so a pin starts at the right level.
    FIRST = ("io1_output", "io2_output")
    REREAD = ("io1_analog", "io2_analog")

    def __init__(self, position: int, name: Optional[str] = None, settings: Optional[Dict[str, Any]] = None,
                 registry: Optional[Registry] = None):
        super().__init__(position, self.BOARD, name, settings, registry)


class DHT01(Cog):
    """G-DHT-01: temperature and humidity from a DHT22 or DHT11.

    Set sensor_type to the sensor that is fitted; interval is the time between readings in seconds.
    """

    BOARD = "G-DHT-01"
    REREAD = ("temperature", "humidity")
    STATUS_OK = 1

    def __init__(self, position: int, name: Optional[str] = None, settings: Optional[Dict[str, Any]] = None,
                 registry: Optional[Registry] = None):
        super().__init__(position, self.BOARD, name, settings, registry)

    def _polled(self):
        # Without a good reading the values are 0 or old, so they aren't read. The status comes first.
        for reg in super()._polled():
            if reg.name not in self.REREAD or self.value("status") == self.STATUS_OK:
                yield reg

    def _measured(self, name: str) -> Optional[float]:
        value = self.value(name)
        if not self.addressed or self.value("status") != self.STATUS_OK or value is None:
            return None
        return value / 10

    @property
    def temperature(self) -> Optional[float]:
        """Degrees Celsius, or None without a good reading."""
        return self._measured("temperature")

    @property
    def humidity(self) -> Optional[float]:
        """Relative humidity in %, or None without a good reading."""
        return self._measured("humidity")


class RLY01(Cog):
    """G-RLY-01: two isolated outputs for the inputs of a relay board. Low voltage only, not for mains.

    relay_1 and relay_2 are settings. pulse_1 and pulse_2 are commands, in 0.1 s: set("pulse_1", 5).
    """

    BOARD = "G-RLY-01"
    LOAD_OFF = {"relay_1": 0, "relay_2": 0}
    # No relay before the interlock and the timeout are in place.
    FIRST = ("interlock", "host_timeout")
    # The interlock, the timeout and a pulse switch relays off on the cog itself.
    WATCH = ("relay_1", "relay_2")
    COMMAND_DELAY_S = 0.0

    def __init__(self, position: int, name: Optional[str] = None, settings: Optional[Dict[str, Any]] = None,
                 registry: Optional[Registry] = None):
        super().__init__(position, self.BOARD, name, settings, registry)

    def poll(self) -> None:
        super().poll()
        reg = self.map.get("host_timeout")
        seconds = self.setting("host_timeout")
        if reg is not None and seconds and self.writable and not self.bus_failed:
            self._write(reg, seconds)  # any write tells the cog that we're still here


BOARD_CLASSES: Dict[str, Type[Cog]] = {LED5V.BOARD: LED5V, LEDWS.BOARD: LEDWS, GPIO01.BOARD: GPIO01,
                                         DHT01.BOARD: DHT01, RLY01.BOARD: RLY01}


def make_cog(board: str, position: int, name: Optional[str] = None, settings: Optional[Dict[str, Any]] = None,
             registry: Optional[Registry] = None) -> Cog:
    cls = BOARD_CLASSES.get(board)
    if cls is None:
        return Cog(position, board, name, settings, registry)
    return cls(position, name, settings, registry)
