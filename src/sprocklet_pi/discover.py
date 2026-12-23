"""Find out what is plugged in, without a configuration.

Resets the chain and addresses cogs one after another until no more answer, as in
sprocklets_spec/protocol/i2c.md#step-by-step. The cogs keep their addresses afterwards (0x10 + position), so
single registers can be read and written until the chain is reset again.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from .chain import ChainPort, VERIFY_TRIES
from .protocol import (ASSIGN_TIMEOUT_MS, DEVICE_ID_REGISTER, DEVICE_VERSION_REGISTER, MAX_COGS, PROGRAM_ADDRESS,
                       RESET_LOW_MS, RETRY_MS, SET_ADDRESS_REGISTER, address_of)
from .registers import Registry, default_registry


@dataclass(frozen=True)
class Found:
    position: int
    address: int
    device_id: int
    version: int
    board: Optional[str]   # None: device ID not in any register map
    known_version: bool    # a register map exists for this version


def discover(port: ChainPort, registry: Optional[Registry] = None, max_cogs: int = MAX_COGS,
             sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> List[Found]:
    registry = registry or default_registry()
    port.cpgm(False)
    sleep(RESET_LOW_MS / 1000)
    port.cpgm(True)
    found: List[Found] = []
    for position in range(max_cogs):
        address = address_of(position)
        deadline = clock() + ASSIGN_TIMEOUT_MS / 1000
        while not port.write8(PROGRAM_ADDRESS, SET_ADDRESS_REGISTER, address):
            if clock() >= deadline:
                return found  # nothing more at PROGRAM_ADDRESS: the end of the chain
            sleep(RETRY_MS / 1000)
        for _ in range(VERIFY_TRIES):
            if port.read8(address, SET_ADDRESS_REGISTER) == address:
                break
            sleep(RETRY_MS / 1000)
        else:
            return found
        device_id = port.read16(address, DEVICE_ID_REGISTER)
        version = port.read16(address, DEVICE_VERSION_REGISTER)
        if device_id is None or version is None:
            return found
        board = registry.board_for_id(device_id)
        found.append(Found(position, address, device_id, version, board,
                           registry.find(device_id, version) is not None))
    return found
