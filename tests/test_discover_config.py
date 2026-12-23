import textwrap

import pytest
from sim import Clock, SimChain, SimCog

from sprocklet_pi import LED5V, LEDWS, discover
from sprocklet_pi.cli import main
from sprocklet_pi.config import build, controller_from_file


def sim_with(ids):
    clock = Clock(0)
    sim = SimChain(clock)
    sim.cogs = [SimCog(i) for i in ids]

    def sleep(s):
        clock.now += max(1, round(s * 1000))
    return sim, clock, sleep


def test_discover_lists_the_chain_in_order():
    sim, clock, sleep = sim_with([0xDEAD, 0xDE02, 0x1234])
    sim.cogs[1].version = 7
    found = discover(sim, sleep=sleep, clock=lambda: clock.now / 1000)
    assert [(f.position, f.address, f.board) for f in found] == [
        (0, 0x10, "G-LED-5V"), (1, 0x11, "G-LED-WS"), (2, 0x12, None)]
    assert found[0].known_version and not found[1].known_version
    assert [c.address for c in sim.cogs] == [0x10, 0x11, 0x12]  # they keep their addresses


def test_discover_empty_chain():
    sim, clock, sleep = sim_with([])
    assert discover(sim, sleep=sleep, clock=lambda: clock.now / 1000) == []


def test_config_builds_typed_cogs(tmp_path):
    path = tmp_path / "chain.yaml"
    path.write_text(textwrap.dedent("""
        reset_threshold: 5
        cogs:
          - board: G-LED-5V
            name: porch
            settings: {brightness: 200, effect: A candle effect}
          - board: G-LED-WS
            settings: {num_leds: 30}
    """))
    ctl = controller_from_file(path, port=SimChain(Clock()))
    porch, strip = ctl.cogs
    assert isinstance(porch, LED5V) and isinstance(strip, LEDWS)
    assert porch.name == "porch" and porch.setting("effect") == 4
    assert strip.position == 1 and strip.setting("num_leds") == 30
    assert ctl.chain.reset_threshold == 5


@pytest.mark.parametrize("data, message", [
    ({"cogs": []}, "plug order"),
    ({"cogs": [{"name": "x"}]}, "needs a board"),
    ({"cogs": [{"board": "G-LED-5V", "colour": 1}]}, "unknown keys"),
    ({"bus": 1, "speed": 2, "cogs": [{"board": "G-LED-5V"}]}, "unknown keys"),
    ({"cogs": [{"board": "G-LED-5V", "settings": {"brightness": 300}}]}, "cogs\\[0\\]: brightness"),
    ({"cogs": [{"board": "G-LED-5V", "settings": {"sw_state": 1}}]}, "read-only"),
])
def test_config_errors(data, message):
    with pytest.raises(ValueError, match=message):
        build(data, port=SimChain(Clock()))


def test_cli_maps(capsys):
    assert main(["maps"]) == 0
    assert "G-LED-5V v1 (device 0xdead)" in capsys.readouterr().out
    assert main(["maps", "G-LED-WS"]) == 0
    assert "pixel_start" in capsys.readouterr().out
