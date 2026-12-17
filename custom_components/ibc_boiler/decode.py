"""Unit conversions and error/warning bit decoding for the IBC boiler."""

import json
from datetime import datetime, timedelta, tzinfo
from typing import Any

_SIM_MODEL_MARKERS = ("G3", "CX", "EX", "VX")

# Major error bit names: (default, SIM, 70-700/85-850, 15-150/45-225).
_MAJOR_NAMES: dict[int, tuple[str, str, str, str]] = {
    0x01: ("Ignition trials exceeded",) * 4,
    0x02: ("Module high current",) * 4,
    0x04: (
        "Secondary/indoor sensor",
        "Temperature probe error",
        "Temperature probe error",
        "Secondary/indoor sensor",
    ),
    0x08: ("Low water cutoff",) * 4,
    0x10: ("Roll-out switch", "Roll-out switch", "High/low gas pressure", "Vent high limit"),
    0x20: ("Low water cutoff", "Vent high pressure", "Vent high pressure", "Water high limit"),
    0x40: ("Combi block error",) * 4,
    0x80: ("Version mismatch",) * 4,
}

# Minor error bit names: (default, SIM).
_MINOR_NAMES: dict[int, tuple[str, str]] = {
    0x0001: ("Low RPM/air flow", "Flame signal/vent blocked"),
    0x0002: ("Low RPM/air flow", "Flame signal/vent blocked"),
    0x0004: ("Low RPM/air flow", "Low RPM/air flow"),
    0x0008: ("No/low water flow", "No/low water flow"),
    0x0010: ("Water high limit", "Water high limit"),
    0x0020: ("Vent high limit", "Vent high limit"),
    0x0040: ("Interlock 1 open", "Interlock 1 open"),
    0x0080: ("Interlock 2 open", "Interlock 2 open"),
    0x0100: ("Inlet pressure sensor", "Inlet pressure sensor"),
    0x0200: ("Outlet pressure sensor", "Fan pressure"),
    0x0400: ("No/low water flow", "No/low water flow"),
    0x0800: ("Ignition module", "Low module current"),
    0x1000: ("Reversed flow", "Reversed flow"),
    0x2000: ("See error log/SIM", "See error log/SIM"),
    0x4000: ("Low water pressure", "Low water pressure"),
    0x8000: ("Max delta-T exceeded", "Max delta-T exceeded"),
}

# System error bit names. These are faults inside the control board itself,
# not burner or water faults.
_SYSTEM_NAMES: dict[int, str] = {
    0x01: "CAN bus (BoilerNet communication)",
    0x02: "CGI task (web interface)",
    0x04: "I2C bus 0 communication",
    0x08: "I2C bus 1 communication",
    0x10: "BACnet task",
    0x20: "GPIO expander",
    0x40: "LCD display module/bus",
    0x80: "FRAM memory module",
}

# Warning flag names, bit index 0..15 (bit 0 = 0x0001).
_WARNING_NAMES: tuple[str, ...] = (
    "Inlet/outlet sensor",
    "Remote loop sensor",
    "Cleaning required",
    "Low flame boost",
    "Unoccupied",
    "Output limited",
    "Fire delay",
    "Short cycling",
    "Over max temperature",
    "Remote(s) offline",
    "Failsafe target",
    "Low battery",
    "Vent temperature high",
    "See SIM menu/status",
    "Reversed flow",
    "Pressure switch",
)

# Known SIM status bits; unknown bits are ignored.
_SIM_STATUS_BITS: dict[int, str] = {
    0x00000001: "SIM no spark",
    0x00000002: "SIM no flame",
    0x00000004: "SIM max trials",
    0x00000008: "SIM low water",
    0x00000010: "SIM low flow",
    0x00000020: "SIM outlet over temperature",
    0x00000040: "SIM stack over temperature",
    0x00000080: "SIM outlet sensor",
    0x00000100: "SIM stack sensor",
    0x00000200: "SIM no flame drive",
    0x00000400: "SIM no ignition supply",
    0x00000800: "SIM no 170V",
    0x00001000: "SIM no 3.3V",
    0x00002000: "SIM gas valve voltage",
    0x00004000: "SIM gas valve current",
    0x00008000: "SIM ATD fault",
    0x00010000: "SIM no 60Hz sync",
    0x00040000: "SIM no FCP communication",
    0x00080000: "SIM fail-safe mode",
    0x00100000: "SIM no boiler communication",
    0x20000000: "SIM burner on call",
    0x40000000: "SIM gas valve open",
    0x80000000: "SIM flame detected",
}


def temp_c(raw: int | float | None) -> float | None:
    """Convert a raw boiler temperature (deg C x4) to deg C."""
    if raw is None or abs(raw) > 650:
        return None
    return raw / 4


def temp_diff_c(raw: int | float | None) -> float | None:
    """Convert a raw temperature difference (deg C x4) to deg C."""
    if raw is None or abs(raw) > 800:
        return None
    return raw / 4


def flow_gpm(raw: int | float | None) -> float | None:
    """Convert a raw flow reading (gpm x100) to gpm."""
    if raw is None:
        return None
    return raw / 100


def flame_current_ua(raw: int | float | None) -> float | None:
    """Convert a raw flame current reading to microamperes."""
    if raw is None:
        return None
    return round(raw / 249, 2)


def is_sim_model(model: str | None) -> bool:
    """Return True if the model name indicates a SIM controller."""
    if model is None:
        return False
    return any(marker in model for marker in _SIM_MODEL_MARKERS)


def _major_variant_index(model: str | None) -> int:
    """Index into _MAJOR_NAMES: 0 default, 1 SIM, 2 wide, 3 small."""
    if is_sim_model(model):
        return 1
    if model is not None:
        if "70-700" in model or "85-850" in model:
            return 2
        if "15-150" in model or "45-225" in model:
            return 3
    return 0


def decode_faults(
    major: int | None, minor: int | None, system: int | None, model: str | None
) -> list[str]:
    """Decode major, minor and system error bits into fault names."""
    major = major or 0
    minor = minor or 0
    system = system or 0
    sim = is_sim_model(model)
    variant = _major_variant_index(model)
    names: list[str] = []
    for bit in range(8):
        mask = 1 << bit
        if major & mask:
            names.append(_MAJOR_NAMES[mask][variant])
    for bit in range(16):
        mask = 1 << bit
        if minor & mask:
            names.append(_MINOR_NAMES[mask][1 if sim else 0])
    for bit in range(8):
        mask = 1 << bit
        if system & mask:
            names.append(_SYSTEM_NAMES[mask])
    seen: set[str] = set()
    unique: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            unique.append(name)
    return unique


def decode_warnings(warn_flags: int | None) -> list[str]:
    """Decode the WarnFlags bitfield into warning names, ascending bits."""
    value = warn_flags or 0
    return [name for index, name in enumerate(_WARNING_NAMES) if value & (1 << index)]


def decode_sim_status(sim_status: int | None) -> list[str]:
    """Decode a 32-bit (possibly signed) SIM status word into names."""
    value = (sim_status or 0) & 0xFFFFFFFF
    return [name for bit, name in sorted(_SIM_STATUS_BITS.items()) if value & bit]


# SIM status bits that report normal operation rather than a problem.
_SIM_INFO_BITS = 0x20000000 | 0x40000000 | 0x80000000

# Names of the boiler's own fault and warning bits that only say "the detail
# is in the SIM (ignition module) status".
_SIM_POINTERS = frozenset({_MINOR_NAMES[0x2000][0], _WARNING_NAMES[13]})


def decode_sim_faults(sim_status: int | None) -> list[str]:
    """Decode only the problem bits of a SIM status word (no burner/valve/flame state)."""
    value = (sim_status or 0) & 0xFFFFFFFF & ~_SIM_INFO_BITS
    return decode_sim_status(value)


def with_sim_detail(names: list[str], sim_faults: list[str]) -> list[str]:
    """Replace the boiler's "see SIM" pointers with the SIM's own fault names.

    The pointer is kept when the SIM reports no problem, so nothing is lost.
    """
    if not sim_faults:
        return names
    expanded: list[str] = []
    for name in names:
        expanded.extend(sim_faults if name in _SIM_POINTERS else [name])
    return list(dict.fromkeys(expanded))


def live_faults(status: dict[str, Any], sim_status: int | None, model: str | None) -> list[str]:
    """Return the names of the faults in a live status reading (request 19).

    A non-zero ErrorCode with no error bits set is shown as "Error code N",
    so a fault is never reported without a name.
    """
    names = decode_faults(
        status.get("MajorError"), status.get("MinorError"), status.get("SystemError"), model
    )
    if not names and (code := status.get("ErrorCode")):
        names = [f"Error code {code}"]
    return with_sim_detail(names, decode_sim_faults(sim_status))


def live_warnings(status: dict[str, Any], sim_status: int | None) -> list[str]:
    """Return the names of the warnings in a live status reading (request 19)."""
    return with_sim_detail(decode_warnings(status.get("WarnFlags")), decode_sim_faults(sim_status))


def fault_severity(major: int | None, minor: int | None, system: int | None) -> str:
    """Classify error bits as major_error, minor_error, system_error or none."""
    major = major or 0
    minor = minor or 0
    system = system or 0
    if major & ~0x04 or minor & 0x30:
        return "major_error"
    if minor or major & 0x04:
        return "minor_error"
    if system:
        return "system_error"
    return "none"


def parse_log_timestamp(date: str | None, time: str | None, tz: tzinfo) -> datetime | None:
    """Parse MM/DD/YYYY and HH:MM:SS into an aware datetime in tz; never raises."""
    try:
        if date is None or time is None:
            return None
        month, day, year = (int(part) for part in date.split("/"))
        hour, minute, second = (int(part) for part in time.split(":"))
        return datetime(year, month, day, hour, minute, second, tzinfo=tz)
    except (TypeError, ValueError):
        return None


def log_entry_signature(entry: dict[str, Any]) -> str:
    """Signature of a log entry for change detection, ignoring log_no."""
    without_no = {key: value for key, value in entry.items() if key != "log_no"}
    return json.dumps(without_no, sort_keys=True)


def describe_fault(severity: str, faults: list[str], sim_status: list[str]) -> str:
    """Summarize a log entry's faults in one line."""
    names = faults + sim_status
    if not names:
        return "No fault recorded"
    if severity == "system_error":
        # Only control-board bits are set: the burner itself did not fault.
        return f"Control board error: {', '.join(names)} (no burner fault)"
    return ", ".join(names)


def decode_log_entry(entry: dict[str, Any], model: str | None, tz: tzinfo) -> dict[str, Any]:
    """Decode one raw error-log entry into a flat result dict."""
    faults = decode_faults(entry.get("MajErr"), entry.get("MinErr"), entry.get("SysErr"), model)
    sim_status = decode_sim_status(entry.get("SIM_Status")) if is_sim_model(model) else []
    severity = fault_severity(entry.get("MajErr"), entry.get("MinErr"), entry.get("SysErr"))
    if severity == "none":
        severity = "info"
    inlet_pressure = entry.get("InletPressure")
    sim_raw = entry.get("SIM_Status")
    return {
        "log_no": entry.get("log_no"),
        "timestamp": parse_log_timestamp(entry.get("Date"), entry.get("Time"), tz),
        "severity": severity,
        "faults": faults,
        "sim_status": sim_status,
        "description": describe_fault(severity, faults, sim_status),
        "sim_status_raw": f"0x{sim_raw & 0xFFFFFFFF:08X}" if isinstance(sim_raw, int) else None,
        "flame_current_ua": flame_current_ua(entry.get("SIM_Flame")),
        "inlet_temp_c": temp_c(entry.get("InletTemp")),
        "outlet_temp_c": temp_c(entry.get("OutletTemp")),
        "board_temp_c": temp_c(entry.get("BoardTemp")),
        "inlet_pressure_psi": inlet_pressure / 10 if inlet_pressure is not None else None,
        "fan_rpm": entry.get("FanRPM"),
        "fan_target_rpm": entry.get("FanTargetRPM"),
        "heat_output_mbh": entry.get("HeatOut"),
        "signature": log_entry_signature(entry),
        "raw": dict(entry),
    }


# Snapshots of one incident are written within a second or two of each other.
_INCIDENT_WINDOW = timedelta(seconds=5)


def _error_bits(entry: dict[str, Any]) -> tuple[int, int, int]:
    raw = entry.get("raw", {})
    return (raw.get("MajErr") or 0, raw.get("MinErr") or 0, raw.get("SysErr") or 0)


def same_incident(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Return True if two decoded log entries record the same incident.

    They must have the same error bits and be logged within a few seconds.
    """
    ta, tb = a.get("timestamp"), b.get("timestamp")
    if ta is None or tb is None:
        return False
    return abs(ta - tb) <= _INCIDENT_WINDOW and _error_bits(a) == _error_bits(b)


def group_log_incidents(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge adjacent decoded log entries that record one incident.

    The boiler often writes two snapshots for one fault in the same second.
    The result keeps the input order. Each incident carries the newest
    snapshot's readings, the union of fault names from all of its snapshots,
    and the boiler log numbers it was built from.
    """
    groups: list[list[dict[str, Any]]] = []
    for entry in entries:
        if groups and same_incident(groups[-1][0], entry):
            groups[-1].append(entry)
        else:
            groups.append([entry])

    incidents: list[dict[str, Any]] = []
    for group in groups:
        faults = list(dict.fromkeys(name for e in group for name in e["faults"]))
        sim_status = list(dict.fromkeys(name for e in group for name in e["sim_status"]))
        incidents.append(
            {
                **group[0],
                "faults": faults,
                "sim_status": sim_status,
                "description": describe_fault(group[0]["severity"], faults, sim_status),
                "log_nos": [e.get("log_no") for e in group],
                "snapshots": len(group),
            }
        )
    return incidents
