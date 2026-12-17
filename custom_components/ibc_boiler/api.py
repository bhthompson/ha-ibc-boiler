"""Async client for the IBC boiler's read-only JSON CGI endpoint."""

import asyncio
import json
from enum import IntEnum
from typing import Any

import aiohttp

READ_OBJECT_NO = 100
ERROR_LOG_MAX_INDEX = 250

_EXTRA_KEYS = frozenset({"object_index", "load_no"})
_RESERVED_KEYS = frozenset({"object_no", "object_request", "boiler_no"})


class Request(IntEnum):
    """Boiler object_request ids (read-only subset)."""

    USAGE = 6  # lifetime counters, incl. "LogEntries"
    ERROR_LOG = 7  # needs object_index 1..250
    BOILER_INFO = 11  # model, fwversion
    STANDARD = 13
    ADV_SETTINGS = 15
    LOAD_SETTINGS = 16  # needs object_index = load number 1..5
    STATUS = 19  # live status
    DETAIL = 20  # flow, fan, flame
    CLOCK = 24
    SENSORS = 27  # all temperature sensors
    LOAD_STATUS = 32  # needs load_no 1..5
    SITE = 34  # mac, ip, site_name
    IGNITION = 44


class IBCBoilerError(Exception):
    """Base error for boiler client failures."""


class IBCBoilerConnectionError(IBCBoilerError):
    """Timeout, connection refused, or an underlying aiohttp client error."""


class IBCBoilerResponseError(IBCBoilerError):
    """Non-200 HTTP, an unparsable body, or an unexpected JSON reply."""


class IBCBoilerClient:
    """Read-only boiler client; at most one request in flight at a time."""

    def __init__(
        self,
        host: str,
        session: aiohttp.ClientSession,
        *,
        boiler_no: int = 0,
        timeout: float = 10.0,
    ) -> None:
        self._host = self._normalize_host(host)
        self._session = session
        self._boiler_no = boiler_no
        self._timeout = timeout
        self._lock = asyncio.Lock()

    @staticmethod
    def _normalize_host(host: str) -> str:
        for prefix in ("https://", "http://"):
            if host.startswith(prefix):
                host = host[len(prefix) :]
        return host.rstrip("/")

    @property
    def host(self) -> str:
        """Boiler host with any scheme prefix and trailing slash removed."""
        return self._host

    @staticmethod
    def _validate(request: Request, extra: dict[str, int]) -> None:
        if not isinstance(request, Request):
            raise ValueError(f"request {request!r} is not a Request member")
        for key, value in extra.items():
            if key in _RESERVED_KEYS:
                raise ValueError(f"extra key {key!r} would override a reserved key")
            if key not in _EXTRA_KEYS:
                raise ValueError(f"unknown extra key {key!r}")
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"extra {key!r} must be an int, got {value!r}")
        if request is Request.ERROR_LOG:
            index = extra.get("object_index")
            if index is None or not 1 <= index <= ERROR_LOG_MAX_INDEX:
                raise ValueError(f"ERROR_LOG requires object_index 1..{ERROR_LOG_MAX_INDEX}")
        if request in (Request.LOAD_SETTINGS, Request.LOAD_STATUS):
            load_no = extra.get("load_no")
            if load_no is not None and not 1 <= load_no <= 5:
                raise ValueError(f"load number {load_no} out of range 1..5")

    async def async_request(self, request: Request, **extra: int) -> dict[str, Any]:
        """Send one read request (object_no stays 100) and return its dump."""
        self._validate(request, extra)
        query: dict[str, Any] = {
            "object_no": READ_OBJECT_NO,
            "object_request": int(request),
            "boiler_no": self._boiler_no,
        }
        query.update(extra)
        url = f"http://{self._host}/cgi-bin/bc2-cgi"
        async with self._lock:
            try:
                async with self._session.get(
                    url,
                    params={"json": json.dumps(query, separators=(",", ":"))},
                    timeout=aiohttp.ClientTimeout(total=self._timeout),
                ) as resp:
                    if resp.status != 200:
                        raise IBCBoilerResponseError(f"request {int(request)}: HTTP {resp.status}")
                    raw = await resp.read()
            except (TimeoutError, aiohttp.ClientError) as err:
                raise IBCBoilerConnectionError(
                    f"request {int(request)}: connection failed: {err}"
                ) from err
        return self._parse(int(request), raw)

    @staticmethod
    def _parse(request_id: int, raw: bytes) -> dict[str, Any]:
        """Parse a response body into a dict with a matching dump key."""
        try:
            data = json.loads(raw.decode("utf-8").strip())
        except ValueError as err:
            raise IBCBoilerResponseError(f"request {request_id}: unparsable response body") from err
        if not isinstance(data, dict):
            raise IBCBoilerResponseError(f"request {request_id}: response is not a JSON object")
        dump = data.get("dump")
        if dump != request_id:
            raise IBCBoilerResponseError(
                f"request {request_id}: missing or mismatched dump (got {dump!r})"
            )
        return data

    async def async_get_site(self) -> dict[str, Any]:
        """Return site info (request 34)."""
        return await self.async_request(Request.SITE)

    async def async_get_boiler_info(self) -> dict[str, Any]:
        """Return model and firmware version (request 11)."""
        return await self.async_request(Request.BOILER_INFO)

    async def async_get_status(self) -> dict[str, Any]:
        """Return live status (request 19)."""
        return await self.async_request(Request.STATUS)

    async def async_get_detail(self) -> dict[str, Any]:
        """Return flow, fan and flame detail (request 20)."""
        return await self.async_request(Request.DETAIL)

    async def async_get_sensors(self) -> dict[str, Any]:
        """Return all temperature sensors (request 27)."""
        return await self.async_request(Request.SENSORS)

    async def async_get_usage(self) -> dict[str, Any]:
        """Return lifetime counters (request 6)."""
        return await self.async_request(Request.USAGE)

    async def async_get_ignition(self) -> dict[str, Any]:
        """Return the ignition module's live state, incl. SIP_Status (request 44)."""
        return await self.async_request(Request.IGNITION)

    async def async_get_load_settings(self, load_no: int) -> dict[str, Any]:
        """Return load settings (request 16, object_index = load number)."""
        self._check_in_range(load_no, "load number", 1, 5)
        return await self.async_request(Request.LOAD_SETTINGS, object_index=load_no)

    async def async_get_load_status(self, load_no: int) -> dict[str, Any]:
        """Return load status (request 32, load_no)."""
        self._check_in_range(load_no, "load number", 1, 5)
        return await self.async_request(Request.LOAD_STATUS, load_no=load_no)

    @staticmethod
    def _check_in_range(value: int, name: str, lo: int, hi: int) -> None:
        if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
            raise ValueError(f"{name} {value} out of range {lo}..{hi}")

    async def async_get_log_entry(self, index: int) -> dict[str, Any]:
        """Return one error-log entry (request 7, index 1..250, index 1 newest)."""
        self._check_in_range(index, "log index", 1, ERROR_LOG_MAX_INDEX)
        return await self.async_request(Request.ERROR_LOG, object_index=index)
