# Task 01: Boiler API client and decoding helpers (no Home Assistant imports)

## Goal

Today the repo has only a scaffold. After this task it has two pure-Python modules that the
Home Assistant layer (written separately, do NOT touch it) will import:

- `custom_components/ibc_boiler/api.py`: an async aiohttp client for the boiler's read-only JSON CGI.
- `custom_components/ibc_boiler/decode.py`: unit conversions and error/warning bit decoding.

Both are covered by tests in `tests/test_api.py` and `tests/test_decode.py`.

Neither module may import `homeassistant`. Only the standard library and `aiohttp`.

## Background: the boiler protocol (verified against a real IBC VX 150)

- One endpoint: `GET http://<host>/cgi-bin/bc2-cgi?json=<url-encoded JSON>`.
- Read query JSON: `{"object_no": 100, "object_request": <id>, "boiler_no": 0}` plus optional
  extra integer keys (`"object_index"`, `"load_no"`).
- **`object_no` MUST always be 100.** Any other value makes the boiler WRITE settings. The client
  must not let callers change it.
- Serialize the query JSON compactly: `json.dumps(query, separators=(",", ":"))`, and pass it via
  aiohttp `params={"json": ...}`.
- The response body is JSON with leading blank lines, served as `text/html`. Use
  `await resp.text()` then `json.loads(text.strip())`. Never use `resp.json()` (content type is wrong).
- A good response has `"dump": <the same id that was requested>`.
- A refused request can come back as HTTP 500 with an HTML page, or as HTTP 200 JSON like
  `{"object_no": 201, "fail_code": 1, "operation": 7, "object_index": -1}` (no `dump` key).
- The embedded web server is old and slow: never send requests to it concurrently.
- **DANGER:** error-log request 7 with `"object_index": 255` CLEARS the boiler's error log. Valid
  log indexes are 1..250. Index 1 is the newest entry.
- Real captured responses are in `tests/fixtures/` (`req_<id>.json`, `req_32_load1.json`,
  `req_7_log.json` = list of all 28 log entries, index 1 first). Use them in tests.

## Rules (decided)

### api.py

```python
READ_OBJECT_NO = 100
ERROR_LOG_MAX_INDEX = 250

class Request(IntEnum):
    USAGE = 6            # lifetime counters, incl. "LogEntries"
    ERROR_LOG = 7        # needs object_index 1..250
    BOILER_INFO = 11     # model, fwversion
    STANDARD = 13
    ADV_SETTINGS = 15
    LOAD_SETTINGS = 16   # needs object_index = load number 1..5
    STATUS = 19          # live status
    DETAIL = 20          # flow, fan, flame
    CLOCK = 24
    SENSORS = 27         # all temperature sensors
    LOAD_STATUS = 32     # needs load_no 1..5
    SITE = 34            # mac, ip, site_name
    IGNITION = 44

class IBCBoilerError(Exception): ...
class IBCBoilerConnectionError(IBCBoilerError): ...   # timeout, connection refused, aiohttp.ClientError
class IBCBoilerResponseError(IBCBoilerError): ...     # non-200 HTTP, unparsable body, non-dict JSON,
                                                      # missing/mismatched "dump", fail_code reply

class IBCBoilerClient:
    def __init__(self, host: str, session: aiohttp.ClientSession, *,
                 boiler_no: int = 0, timeout: float = 10.0) -> None
    @property
    def host(self) -> str
    async def async_request(self, request: Request, **extra: int) -> dict[str, Any]
    async def async_get_site(self) -> dict[str, Any]          # Request.SITE
    async def async_get_boiler_info(self) -> dict[str, Any]   # Request.BOILER_INFO
    async def async_get_status(self) -> dict[str, Any]        # Request.STATUS
    async def async_get_detail(self) -> dict[str, Any]        # Request.DETAIL
    async def async_get_sensors(self) -> dict[str, Any]       # Request.SENSORS
    async def async_get_usage(self) -> dict[str, Any]         # Request.USAGE
    async def async_get_load_settings(self, load_no: int) -> dict[str, Any]  # 16, object_index=load_no
    async def async_get_load_status(self, load_no: int) -> dict[str, Any]    # 32, load_no=load_no
    async def async_get_log_entry(self, index: int) -> dict[str, Any]        # 7, object_index=index
```

- `async_request` raises `ValueError` (before any network I/O) if `request` is not a member of
  `Request`, if any `extra` key is not one of `object_index`, `load_no`, if any extra value is not an
  `int` (bool is not allowed), or if an extra key would override `object_no`, `object_request` or
  `boiler_no`.
- `async_get_log_entry` raises `ValueError` unless `1 <= index <= ERROR_LOG_MAX_INDEX`. Also in
  `async_request`: if `request is Request.ERROR_LOG`, `object_index` must be present and in 1..250,
  else `ValueError`. (Defense in depth against index 255.)
- `load_no` for 16/32 must be 1..5, else `ValueError`.
- `host` is stored with any `http://` / `https://` prefix and any trailing `/` removed.
  URL = `f"http://{host}/cgi-bin/bc2-cgi"`.
- All requests go through one `asyncio.Lock` per client instance, so at most one is in flight.
- Timeout: `aiohttp.ClientTimeout(total=timeout)`. `TimeoutError` and `aiohttp.ClientError` become
  `IBCBoilerConnectionError` (chain with `from err`).
- Error messages must include the request id (e.g. `"request 19: HTTP 500"`).

### decode.py

Temperatures from the boiler are degrees Celsius x 4 (231 means 57.75 C). Disconnected sensors
read -32766.

```python
def temp_c(raw: int | float | None) -> float | None
    # None if raw is None or abs(raw) > 650; else raw / 4
def temp_diff_c(raw: int | float | None) -> float | None
    # None if raw is None or abs(raw) > 800; else raw / 4
def flow_gpm(raw: int | float | None) -> float | None        # raw / 100, None passthrough
def flame_current_ua(raw: int | float | None) -> float | None  # round(raw / 249, 2), None passthrough
def is_sim_model(model: str | None) -> bool
    # True if model contains any of "G3", "CX", "EX", "VX" (case-sensitive substring). None -> False
def decode_faults(major: int, minor: int, system: int, model: str | None) -> list[str]
def decode_warnings(warn_flags: int) -> list[str]
def decode_sim_status(sim_status: int) -> list[str]
def fault_severity(major: int, minor: int, system: int) -> str
    # one of "major_error", "minor_error", "system_error", "none"
def parse_log_timestamp(date: str | None, time: str | None, tz: datetime.tzinfo) -> datetime | None
def log_entry_signature(entry: dict[str, Any]) -> str
def decode_log_entry(entry: dict[str, Any], model: str | None, tz: datetime.tzinfo) -> dict[str, Any]
```

Bit tables (exact names; these are user-facing). "SIM" means `is_sim_model(model)` is True.

Major (`MajorError` / `MajErr`), 8 bits:

| bit | default name | SIM name | model contains "70-700" or "85-850" | model contains "15-150" or "45-225" |
|---|---|---|---|---|
| 0x01 | Ignition trials exceeded | same | same | same |
| 0x02 | Module high current | same | same | same |
| 0x04 | Secondary/indoor sensor | Temperature probe error | Temperature probe error | Secondary/indoor sensor |
| 0x08 | Low water cutoff | same | same | same |
| 0x10 | Roll-out switch | Roll-out switch | High/low gas pressure | Vent high limit |
| 0x20 | Low water cutoff | Vent high pressure | Vent high pressure | Water high limit |
| 0x40 | Combi block error | same | same | same |
| 0x80 | Version mismatch | same | same | same |

Model variant precedence: SIM first, then 70-700/85-850, then 15-150/45-225, then default.

Minor (`MinorError` / `MinErr`), 16 bits:

| bit | default name | SIM name |
|---|---|---|
| 0x0001 | Low RPM/air flow | Flame signal/vent blocked |
| 0x0002 | Low RPM/air flow | Flame signal/vent blocked |
| 0x0004 | Low RPM/air flow | Low RPM/air flow |
| 0x0008 | No/low water flow | same |
| 0x0010 | Water high limit | same |
| 0x0020 | Vent high limit | same |
| 0x0040 | Interlock 1 open | same |
| 0x0080 | Interlock 2 open | same |
| 0x0100 | Inlet pressure sensor | same |
| 0x0200 | Outlet pressure sensor | Fan pressure |
| 0x0400 | No/low water flow | same |
| 0x0800 | Ignition module | Low module current |
| 0x1000 | Reversed flow | same |
| 0x2000 | See error log/SIM | same |
| 0x4000 | Low water pressure | same |
| 0x8000 | Max delta-T exceeded | same |

System (`SystemError` / `SysErr`), 8 bits: 0x01 "CAN bus (BoilerNet communication)",
0x02 "CGI task", 0x04 "I2C bus 0", 0x08 "I2C bus 1", 0x10 "BACnet task", 0x20 "GPIO expander",
0x40 "LCD module/bus", 0x80 "FRAM module".

Warnings (`WarnFlags`), bit index 0..15 (bit 0 = 0x0001):
"Inlet/outlet sensor", "Remote loop sensor", "Cleaning required", "Low flame boost", "Unoccupied",
"Output limited", "Fire delay", "Short cycling", "Over max temperature", "Remote(s) offline",
"Failsafe target", "Low battery", "Vent temperature high", "See SIM menu/status", "Reversed flow",
"Pressure switch".

SIM status (`SIM_Status`), 32-bit; the JSON value may be NEGATIVE (signed). Mask with
`& 0xFFFFFFFF` first. Known bits:
0x00000001 "SIM no spark", 0x00000002 "SIM no flame", 0x00000004 "SIM max trials",
0x00000008 "SIM low water", 0x00000010 "SIM low flow", 0x00000020 "SIM outlet over temperature",
0x00000040 "SIM stack over temperature", 0x00000080 "SIM outlet sensor",
0x00000100 "SIM stack sensor", 0x00000200 "SIM no flame drive", 0x00000400 "SIM no ignition supply",
0x00000800 "SIM no 170V", 0x00001000 "SIM no 3.3V", 0x00002000 "SIM gas valve voltage",
0x00004000 "SIM gas valve current", 0x00008000 "SIM ATD fault", 0x00010000 "SIM no 60Hz sync",
0x00040000 "SIM no FCP communication", 0x00080000 "SIM fail-safe mode",
0x00100000 "SIM no boiler communication", 0x20000000 "SIM burner on call",
0x40000000 "SIM gas valve open", 0x80000000 "SIM flame detected".
Unknown SIM bits are ignored (they appear in real logs, e.g. 117440512 = 0x07000000 -> []).

Ordering and dedupe for `decode_faults`: major bits ascending, then minor bits ascending, then
system bits ascending. Remove duplicate names, keeping the first occurrence
(e.g. minor 0x0005, non-SIM -> `["Low RPM/air flow"]`). All other decoders: ascending bit order.
Inputs may be None: treat None as 0 in all decoders.

`fault_severity`: `"major_error"` if `major & ~0x04` or `minor & 0x30`; else `"minor_error"` if
`minor` or `major & 0x04`; else `"system_error"` if `system`; else `"none"`.
(The boiler treats minor bits 0x10/0x20 as major and major bit 0x04 as minor.)

`parse_log_timestamp`: log entries use `"Date": "MM/DD/YYYY"` and `"Time": "HH:MM:SS"`.
Return an aware datetime in `tz` (use `datetime(..., tzinfo=tz)` with a `zoneinfo.ZoneInfo`; do NOT
use `tz.localize`). Return None on any parse failure or None input. Never raise.

`log_entry_signature`: `json.dumps({k: v for k, v in entry.items() if k != "log_no"},
sort_keys=True)`. Used to detect which entries are new; entries with identical content but a
different `log_no` have the same signature.

`decode_log_entry` returns a new dict with exactly these keys:

| key | value |
|---|---|
| `log_no` | `entry.get("log_no")` |
| `timestamp` | `parse_log_timestamp(entry.get("Date"), entry.get("Time"), tz)` |
| `severity` | `fault_severity(MajErr, MinErr, SysErr)`; if that is `"none"` use `"info"` |
| `faults` | `decode_faults(MajErr, MinErr, SysErr, model)` |
| `sim_status` | `decode_sim_status(SIM_Status)` if `is_sim_model(model)` else `[]` |
| `description` | `", ".join(faults + sim_status)` or `"No fault recorded"` if both empty |
| `flame_current_ua` | `flame_current_ua(SIM_Flame)` |
| `inlet_temp_c` / `outlet_temp_c` / `board_temp_c` | `temp_c` of InletTemp / OutletTemp / BoardTemp |
| `inlet_pressure_psi` | `InletPressure / 10` (None passthrough) |
| `fan_rpm` / `fan_target_rpm` | FanRPM / FanTargetRPM |
| `heat_output_mbh` | HeatOut |
| `signature` | `log_entry_signature(entry)` |
| `raw` | `dict(entry)` (a copy) |

## Steps

1. `custom_components/ibc_boiler/api.py` as above.
2. `custom_components/ibc_boiler/decode.py` as above.
3. `tests/test_api.py`, `tests/test_decode.py`.

Do not modify any other file. In particular do not edit `custom_components/ibc_boiler/__init__.py`,
`manifest.json`, `pyproject.toml`, `tests/conftest.py`, the fixtures, or this task file.

## Tests (write these first)

Test-harness pitfalls (the repo uses `pytest-homeassistant-custom-component`):
- Network sockets are blocked by default. Every test that starts a server or opens a client
  connection must request the `socket_enabled` fixture: `async def test_x(socket_enabled): ...`.
- Only 127.0.0.1 is reachable. Use `aiohttp.test_utils.TestServer` with an `aiohttp.web`
  app as the fake boiler; build the client with `host=f"127.0.0.1:{server.port}"`.
- `asyncio_mode = "auto"` is set; plain `async def test_...` works. Close every `ClientSession`
  and `TestServer` (use `async with`), or the harness fails the test for lingering tasks.
- Load fixtures with `json.loads((Path(__file__).parent / "fixtures" / name).read_text())`.

The fake boiler handler: parse `request.query["json"]` with `json.loads`, record the parsed query
and the raw query string, and return `web.Response(text="\n\n" + json.dumps(fixture),
content_type="text/html")`.

### test_api.py

1. `async_get_status()` returns the req_19 fixture dict; the recorded query is exactly
   `{"object_no": 100, "object_request": 19, "boiler_no": 0}` and the raw `json` value contains no
   spaces.
2. Each `async_get_*` helper sends the right `object_request` and extras:
   `async_get_load_status(1)` -> `load_no: 1`; `async_get_load_settings(1)` -> `object_index: 1`;
   `async_get_log_entry(3)` -> `object_index: 3`.
3. `async_get_log_entry` with 0, 251, 255, -1 raises `ValueError` and the server records NO request.
4. `async_request(Request.ERROR_LOG)` without object_index -> `ValueError`;
   with `object_index=255` -> `ValueError`.
5. `async_request` with `object_no=7` or `object_request=1` or `boiler_no=2` or `foo=1` or
   `object_index=True` or `object_index="1"` -> `ValueError`, no request recorded.
6. `async_request(30)` (a plain int, not a `Request` member) -> `ValueError`.
7. Load numbers 0 and 6 -> `ValueError` for both load helpers.
8. HTTP 500 with an HTML body -> `IBCBoilerResponseError`, message contains `"19"`.
9. 200 with `{"object_no": 201, "fail_code": 1}` -> `IBCBoilerResponseError`.
10. 200 with a `dump` that does not match the request -> `IBCBoilerResponseError`.
11. 200 with body `"not json"` and with body `"[1, 2]"` -> `IBCBoilerResponseError`.
12. Handler sleeps 1 s, client timeout 0.2 -> `IBCBoilerConnectionError`.
13. Connection refused: start and stop a `TestServer`, then use its old port ->
    `IBCBoilerConnectionError`.
14. Serialization: handler increments an in-flight counter, sleeps 0.05 s, decrements; record the
    max. `asyncio.gather` 5 `async_get_status()` calls -> max in-flight == 1.
15. Host normalization: `IBCBoilerClient("http://1.2.3.4/", session).host == "1.2.3.4"`.

### test_decode.py

1. `temp_c`: 231 -> 57.75; -32766 -> None; None -> None; 650 -> 162.5; 651 -> None;
   -650 -> -162.5; 0 -> 0.0.
2. `temp_diff_c`: 44 -> 11.0; 801 -> None; 800 -> 200.0.
3. `flow_gpm(1404)` -> 14.04; `flame_current_ua(1529)` -> 6.14; both pass None through.
4. `is_sim_model`: "VX 150" True, "CX 199" True, "SL 20-115 G3" True, "SL 20-115 G2" False,
   "SL 28-160" False, None False, "" False.
5. `decode_faults(0, 0, 4, "VX 150") == ["I2C bus 0"]`.
6. `decode_faults(0x20, 0, 0, "VX 150") == ["Vent high pressure"]`;
   `decode_faults(0x20, 0, 0, "SL 28-160") == ["Low water cutoff"]`;
   `decode_faults(0x10, 0, 0, "SL 70-700") == ["High/low gas pressure"]`;
   `decode_faults(0x10, 0, 0, "SL 15-150") == ["Vent high limit"]`.
7. `decode_faults(0x04, 0, 0, "VX 150") == ["Temperature probe error"]`,
   `decode_faults(0x04, 0, 0, "SL 28-160") == ["Secondary/indoor sensor"]`.
8. Ordering: `decode_faults(0x01, 0x0100, 0x01, "SL 28-160") ==
   ["Ignition trials exceeded", "Inlet pressure sensor", "CAN bus (BoilerNet communication)"]`.
9. Dedupe: `decode_faults(0, 0x0005, 0, "SL 28-160") == ["Low RPM/air flow"]`;
   `decode_faults(0x28, 0, 0, "SL 28-160") == ["Low water cutoff"]`.
10. SIM minor names: `decode_faults(0, 0x0201, 0, "VX 150") ==
    ["Flame signal/vent blocked", "Fan pressure"]`.
11. `decode_faults(None, None, None, None) == []`.
12. `decode_warnings(0) == []`; `decode_warnings(0x8081) ==
    ["Inlet/outlet sensor", "Short cycling", "Pressure switch"]`.
13. `decode_sim_status(117440512) == []`; `decode_sim_status(-2147483648) == ["SIM flame detected"]`;
    `decode_sim_status(0x41) == ["SIM no spark", "SIM stack over temperature"]`.
14. `fault_severity`: (0,0,4) -> "system_error"; (0x04,0,0) -> "minor_error";
    (0,0x10,0) -> "major_error"; (0x01,0,4) -> "major_error"; (0,0x0100,4) -> "minor_error";
    (0,0,0) -> "none".
15. `parse_log_timestamp("11/29/2026", "09:47:02", ZoneInfo("America/Los_Angeles"))` ==
    `datetime(2026, 11, 29, 9, 47, 2, tzinfo=ZoneInfo("America/Los_Angeles"))` and its
    `utcoffset()` is -8 h; `("13/45/2026", "09:47:02")` -> None; `(None, None)` -> None;
    `("11/29/2026", "garbage")` -> None.
16. `decode_log_entry` on fixture log entry index 0 (log_no 1) with model "VX 150", tz
    America/Los_Angeles: `log_no == 1`, `severity == "system_error"`, `faults == ["I2C bus 0"]`,
    `sim_status == []`, `description == "I2C bus 0"`, `inlet_pressure_psi == 15.4`,
    `inlet_temp_c == 34.25`, `outlet_temp_c == 41.25`, `board_temp_c == 32.25`,
    `fan_rpm == 400`, `timestamp == datetime(2026, 11, 29, 9, 47, 2, tzinfo=tz)`, `raw` equals the
    entry but is not the same object, and the key set is exactly the table above.
17. A synthetic entry with all error fields 0 -> `severity == "info"`,
    `description == "No fault recorded"`.
18. Signatures: fixture entries log_no 27 and 28 have different signatures; an entry and a copy with
    a different `log_no` have the same signature; all 28 fixture signatures are computed without error.

## Acceptance

All of these must pass (run from the repo root):

```
.venv/bin/pytest -q -p no:cacheprovider tests/test_api.py tests/test_decode.py
.venv/bin/ruff check custom_components/ibc_boiler/api.py custom_components/ibc_boiler/decode.py tests/test_api.py tests/test_decode.py
.venv/bin/ruff format --check custom_components/ibc_boiler/api.py custom_components/ibc_boiler/decode.py tests/test_api.py tests/test_decode.py
```

Use `.venv/bin/ruff format <files>` to format. Type hints on all public functions; module and
public-function docstrings (one line is fine).

Rough budget: api.py <= 180 lines, decode.py <= 260 lines, tests <= 500 lines total.

## Out of scope

Home Assistant entities, config flow, coordinator, manifest, README. Writing to the boiler in any
way. Requests to a real boiler (tests must use the local fake server only).
