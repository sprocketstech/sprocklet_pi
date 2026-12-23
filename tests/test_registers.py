import pytest

from sprocklet_pi.registers import default_registry


def test_builtin_maps_match_the_registry():
    reg = default_registry()
    # Device IDs: sprocklets_spec/protocol/device-ids.md
    assert reg.board_for_id(0xDEAD) == "G-LED-5V"
    assert reg.board_for_id(0xDE02) == "G-LED-WS"
    assert reg.board_for_id(0xDE04) == "G-GPIO-01"
    assert reg.board_for_id(0xDE05) == "G-DHT-01"
    assert reg.find(0xDEAD, 1).board == "G-LED-5V"
    assert reg.find(0xDEAD, 99) is None
    assert reg.board_for_id(0x1234) is None


def test_led5v_registers():
    m = default_registry().newest("G-LED-5V")
    assert m.register("led_state").number == 5
    assert m.register("sw_press_dur").size == 4 and m.register("sw_press_dur").readonly
    assert m.register("device_id").header
    assert [r.name for r in m.settings()][:3] == ["led_state", "effect", "brightness"]
    assert "sw_click_count" in [r.name for r in m.status()]
    with pytest.raises(KeyError, match="has no register"):
        m.register("colour")


def test_encode_names_numbers_and_ranges():
    m = default_registry().newest("G-LED-5V")
    effect = m.register("effect")
    assert effect.encode("A breathe effect") == 3
    assert effect.encode("a BREATHE effect") == 3
    assert effect.encode(4) == 4
    assert effect.encode("0x2") == 2
    with pytest.raises(ValueError, match="not allowed"):
        effect.encode(9)
    with pytest.raises(ValueError, match="not a number"):
        effect.encode("disco")
    brightness = m.register("brightness")
    assert brightness.encode(255) == 255
    with pytest.raises(ValueError, match="outside"):
        brightness.encode(256)
    assert m.register("led_state").encode(True) == 1
    age = m.register("age")
    assert age.to_bytes(0x1234) == b"\x12\x34"  # big-endian


def test_value_range_from_the_map():
    num = default_registry().newest("G-LED-WS").register("num_leds")
    assert num.encode(70) == 70
    with pytest.raises(ValueError):
        num.encode(71)
    with pytest.raises(ValueError):
        num.encode(0)


def test_signed_registers():
    m = default_registry().newest("G-DHT-01")
    t = m.register("temperature")
    assert t.signed and not m.register("humidity").signed
    assert t.from_bytes(b"\xff\x9b") == -101 and t.to_bytes(-101) == b"\xff\x9b"
    assert t.encode(-32768) == -32768
    for number in (-32769, 32768):
        with pytest.raises(ValueError, match="outside"):
            t.encode(number)
    with pytest.raises(ValueError, match="outside"):
        m.register("humidity").encode(-1)
