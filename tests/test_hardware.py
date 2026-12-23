"""I2CBus against a fake smbus2.SMBus: transaction shapes as the cog firmware expects them."""
import errno
import sys
import types

import pytest

if "fcntl" not in sys.modules:
    try:
        import fcntl  # noqa: F401
    except ImportError:  # not Linux: smbus2 needs it only for SMBus, which these tests replace
        sys.modules["fcntl"] = types.SimpleNamespace(ioctl=None)
smbus2 = pytest.importorskip("smbus2")

from sprocklet_pi import hardware  # noqa: E402
from sprocklet_pi.hardware import I2CBus  # noqa: E402


class FakeSMBus:
    def __init__(self, answer=True):
        self.transactions = []
        self.answer = answer
        self.next_byte = 0x41

    def i2c_rdwr(self, *msgs):
        if not self.answer:
            raise OSError(121, "Remote I/O error")
        shape = []
        for m in msgs:
            if m.flags & 1:  # I2C_M_RD
                m.buf[0] = bytes([self.next_byte])
                self.next_byte += 1
                shape.append(("r", m.addr, m.len))
            else:
                shape.append(("w", m.addr, bytes(list(m))))
        self.transactions.append(shape)

    def close(self):
        pass


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(hardware.time, "sleep", lambda s: None)


def test_read_is_one_byte_per_transaction_with_repeated_start_first():
    fake = FakeSMBus()
    bus = I2CBus(smbus=fake)
    assert bus.read(0x10, 0x0E, 3) == b"ABC"
    assert fake.transactions == [
        [("w", 0x10, b"\x0e"), ("r", 0x10, 1)],
        [("r", 0x10, 1)],
        [("r", 0x10, 1)],
    ]


def test_write_splits_into_15_data_bytes_per_transaction():
    fake = FakeSMBus()
    bus = I2CBus(smbus=fake)
    assert bus.write(0x10, 40, bytes(range(32)))
    data = [t[0][2] for t in fake.transactions]
    assert [len(d) for d in data] == [16, 16, 3]
    assert [d[0] for d in data] == [40, 55, 70]  # each starts with its register
    assert b"".join(d[1:] for d in data) == bytes(range(32))


def test_no_acknowledge_is_false_not_an_exception():
    bus = I2CBus(smbus=FakeSMBus(answer=False))
    assert bus.write(0x0A, 0xFF, b"\x10") is False
    assert bus.read(0x10, 0, 2) is None


def test_other_errors_are_raised():
    class Broken(FakeSMBus):
        def i2c_rdwr(self, *msgs):
            raise OSError(errno.EBADF, "bad file descriptor")
    with pytest.raises(OSError):
        I2CBus(smbus=Broken()).read(0x10, 0, 1)
