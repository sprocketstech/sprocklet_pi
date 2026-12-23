"""The YAML configuration for `sprocklet run`.

    bus: 1                 # /dev/i2c-1 (GPIO2/3); another number for an i2c-gpio bus
    cpgm: GPIO4            # line name, or CHIP:OFFSET
    reset_threshold: 3     # resets per hour that count as unstable
    maps: []               # extra directories with register maps (<BOARD>.v<N>.json)
    cogs:                  # in plug order: the first is plugged into C-RPI-01
      - board: G-LED-5V
        name: porch
        settings:
          brightness: 200
          effect: A breathe effect
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .cogs import make_cog
from .controller import Controller
from .registers import default_registry

KEYS = {"bus", "cpgm", "reset_threshold", "maps", "cogs"}
COG_KEYS = {"board", "name", "settings"}


def load(path: Union[str, Path]) -> Dict[str, Any]:
    import yaml
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    check(data)
    return data


def check(data: Dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("the configuration must be a mapping")
    unknown = set(data) - KEYS
    if unknown:
        raise ValueError("unknown keys: %s" % ", ".join(sorted(unknown)))
    cogs = data.get("cogs") or []
    if not isinstance(cogs, list) or not cogs:
        raise ValueError("cogs: list the cogs in plug order")
    for i, c in enumerate(cogs):
        if not isinstance(c, dict) or "board" not in c:
            raise ValueError("cogs[%d]: needs a board, e.g. board: G-LED-5V" % i)
        unknown = set(c) - COG_KEYS
        if unknown:
            raise ValueError("cogs[%d]: unknown keys: %s" % (i, ", ".join(sorted(unknown))))


def build(data: Dict[str, Any], port=None, base: Optional[Path] = None) -> Controller:
    """A Controller for the configuration. Register names and values are checked here."""
    check(data)
    base = base or Path.cwd()
    registry = default_registry([base / d for d in data.get("maps") or []])
    cogs = []
    for i, c in enumerate(data["cogs"]):
        try:
            cogs.append(make_cog(c["board"], i, c.get("name"), c.get("settings") or {}, registry))
        except (KeyError, ValueError) as e:
            raise ValueError("cogs[%d]: %s" % (i, e.args[0] if e.args else e)) from None
    return Controller(cogs, bus=data.get("bus", 1), cpgm=data.get("cpgm", "GPIO4"),
                      reset_threshold=int(data.get("reset_threshold", 3)), port=port)


def controller_from_file(path: Union[str, Path], port=None) -> Controller:
    return build(load(path), port=port, base=Path(path).resolve().parent)
