"""Constants for the IBC Boiler integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "ibc_boiler"
MANUFACTURER: Final = "IBC Technologies"

# The boiler's own web page refreshes every 15 s; 30 s keeps load on its
# embedded web server low while still catching short burner cycles.
SCAN_INTERVAL: Final = timedelta(seconds=30)
