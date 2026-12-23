"""A slow colour wheel on a G-LED-WS strip at position 0. Ctrl+C to stop."""
import colorsys
import time

from sprocklet_pi import LEDWS, Controller

LEDS = 30
strip = LEDWS(0, "strip", {"num_leds": LEDS, "led_type": 0, "power_limit": 800})

with Controller([strip]) as ctl:
    if not ctl.wait_settled(2) or ctl.health().fault:
        raise SystemExit("chain: %s" % ctl.health().detail)
    hue = 0.0
    try:
        while True:
            frame = bytearray()
            for i in range(LEDS):
                r, g, b = colorsys.hsv_to_rgb((hue + i / LEDS) % 1.0, 1.0, 0.3)
                frame += bytes([int(g * 255), int(r * 255), int(b * 255)])  # GRB strip
            strip.show(frame)
            hue = (hue + 0.01) % 1.0
            time.sleep(0.05)
    except KeyboardInterrupt:
        strip.show(bytes(LEDS * 3))
        time.sleep(0.1)
