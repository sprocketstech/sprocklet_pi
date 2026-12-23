"""The chain logic against simulated cogs: the same cases as esphome-sprocklets/tests/chain_test.cpp."""
from sim import Clock, SimChain, SimCog

from sprocklet_pi.chain import Chain
from sprocklet_pi.cog import Sprocklet

# The component knows two versions of this cog, which keep the LED state in different registers.
MAPS = {1: {"led_state": 5}, 2: {"led_state": 17}}


class Cog(Sprocklet):
    def __init__(self, position):
        super().__init__(position, "cog")
        self.registers = None
        self.restores = self.offs = self.syncs = 0

    @property
    def device_id(self):
        return 0xDEAD

    def _select_registers(self, version):
        self.registers = MAPS.get(version)
        return self.registers is not None

    def sync(self):
        self.syncs += 1

    def _on_restore(self):
        self.restores += 1

    def _on_load_off(self):
        self.offs += 1

    def fail(self):
        self.check(False)


class Rig:
    def __init__(self, configured, plugged):
        self.clock = Clock(1_000_000)
        self.sim = SimChain(self.clock, plugged)
        self.chain = Chain(self.sim)
        self.cogs = [Cog(i) for i in range(configured)]
        for c in self.cogs:
            self.chain.add(c)
        self.chain.start(self.clock.now)

    def run(self, ms):
        """Every millisecond while the chain is busy; in RUN, steps of up to 10 ms (it acts every 500 ms
        at most), which keeps the hour-long cases fast."""
        end = self.clock.now + ms
        while self.clock.now < end:
            self.clock.now += 1 if self.chain.busy() else min(10, end - self.clock.now)
            self.chain.tick(self.clock.now)

    def tick_each_ms(self, ms):
        for _ in range(ms):
            self.clock.now += 1
            self.chain.tick(self.clock.now)


def test_startup():
    r = Rig(10, 10)
    t = r.clock.now
    while not r.chain.settled():
        r.tick_each_ms(1)
    assert r.clock.now - t < 200
    assert not r.chain.fault() and not r.chain.unstable() and r.chain.detail() == "OK"
    for i in range(10):
        assert r.sim.cogs[i].address == 0x10 + i and r.cogs[i].restores == 1
    r.run(5000)
    assert r.chain.resets_last_hour() == 0 and r.sim.resets == 1


def test_one_reset_recovers_without_fault():
    r = Rig(5, 5)
    r.run(1000)
    r.sim.brownout(2)
    for _ in range(2000):
        r.tick_each_ms(1)
        assert not r.chain.fault()
    assert r.chain.resets_last_hour() == 1 and not r.chain.unstable()
    assert r.sim.resets == 1                # no full reset
    assert r.cogs[1].restores == 1          # cogs before it are left alone
    assert r.cogs[2].restores == 2 and r.cogs[4].restores == 2
    assert r.cogs[4].address == 0x14
    r.run(3600000)
    assert r.chain.resets_last_hour() == 0


def test_glitch_is_not_a_reset():
    r = Rig(3, 3)
    r.run(1000)
    r.sim.glitches = 3
    r.run(3000)
    assert r.chain.resets_last_hour() == 0 and r.cogs[2].restores == 1
    r.cogs[1].fail()  # a lost write on a cog that is fine
    r.tick_each_ms(50)
    assert r.cogs[1].syncs == 1 and not r.cogs[1].bus_failed and r.chain.resets_last_hour() == 0


def test_unstable_at_threshold_and_clears():
    r = Rig(3, 3)
    r.run(1000)
    for _ in range(3):
        assert not r.chain.unstable()
        r.sim.brownout(1)
        r.run(300000)
    assert r.chain.unstable() and not r.chain.fault() and r.chain.detail() == "cog 1: repeated resets"
    assert not r.cogs[1].held
    r.run(3600000)
    assert not r.chain.unstable() and r.chain.detail() == "OK"


def test_reset_loop_is_held_then_released():
    r = Rig(3, 3)
    r.run(1000)
    for _ in range(3):
        r.sim.brownout(1)
        r.run(5000)
    assert r.cogs[1].held and r.cogs[1].offs == 1 and r.cogs[1].restores == 3
    assert not r.cogs[2].held
    assert r.chain.fault() and r.chain.detail() == "cog 1: reset loop"
    r.run(500000)
    assert r.cogs[1].held
    r.run(110000)
    assert not r.cogs[1].held and r.cogs[1].restores == 4 and not r.chain.fault()

    for _ in range(3):
        r.sim.brownout(1)
        r.run(5000)
    assert r.cogs[1].held
    r.cogs[1].release()  # the user changed a setting
    r.tick_each_ms(50)
    assert not r.chain.fault()
    r.sim.brownout(1)  # one more is not a loop
    r.run(5000)
    assert not r.cogs[1].held


def test_unplugged_goes_offline_and_comes_back():
    r = Rig(4, 4)
    r.run(1000)
    r.sim.cogs[2].plugged = False
    r.run(3000)
    assert r.chain.fault() and r.chain.detail() == "cog 2: offline"
    assert r.sim.resets == 2
    r.run(120000)
    assert r.sim.resets == 2  # retries don't blink the working cogs
    assert r.cogs[1].addressed and not r.cogs[2].addressed
    r.sim.brownout(0)  # a reset before a cog that is missing: no full reset for the missing one
    r.run(5000)
    assert r.sim.resets == 2 and r.cogs[1].addressed
    r.sim.cogs[2].plugged = True
    r.run(31000)
    assert not r.chain.fault() and r.cogs[3].address == 0x13


def test_hung_cog_is_freed_by_full_reset():
    r = Rig(3, 3)
    r.run(1000)
    r.sim.cogs[0].hung = True
    # A hung cog still holds the next one up, so only its own traffic shows it.
    r.cogs[0].fail()
    r.run(2000)
    assert r.sim.resets == 2 and not r.chain.fault() and r.cogs[0].restores == 2


def test_missing_at_start_and_wrong_device():
    a = Rig(3, 1)
    a.run(1000)
    assert a.chain.fault() and a.chain.detail() == "cog 1: offline" and a.sim.resets == 1

    n = Rig(2, 0)
    n.run(40000)
    assert n.chain.detail() == "cog 0: offline" and n.sim.resets == 2

    w = Rig(3, 3)
    w.sim.cogs[1].id = 0xDE02
    w.run(1000)
    assert w.chain.detail() == "cog 1: wrong device"
    assert w.cogs[1].restores == 0 and w.cogs[2].restores == 1


def test_every_known_version_works():
    r = Rig(4, 4)
    r.sim.cogs[1].version = 2
    r.sim.cogs[2].version = 3  # newer than the component
    r.run(1000)
    assert r.cogs[0].registers["led_state"] == 5 and r.cogs[1].registers["led_state"] == 17
    assert r.cogs[0].restores == 1 and r.cogs[1].restores == 1
    # The unknown one is left alone and reported; the cog after it works.
    assert not r.cogs[2].addressed and r.cogs[2].restores == 0
    assert r.cogs[3].address == 0x13 and r.cogs[3].restores == 1
    assert r.chain.fault() and r.chain.detail() == "cog 2: unsupported version 3"

    # Flashed and plugged in again while the controller runs
    r.sim.cogs[2].plugged = False
    r.run(3000)
    r.sim.cogs[2].version = 2
    r.sim.cogs[2].plugged = True
    r.run(31000)
    assert not r.chain.fault() and r.cogs[2].registers["led_state"] == 17


def test_missed_acknowledge_at_start():
    # Pretend the controller never learned that cog 1 took its address.
    s = Rig(2, 1)
    s.run(1000)
    s.sim.cogs.append(SimCog())
    s.sim.settle()
    s.sim.cogs[1].address = 0x11
    s.run(31000)
    assert not s.chain.fault()
