# sprocklet_pi

Drive a Sprocklets cog chain from a Raspberry Pi through the **C-RPI-01** adapter. This is the Pi counterpart of
`esphome-sprocklets`: it addresses the cogs, sends their settings, watches for cogs that reset and brings them
back, and reports faults. The specification is in `sprocklets_spec` (`hardware/controllers.md#c-rpi-01--raspberry-pi-adapter`,
`protocol/i2c.md`).

## Wiring

C-RPI-01 connects to Pi header pins 1–8 with a 2×4 IDC ribbon cable (Samtec IDSD-04-D-10.00), pin *n* to pin *n*:

| Pi pin | Signal | On the chain |
|--------|--------|--------------|
| 1 | 3V3 | `+3V3` |
| 3 | GPIO2 (SDA) | `SDA` |
| 4 | 5V | `+5V`, through the board's 1.1 A resettable fuse |
| 5 | GPIO3 (SCL) | `SCL` |
| 6 | GND | `GND` |
| 7 | GPIO4 | `CPGM` (chain reset and address programming) |
| 2, 8 | — | not connected |

- **Pin 1 first.** The board end of the cable is keyed. The Pi end is not: put the striped wire on Pi pin 1
  (find it on a pinout diagram for your model, such as pinout.xyz), covering pins 1–8. A cable that is turned
  round or moved along puts 5 V on GPIO pins and can damage the Pi.
- **Power comes from the Pi.** The whole chain may draw at most **1 A** at 5 V, and the Pi's power supply must
  cover the Pi and the chain together. Raspberry Pi doesn't publish a limit for the 3.3 V pin; 50 mA is the
  usual figure. Each cog's logic draws about 10 mA, so keep the chain short. LED loads run from 5 V.
- Plug the first cog into C-RPI-01's Chain Out, and list the cogs in your configuration in plug order.

## Setting up the Pi

1. Enable I2C: `sudo raspi-config nonint do_i2c 0` (or *Interface Options → I2C*). The bus runs at the
   default 100 kHz, which the cogs expect.
2. Don't enable the 1-Wire overlay (`dtoverlay=w1-gpio`): it uses GPIO4 too.
3. Your user needs the `i2c` and `gpio` groups (the default Raspberry Pi OS user has both).
4. Install:

   ```sh
   python3 -m venv ~/sprocklet
   ~/sprocklet/bin/pip install /path/to/sprocklet_pi     # or: pip install git+<repository URL>
   ```

### Pi 4 and earlier: clock stretching

The I2C controller of the Pi 1–4 (BCM283x) has a known fault with clock stretching, and cogs stretch the
clock: the ATtiny85 between bytes, and a G-LED-WS for about 2.5 ms while it sends a frame to its strip. If
`sprocklet scan` finds cogs only sometimes, or reads come back wrong, use the kernel's software I2C on the
same pins instead. In `/boot/firmware/config.txt`:

```
dtparam=i2c_arm=off
dtoverlay=i2c-gpio,bus=3,i2c_gpio_sda=2,i2c_gpio_scl=3,i2c_gpio_delay_us=2
```

Reboot, then use `--bus 3` (or `bus: 3` in the configuration). Check the parameter names against
`/boot/firmware/overlays/README` for your OS release. The Pi 5's I2C (in its RP1 chip) is not known to have
this fault. None of this has been tried on hardware yet.

## The `sprocklet` command

```sh
sprocklet scan                         # reset the chain, address every cog, list them in plug order
sprocklet get 0                        # every register of the cog at position 0
sprocklet get 1 power_estimate
sprocklet set 0 effect "A candle effect"   # a number, or a value's name from the register map
sprocklet run chain.yaml               # run a configured chain until stopped
sprocklet maps G-LED-5V                # registers and values the package knows for a board
```

`get` and `set` talk to cogs that already have their addresses (after `scan`, or while `run` is going).
`scan` resets the chain, so don't run it while `sprocklet run` is driving the same chain. Global options:
`--bus N` (default 1), `--cpgm GPIO4`, `-v`.

## Configuration

```yaml
bus: 1                  # /dev/i2c-1
cpgm: GPIO4             # GPIO line name, or CHIP:OFFSET
reset_threshold: 3      # resets per hour that count as unstable
cogs:                   # plug order: the first is plugged into C-RPI-01
  - board: G-LED-5V
    name: porch
    settings:
      brightness: 200
      effect: A breathe effect
      sw_type: A momentary switch is attached
      sw_action: Toggle the LED
  - board: G-LED-WS
    name: shelf
    settings:
      num_leds: 30
      led_type: 0       # RGB
      power_limit: 1000 # mA, at most 1 A for the whole chain on C-RPI-01
```

A `G-GPIO-01` with a dimmed LED on IO1 and a button to `GND` on IO2:

```yaml
  - board: G-GPIO-01
    settings:
      io1_mode: PWM output, IO1 only (IO2 treats it as off)   # or 5
      io1_output: 128
      io2_mode: Digital input with the internal pull-up       # or 2
```

A `G-DHT-01` with a DHT11:

```yaml
  - board: G-DHT-01
    settings:
      sensor_type: DHT11   # default: DHT22 or AM2302
      interval: 30         # seconds
```

Its `temperature` and `humidity` registers are in tenths. In Python, `DHT01(...).temperature` and `.humidity` give °C and
%, or `None` without a good reading.

A `G-RLY-01` with an interlocked pair of relays. Low voltage only: switching mains voltage with it is neither supported nor recommended.

```yaml
  - board: G-RLY-01
    settings:
      interlock: 5         # never both on, and 0.5 s between them
      host_timeout: 30     # both off after 30 s without the Pi
      relay_1: 0           # off at the start; cog.set("relay_1", 1) switches it on
```

`cog.set("pulse_1", 5)` switches relay 1 on for 0.5 s. Both relays go off whenever the chain is reset, also by `sprocklet scan`.

Settings are register names from the cog's map (`sprocklet maps <BOARD>`). They are sent when a cog is
addressed, again whenever it resets, and whenever they change. `sprocklet run` logs faults and every change of
a status register, such as `sw_click_count` (1, 2, 3 = single, double, triple press) and `sw_press_dur`.
Registers marked `cmd` in `sprocklet maps`, such as `forget` on G-DST-01, are commands: they can't be in the
configuration and are never sent again after a reset. Give one with `sprocklet set`, or `cog.set()` in Python.
G-DST-01 ignores commands for the first 5 s after it gets its address; `cog.set()` waits for that, `sprocklet set` doesn't.
`examples/sprocklet.service` runs it under systemd.

## Python

```python
from sprocklet_pi import Controller, LED5V, LEDWS

porch = LED5V(0, "porch", {"effect": "A breathe effect"})
shelf = LEDWS(1, "shelf", {"num_leds": 30, "led_type": 0})
porch.on_change(lambda cog, name, new, old: print(cog.name, name, new))

with Controller([porch, shelf]) as ctl:
    ctl.wait_settled(2)
    porch.on(brightness=128)
    shelf.fill([0, 40, 0])            # in the strip's channel order (often GRB)
    print(ctl.health())               # Health(fault=False, unstable=False, resets_last_hour=0, detail='OK')
    ...
```

- `Controller` runs the chain in a background thread. `set()`, `on()`, `show()` and the rest only record what to
  send, so call them from any thread.
- Any board with a register map works as a plain `Cog(position, "G-XXX", name, settings)`. `make_cog()` picks
  `LED5V`, `LEDWS`, `GPIO01`, `DHT01`, `RLY01` or `Cog` by board name.
- `ctl.health()` gives the fault report of `protocol/i2c.md#fault-reporting`: `fault` (a cog is offline, the
  wrong device, an unsupported version, or held with its load off after a reset loop), `unstable` (resets in the
  last hour reached `reset_threshold`), `resets_last_hour`, and `detail` such as `cog 2: offline`.
  `ctl.on_health(callback)` is called whenever it changes.

## Register maps

`src/sprocklet_pi/maps/<BOARD>.v<device_version>.json` are generated from each cog's `.sprk`. Don't edit them.
From the `sprocklets` repo:

```sh
go run ./tools/sprkc/cmd/sprkc sync-host ../sprocklet_pi          # add or update maps
go run ./tools/sprkc/cmd/sprkc sync-host -check ../sprocklet_pi   # are they current?
```

A new `device_version` adds a file and keeps the old one, so cogs with older firmware still work. Changing the
registers of an existing version is refused. Extra maps can live in a directory listed in `$SPROCKLET_MAPS` or
in the configuration's `maps:`.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e ".[test]"
.venv/bin/pytest
```

The tests run anywhere: `tests/sim.py` simulates a chain of cogs as their firmware behaves.
`sprocklet_pi/chain.py` is a port of `esphome-sprocklets/components/sprocklet/Chain.cpp`, and
`tests/test_chain.py` of its `tests/chain_test.cpp`; change them together.
