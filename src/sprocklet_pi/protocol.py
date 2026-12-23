"""Bus constants. All from sprocklets_spec/protocol/i2c.md."""

PROGRAM_ADDRESS = 0x0A       # an unaddressed cog listens here
ADDRESS_OFFSET = 0x10        # position 0 gets 0x10, position 1 gets 0x11, ...
MAX_ADDRESS = 0x76
MAX_COGS = MAX_ADDRESS - ADDRESS_OFFSET + 1

SET_ADDRESS_REGISTER = 0xFF  # write: give an unaddressed cog its address; read: the cog's address
DEVICE_ID_REGISTER = 0       # 2 bytes
DEVICE_VERSION_REGISTER = 2  # 2 bytes
DEVICE_ADDRESS_REGISTER = 4  # 1 byte
FIRST_DEVICE_REGISTER = 5

MAX_WRITE_BYTES = 15         # data bytes per write transaction (the cog's buffer is 16 with the register)

# Timing of address programming and monitoring, in milliseconds
RESET_LOW_MS = 10
RETRY_MS = 5
ASSIGN_TIMEOUT_MS = 200


def address_of(position: int) -> int:
    return ADDRESS_OFFSET + position
