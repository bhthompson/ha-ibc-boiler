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
