"""Cogs and the controller against the simulated chain."""
import pytest
from sim import Clock, SimChain

from sprocklet_pi import DHT01, GPIO01, LED5V, LEDWS, RLY01, Controller, make_cog
from sprocklet_pi.cog import Cog


def rig(cogs, plugged_ids):
    clock = Clock(1_000_000)
    sim = SimChain(clock)
    from sim import SimCog
    sim.cogs = [SimCog(i) for i in plugged_ids]
    ctl = Controller(cogs, port=sim)
    ctl.begin(clock.now)

    def run(ms):
        end = clock.now + ms
        while clock.now < end:
            clock.now += 1
            ctl.step(clock.now)
    return ctl, sim, run


def test_settings_reach_the_cog_and_come_back_after_a_reset():
    led = LED5V(0, "porch", {"brightness": 200, "effect": "A breathe effect"})
    ctl, sim, run = rig([led], [0xDEAD])
    run(300)
    assert ctl.status(0) == "online" and ctl.health().detail == "OK"
    regs = sim.cogs[0].registers
    assert regs[7] == 200 and regs[6] == 3

    led.set("brightness", 50)
    run(20)
    assert regs[7] == 50

    sim.brownout(0)  # the cog resets and forgets everything
    run(3000)
    assert sim.cogs[0].registers[7] == 50 and sim.cogs[0].registers[6] == 3
    assert ctl.health().resets_last_hour == 1 and not ctl.health().fault


def test_led_off_is_sent_before_brightness():
    led = LED5V(0, settings={"led_state": 1, "brightness": 255})
    ctl, sim, run = rig([led], [0xDEAD])
    run(300)
    sim.writes.clear()
    led.off()
    led.set("brightness", 10)
    run(20)
    order = [reg for (_, reg, _) in sim.writes]
    assert order.index(5) < order.index(7)


def test_switch_change_on_the_cog_is_reported_and_kept():
    led = LED5V(0, settings={"led_state": 1})
    events = []
    led.on_change(lambda cog, name, new, old: events.append((name, new, old)))
    ctl, sim, run = rig([led], [0xDEAD])
    run(1200)
    events.clear()
    sim.cogs[0].registers[5] = 0  # the switch turned the LED off
    sim.cogs[0].registers[13] = 2  # double press
    run(1200)
    assert ("led_state", 0, 1) in events and ("sw_click_count", 2, 0) in events
    assert led.setting("led_state") == 0 and not led.pending()  # not sent back


def test_wrong_board_is_a_fault():
    ctl, sim, run = rig([LED5V(0)], [0xDE02])
    run(500)
    h = ctl.health()
    assert h.fault and h.detail == "cog 0: wrong device"


def test_ledws_settings_first_then_frame_then_state():
    strip = LEDWS(0, "strip", {"num_leds": 2, "led_type": 0, "power_limit": 1000})
    ctl, sim, run = rig([strip], [0xDE02])
    run(300)
    sim.writes.clear()
    strip.fill([10, 20, 30])
    run(50)
    regs = sim.cogs[0].registers
    assert [regs[40 + i] for i in range(6)] == [10, 20, 30, 10, 20, 30]
    assert regs[17] == 1 and regs[15] == 2
    assert (regs[23] << 8 | regs[24]) == 1000
    order = [reg for (_, reg, _) in sim.writes]
    assert order.index(40) < order.index(17)
    with pytest.raises(ValueError, match="expected 6"):
        strip.show([1, 2, 3])


def test_long_frame_is_split_into_cog_sized_writes():
    strip = LEDWS(0, settings={"num_leds": 10, "led_type": 1})
    ctl, sim, run = rig([strip], [0xDE02])
    run(300)
    sim.writes.clear()
    strip.show(range(40))
    run(50)
    frame = [w for w in sim.writes if w[1] >= 40]
    # SimChain takes any length; the 15-byte split happens in I2CBus (test_hardware.py).
    assert b"".join(w[2] for w in frame) == bytes(range(40))


def test_unknown_board_is_a_generic_cog_and_positions_are_checked():
    assert type(make_cog("G-EXAMPLE", 0)) is Cog
    with pytest.raises(KeyError, match="unknown cog board"):
        make_cog("G-NOPE", 0)
    with pytest.raises(ValueError, match="plug order"):
        Controller([LED5V(1)], port=SimChain(Clock()))


def test_held_cog_is_released_by_a_new_setting():
    led = LED5V(0, settings={"led_state": 1, "brightness": 100})
    ctl, sim, run = rig([led], [0xDEAD])
    run(300)
    for _ in range(3):
        sim.brownout(0)
        run(5000)
    assert led.held and ctl.health().detail == "cog 0: reset loop"
    assert sim.cogs[0].registers[5] == 0  # load off
    led.set("brightness", 101)
    run(100)
    assert not led.held and sim.cogs[0].registers[5] == 1 and sim.cogs[0].registers[7] == 101
    assert not ctl.health().fault


def test_gpio_outputs_are_sent_before_modes():
    io = make_cog("G-GPIO-01", 0, settings={"io1_mode": 5, "io2_mode": 3, "io1_output": 128, "io2_output": 1})
    assert isinstance(io, GPIO01)
    ctl, sim, run = rig([io], [0xDE04])
    run(300)
    assert ctl.status(0) == "online"
    order = [reg for (_, reg, _) in sim.writes if reg != 0xFF]
    assert order == [5, 6, 7, 8]
    assert [sim.cogs[0].registers[r] for r in (5, 6, 7, 8)] == [128, 1, 5, 3]


def test_gpio_load_off_turns_both_pins_off():
    io = GPIO01(0, settings={"io1_mode": 3, "io1_output": 1})
    ctl, sim, run = rig([io], [0xDE04])
    run(300)
    sim.writes.clear()
    io.attach(io.address, held=True)
    assert [(reg, data) for (_, reg, data) in sim.writes] == [(7, b"\0"), (8, b"\0")]


def test_gpio_analog_read_that_changes_midway_is_repeated():
    io = GPIO01(0, settings={"io1_mode": 4})
    ctl, sim, run = rig([io], [0xDE04])
    run(300)
    regs = sim.cogs[0].registers
    regs[13], regs[14] = 0x01, 0x00
    real, reads = sim.read, []

    def read(address, register, count):
        # The cog goes from 0x0100 to 0x00FF between the two bytes: the first read gives 0x01FF.
        reads.append((register, count))
        if (register, count) == (13, 2) and len(reads) == 1:
            regs[13], regs[14] = 0x00, 0xFF
            return b"\x01\xff"
        return real(address, register, count)
    sim.read = read
    assert io.read("io1_analog") == 0x00FF
    assert reads == [(13, 2), (13, 1), (13, 2), (13, 1)]


def test_relay_settings_before_relays_and_keepalive():
    relay = make_cog("G-RLY-01", 0, settings={"relay_1": 1, "host_timeout": 30, "interlock": 5})
    assert isinstance(relay, RLY01)
    ctl, sim, run = rig([relay], [0xDE08])
    run(300)
    assert [reg for (_, reg, _) in sim.writes if reg != 0xFF][:3] == [5, 6, 7]
    sim.writes.clear()
    run(2000)
    assert sim.writes and {(reg, data) for (_, reg, data) in sim.writes} == {(6, b"\x1e")}


def test_relay_that_the_cog_switched_off_is_not_restored():
    relay = RLY01(0, settings={"relay_1": 1})
    ctl, sim, run = rig([relay], [0xDE08])
    run(1000)
    assert sim.cogs[0].registers[7] == 1
    sim.cogs[0].registers[7] = 0  # interlock or timeout
    run(1000)
    assert relay.setting("relay_1") == 0
    sim.writes.clear()
    relay.attach(relay.address, held=False)
    assert (7, b"\0") in [(reg, data) for (_, reg, data) in sim.writes]


def test_relay_pulse_is_sent_once():
    relay = RLY01(0)
    ctl, sim, run = rig([relay], [0xDE08])
    run(300)
    sim.writes.clear()
    relay.set("pulse_2", 5)
    run(1000)
    assert [(reg, data) for (_, reg, data) in sim.writes] == [(10, b"\x05")]
    with pytest.raises(ValueError):
        make_cog("G-RLY-01", 0, settings={"pulse_1": 5})


def test_relay_load_off():
    relay = RLY01(0, settings={"relay_1": 1, "relay_2": 1})
    ctl, sim, run = rig([relay], [0xDE08])
    run(300)
    sim.writes.clear()
    relay.attach(relay.address, held=True)
    assert [(reg, data) for (_, reg, data) in sim.writes] == [(7, b"\0"), (8, b"\0")]


def test_dht_values_only_count_with_a_good_status():
    dht = make_cog("G-DHT-01", 0, settings={"sensor_type": "DHT11", "interval": 30})
    assert isinstance(dht, DHT01)
    events = []
    dht.on_change(lambda cog, name, new, old: events.append((name, new)))
    ctl, sim, run = rig([dht], [0xDE05])
    run(300)
    regs = sim.cogs[0].registers
    assert (regs[5], regs[6]) == (1, 30)
    run(1000)
    assert dht.temperature is None and "temperature" not in dict(events)
    regs.update({7: 1, 8: 1, 9: 0xFF, 10: 0x9B, 11: 0x02, 12: 0x12})
    run(1000)
    assert (dht.temperature, dht.humidity) == (-10.1, 53.0)
    assert ("temperature", -101) in events
    regs[7] = 2  # the sensor doesn't answer
    run(1000)
    assert dht.temperature is None and dht.humidity is None


def probes(monkeypatch, settings=None):
    monkeypatch.setattr(Cog, "COMMAND_DELAY_S", 0)
    cog = make_cog("G-DST-01", 0, settings=settings or {"interval": 20})
    ctl, sim, run = rig([cog], [0xDE07])
    run(300)
    assert ctl.status(0) == "online"
    return cog, sim, run


def forgets(sim):
    return [data[0] for (_, reg, data) in sim.writes if reg == 6]


def test_command_is_sent_once_and_not_after_a_reset(monkeypatch):
    cog, sim, run = probes(monkeypatch)
    cog.set("forget", 255)
    assert cog.pending()
    run(50)
    assert forgets(sim) == [255] and not cog.pending()
    sim.writes.clear()
    sim.brownout(0)
    run(5000)
    assert forgets(sim) == []
    assert sim.cogs[0].registers[5] == 20  # the setting did come back
    assert "forget" not in cog.settings()


def test_same_command_can_be_given_again(monkeypatch):
    cog, sim, run = probes(monkeypatch)
    for _ in range(2):
        cog.set("forget", 3)
        run(50)
    assert forgets(sim) == [3, 3]


def test_command_waits_after_a_restart_and_is_dropped_by_a_reset(monkeypatch):
    cog, sim, run = probes(monkeypatch)
    monkeypatch.setattr(Cog, "COMMAND_DELAY_S", 3600)
    cog.set("forget", 255)
    run(100)
    assert forgets(sim) == [] and cog.pending()
    sim.brownout(0)
    run(5000)
    monkeypatch.setattr(Cog, "COMMAND_DELAY_S", 0)
    run(100)
    assert forgets(sim) == [] and not cog.pending()


def test_command_is_no_setting_and_needs_a_cog(monkeypatch):
    with pytest.raises(ValueError, match="is a command"):
        make_cog("G-DST-01", 0, settings={"forget": 255})
    cog, sim, run = probes(monkeypatch)
    assert [r.name for r in cog.map.settings()] == ["interval"]
    cog.detach()
    with pytest.raises(IOError, match="can't take a command"):
        cog.set("forget", 1)
