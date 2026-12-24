"""Constants for the IBC Boiler integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "ibc_boiler"
MANUFACTURER: Final = "IBC Technologies"

# The boiler's own web page refreshes every 15 s; 30 s keeps load on its
# embedded web server low while still catching short burner cycles.
SCAN_INTERVAL: Final = timedelta(seconds=30)

# The gas total is also saved to its own store, so a crash does not lose it.
GAS_STORE_VERSION: Final = 1


def gas_store_key(entry_id: str) -> str:
    """Return the storage key for one boiler's gas total."""
    return f"{DOMAIN}.{entry_id}.gas_used"


# Every fault log entry Home Assistant has read is saved, so the history
# outlives the boiler's own log (a firmware update, for one, clears it).
HISTORY_STORE_VERSION: Final = 1
# The boiler holds 250 entries; keep several times that.
HISTORY_MAX_ENTRIES: Final = 1000


def history_store_key(entry_id: str) -> str:
    """Return the storage key for one boiler's saved fault history."""
    return f"{DOMAIN}.{entry_id}.fault_history"


# Ignition counters are saved as they change, so they never go backwards.
IGNITION_STORE_VERSION: Final = 1

# The SIM is sampled on its own, faster than the full poll: a start takes
# about 20 s and a failed trial opens the gas valve for only 2 to 5 s.
IGNITION_IDLE_INTERVAL: Final = timedelta(seconds=5)
IGNITION_ATTEMPT_INTERVAL: Final = timedelta(seconds=1)
IGNITION_ERROR_INTERVAL: Final = timedelta(seconds=30)


def ignition_store_key(entry_id: str) -> str:
    """Return the storage key for one boiler's ignition counters."""
    return f"{DOMAIN}.{entry_id}.ignition"
