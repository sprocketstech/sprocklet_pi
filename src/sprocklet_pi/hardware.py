"""The C-RPI-01 board on Linux: I2C through i2c-dev, CPGM through the GPIO character device.

Pins (sprocklets_spec/hardware/controllers.md#c-rpi-01--raspberry-pi-adapter): SDA=GPIO2, SCL=GPIO3 (I2C bus 1),
CPGM=GPIO4.
"""
from __future__ import annotations

import errno
import glob
import threading
import time
from typing import Optional, Union

from .chain import ChainPort
from .protocol import MAX_WRITE_BYTES

DEFAULT_BUS = 1
DEFAULT_CPGM = "GPIO4"
TRANSACTION_GAP_S = 0.001  # as esphome-sprocklets: give the cog's USI time between transactions
# No acknowledge, or the bus timed out: the cog isn't there (yet). EREMOTEIO (121) is Linux only.
_NO_ANSWER = (getattr(errno, "EREMOTEIO", 121), errno.ENXIO, errno.EIO, errno.ETIMEDOUT, errno.EAGAIN)


class I2CBus:
    """All calls return None/False when the cog doesn't answer. Values are big-endian on the bus.

    bus: the number of /dev/i2c-N. Bus 1 is the Pi's hardware I2C on GPIO2/3; an i2c-gpio overlay on the
    same pins gets another number (see the README).
    """

    def __init__(self, bus: int = DEFAULT_BUS, smbus=None):
        if smbus is None:
            from smbus2 import SMBus  # Linux only, so imported here
            smbus = SMBus(bus)
        self._bus = smbus
        self._lock = threading.RLock()

    def close(self) -> None:
        self._bus.close()

    def write(self, address: int, register: int, data: bytes) -> bool:
        """Consecutive registers from `register`, split into transactions the cog's buffer can hold."""
        from smbus2 import i2c_msg
        ok = True
        with self._lock:
            for i in range(0, len(data), MAX_WRITE_BYTES):
                chunk = bytes([register + i]) + bytes(data[i:i + MAX_WRITE_BYTES])
                ok = self._transfer(i2c_msg.write(address, chunk)) and ok
                time.sleep(TRANSACTION_GAP_S)
        return ok

    def read(self, address: int, register: int, count: int) -> Optional[bytes]:
        """One byte per read transaction: the cog prepares only one, then moves to the next register."""
        from smbus2 import i2c_msg
        out = bytearray()
        with self._lock:
            for i in range(count):
                msg = i2c_msg.read(address, 1)
                if i == 0:
                    ok = self._transfer(i2c_msg.write(address, [register]), msg)  # repeated start
                else:
                    ok = self._transfer(msg)
                if not ok:
                    time.sleep(TRANSACTION_GAP_S)
                    return None
                out += bytes(list(msg))
            time.sleep(TRANSACTION_GAP_S)
        return bytes(out)

    def _transfer(self, *msgs) -> bool:
        try:
            self._bus.i2c_rdwr(*msgs)
            return True
        except OSError as e:
            if e.errno in _NO_ANSWER:
                return False
            raise


class CpgmPin:
    """CPGM output through libgpiod. Works with the gpiod Python bindings v2 (pip `gpiod`) and v1
    (Raspberry Pi OS package python3-libgpiod).

    line: a GPIO line name such as "GPIO4" (found on whichever /dev/gpiochip* has it; on a Pi 5 that is the
    RP1 chip), or "CHIP:OFFSET" such as "/dev/gpiochip0:4".
    """

    def __init__(self, line: Union[str, int] = DEFAULT_CPGM, consumer: str = "sprocklet"):
        import gpiod
        self._gpiod = gpiod
        if isinstance(line, int):
            line = "GPIO%d" % line
        chip, offset = self._find(line)
        if hasattr(gpiod, "request_lines"):  # v2
            from gpiod.line import Direction, Value
            self._value = Value
            self._request = gpiod.request_lines(chip, consumer=consumer, config={
                offset: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE)})
            self._offset = offset
            self._v2 = True
        else:  # v1
            self._line = gpiod.Chip(chip).get_line(offset)
            self._line.request(consumer=consumer, type=gpiod.LINE_REQ_DIR_OUT, default_vals=[0])
            self._v2 = False

    def _find(self, line: str):
        if ":" in line:
            chip, offset = line.rsplit(":", 1)
            return chip, int(offset)
        for chip in sorted(glob.glob("/dev/gpiochip*")):
            try:
                if hasattr(self._gpiod, "request_lines"):
                    with self._gpiod.Chip(chip) as c:
                        return chip, c.line_offset_from_id(line)
                found = self._gpiod.Chip(chip).find_line(line)
                if found is not None:
                    return chip, found.offset()
            except (OSError, ValueError):
                continue
        raise OSError("no GPIO line named %r; give it as CHIP:OFFSET" % line)

    def set(self, high: bool) -> None:
        if self._v2:
            self._request.set_value(self._offset, self._value.ACTIVE if high else self._value.INACTIVE)
        else:
            self._line.set_value(1 if high else 0)

    def close(self) -> None:
        if self._v2:
            self._request.release()
        else:
            self._line.release()


class PiBoard(ChainPort):
    """The controller board: where the bus and CPGM are."""

    def __init__(self, bus: Union[int, I2CBus] = DEFAULT_BUS, cpgm: Union[str, int, CpgmPin] = DEFAULT_CPGM):
        self.bus = bus if isinstance(bus, I2CBus) else I2CBus(bus)
        self.pin = cpgm if isinstance(cpgm, CpgmPin) else CpgmPin(cpgm)

    def cpgm(self, high: bool) -> None:
        self.pin.set(high)

    def write(self, address: int, register: int, data: bytes) -> bool:
        return self.bus.write(address, register, data)

    def read(self, address: int, register: int, count: int) -> Optional[bytes]:
        return self.bus.read(address, register, count)

    def close(self) -> None:
        self.bus.close()
        self.pin.close()
