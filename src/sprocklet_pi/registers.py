"""Register maps, one per cog board and device_version.

The maps are the JSON that sprkc generates from each cog's .sprk (template firmware/lib/templates/json.tmpl in
the sprocklets repo). `sprkc sync-host <this repo>` copies them into src/sprocklet_pi/maps/ as
<BOARD>.v<device_version>.json and keeps the old versions, so cogs with older firmware still work.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Union

from .protocol import FIRST_DEVICE_REGISTER

MAP_FILE = re.compile(r"^(?P<board>.+)\.v(?P<version>\d+)\.json$")


@dataclass(frozen=True)
class Register:
    name: str
    number: int
    size: int
    readonly: bool
    description: str = ""
    values: Optional[Dict[int, str]] = None  # named values (enums and booleans)
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    signed: bool = False
    command: bool = False  # writing it does something once; it is not a setting

    @property
    def header(self) -> bool:
        """device_id, device_version, device_address: never written by a host."""
        return self.number < FIRST_DEVICE_REGISTER

    def encode(self, value: Union[int, bool, str]) -> int:
        """A value for this register as an integer, checked against its range. Strings may be a number or
        one of the named values (case ignored)."""
        if isinstance(value, bool):
            number = int(value)
        elif isinstance(value, int):
            number = value
        elif isinstance(value, str):
            text = value.strip()
            number = None
            if self.values:
                for k, v in self.values.items():
                    if v.lower() == text.lower():
                        number = k
            if number is None:
                try:
                    number = int(text, 0)
                except ValueError:
                    raise ValueError("%s: %r is not a number%s" % (self.name, value, self._choices())) from None
        else:
            raise TypeError("%s: unsupported value %r" % (self.name, value))
        bits = 8 * self.size
        bottom, top = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if self.signed else (0, (1 << bits) - 1)
        low = bottom if self.minimum is None else max(self.minimum, bottom)
        high = top if self.maximum is None else min(self.maximum, top)
        if self.values and number not in self.values:
            raise ValueError("%s: %d is not allowed%s" % (self.name, number, self._choices()))
        if not low <= number <= high:
            raise ValueError("%s: %d is outside %d to %d" % (self.name, number, low, high))
        return number

    def to_bytes(self, number: int) -> bytes:
        return number.to_bytes(self.size, "big", signed=self.signed)  # registers are big-endian

    def from_bytes(self, data: bytes) -> int:
        return int.from_bytes(data, "big", signed=self.signed)

    def describe(self, number: int) -> str:
        if self.values and number in self.values:
            return "%d (%s)" % (number, self.values[number])
        return str(number)

    def _choices(self) -> str:
        if not self.values:
            return ""
        return "; one of: " + ", ".join("%d=%s" % kv for kv in sorted(self.values.items()))


@dataclass
class RegisterMap:
    board: str
    device_id: int
    version: int
    registers: Dict[str, Register] = field(default_factory=dict)

    @classmethod
    def from_json(cls, board: str, data: dict) -> "RegisterMap":
        regs = {}
        for r in data["registers"]:
            values = r.get("values")
            rng = r.get("value_range") or {}
            regs[r["name"]] = Register(
                name=r["name"], number=int(r["number"]), size=int(r["size"]), readonly=bool(r.get("readonly")),
                description=r.get("description", ""),
                values={int(k): v for k, v in values.items()} if values else None,
                minimum=int(rng["min"]) if "min" in rng else None,
                maximum=int(rng["max"]) if "max" in rng else None,
                signed=bool(r.get("signed")), command=bool(r.get("command")))
        return cls(board=board, device_id=int(data["id"]), version=int(data["version"]), registers=regs)

    def register(self, name: str) -> Register:
        try:
            return self.registers[name]
        except KeyError:
            raise KeyError("%s v%d has no register %r; it has: %s"
                           % (self.board, self.version, name, ", ".join(self.names()))) from None

    def get(self, name: str) -> Optional[Register]:
        return self.registers.get(name)

    def names(self) -> List[str]:
        return [r.name for r in sorted(self.registers.values(), key=lambda r: r.number)]

    def settings(self) -> List[Register]:
        """Registers that hold a setting, in register order."""
        return [r for r in sorted(self.registers.values(), key=lambda r: r.number)
                if not r.readonly and not r.header and not r.command]

    def status(self) -> List[Register]:
        """Read-only registers the cog updates, in register order."""
        return [r for r in sorted(self.registers.values(), key=lambda r: r.number) if r.readonly and not r.header]


class Registry:
    """All known register maps."""

    def __init__(self):
        self._maps: Dict[str, Dict[int, RegisterMap]] = {}

    def load_dir(self, directory: Union[str, Path]) -> None:
        for path in sorted(Path(directory).glob("*.json")):
            m = MAP_FILE.match(path.name)
            if not m:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            rmap = RegisterMap.from_json(m.group("board"), data)
            if rmap.version != int(m.group("version")):
                raise ValueError("%s: file name says version %s, contents say %d"
                                 % (path, m.group("version"), rmap.version))
            self.add(rmap)

    def add(self, rmap: RegisterMap) -> None:
        self._maps.setdefault(rmap.board, {})[rmap.version] = rmap

    def boards(self) -> List[str]:
        return sorted(self._maps)

    def maps_for(self, board: str) -> Dict[int, RegisterMap]:
        if board not in self._maps:
            raise KeyError("unknown cog board %r; known: %s" % (board, ", ".join(self.boards()) or "none"))
        return dict(self._maps[board])

    def newest(self, board: str) -> RegisterMap:
        maps = self.maps_for(board)
        return maps[max(maps)]

    def board_for_id(self, device_id: int) -> Optional[str]:
        for board, maps in self._maps.items():
            if any(m.device_id == device_id for m in maps.values()):
                return board
        return None

    def find(self, device_id: int, version: int) -> Optional[RegisterMap]:
        board = self.board_for_id(device_id)
        return None if board is None else self._maps[board].get(version)


BUILTIN_MAPS = Path(__file__).parent / "maps"
_default: Optional[Registry] = None


def default_registry(extra_dirs: Iterable[Union[str, Path]] = ()) -> Registry:
    """The maps shipped with the package, plus any in $SPROCKLET_MAPS (os.pathsep-separated) and extra_dirs."""
    global _default
    extra = list(extra_dirs)
    if _default is not None and not extra:
        return _default
    reg = Registry()
    reg.load_dir(BUILTIN_MAPS)
    for d in [p for p in os.environ.get("SPROCKLET_MAPS", "").split(os.pathsep) if p] + extra:
        reg.load_dir(d)
    if not extra:
        _default = reg
    return reg
