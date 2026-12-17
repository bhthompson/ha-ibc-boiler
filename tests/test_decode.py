"""Tests for the IBC boiler unit-conversion and bit-decoding helpers."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from custom_components.ibc_boiler.decode import (
    decode_faults,
    decode_log_entry,
    decode_sim_faults,
    decode_sim_status,
    decode_warnings,
    fault_severity,
    flame_current_ua,
    flow_gpm,
    is_sim_model,
    live_faults,
    live_warnings,
    log_entry_signature,
    parse_log_timestamp,
    temp_c,
    temp_diff_c,
    with_sim_detail,
)

FIXTURES = Path(__file__).parent / "fixtures"
TZ = ZoneInfo("America/Los_Angeles")


def test_temp_c():
    """Boiler temperatures are raw deg C x4; abs > 650 (and -32766) are invalid."""
    assert temp_c(231) == 57.75
    assert temp_c(-32766) is None
    assert temp_c(None) is None
    assert temp_c(650) == 162.5
    assert temp_c(651) is None
    assert temp_c(-650) == -162.5
    assert temp_c(0) == 0.0


def test_temp_diff_c():
    """Temperature differences use the wider invalid range abs > 800."""
    assert temp_diff_c(44) == 11.0
    assert temp_diff_c(801) is None
    assert temp_diff_c(800) == 200.0


def test_flow_gpm_and_flame_current_ua():
    """Flow is raw x100; flame current is raw / 249 rounded to 2 places."""
    assert flow_gpm(1404) == 14.04
    assert flame_current_ua(1529) == 6.14
    assert flow_gpm(None) is None
    assert flame_current_ua(None) is None


def test_is_sim_model():
    """SIM detection is a case-sensitive substring match."""
    assert is_sim_model("VX 150") is True
    assert is_sim_model("CX 199") is True
    assert is_sim_model("SL 20-115 G3") is True
    assert is_sim_model("SL 20-115 G2") is False
    assert is_sim_model("SL 28-160") is False
    assert is_sim_model(None) is False
    assert is_sim_model("") is False


def test_decode_faults_system_bit():
    assert decode_faults(0, 0, 4, "VX 150") == ["I2C bus 0 communication"]


def test_decode_faults_major_bit_model_variants():
    """0x20 and 0x10 have model-variant names; precedence is SIM > wide > small > default."""
    assert decode_faults(0x20, 0, 0, "VX 150") == ["Vent high pressure"]
    assert decode_faults(0x20, 0, 0, "SL 28-160") == ["Low water cutoff"]
    assert decode_faults(0x10, 0, 0, "SL 70-700") == ["High/low gas pressure"]
    assert decode_faults(0x10, 0, 0, "SL 15-150") == ["Vent high limit"]


def test_decode_faults_sensor_bit():
    assert decode_faults(0x04, 0, 0, "VX 150") == ["Temperature probe error"]
    assert decode_faults(0x04, 0, 0, "SL 28-160") == ["Secondary/indoor sensor"]


def test_decode_faults_ordering():
    """Major bits ascending, then minor, then system."""
    assert decode_faults(0x01, 0x0100, 0x01, "SL 28-160") == [
        "Ignition trials exceeded",
        "Inlet pressure sensor",
        "CAN bus (BoilerNet communication)",
    ]


def test_decode_faults_dedupe():
    """Duplicate names are removed, keeping the first occurrence."""
    assert decode_faults(0, 0x0005, 0, "SL 28-160") == ["Low RPM/air flow"]
    assert decode_faults(0x28, 0, 0, "SL 28-160") == ["Low water cutoff"]


def test_decode_faults_sim_minor_names():
    assert decode_faults(0, 0x0201, 0, "VX 150") == [
        "Flame signal/vent blocked",
        "Fan pressure",
    ]


def test_decode_faults_none_inputs():
    assert decode_faults(None, None, None, None) == []


def test_decode_warnings():
    assert decode_warnings(0) == []
    assert decode_warnings(0x8081) == [
        "Inlet/outlet sensor",
        "Short cycling",
        "Pressure switch",
    ]


def test_decode_sim_status():
    """The 32-bit status may be signed; unknown bits are ignored."""
    assert decode_sim_status(117440512) == []
    assert decode_sim_status(-2147483648) == ["SIM flame detected"]
    assert decode_sim_status(0x41) == ["SIM no spark", "SIM stack over temperature"]


# Captured from the real boiler in an ignition lockout.
LOCKOUT_SIM_STATUS = 654311430  # 0x27000006


def test_decode_sim_faults_leaves_out_normal_operation():
    """Burner on call, gas valve open and flame detected are not problems."""
    assert decode_sim_status(LOCKOUT_SIM_STATUS) == [
        "SIM no flame",
        "SIM max trials",
        "SIM burner on call",
    ]
    assert decode_sim_faults(LOCKOUT_SIM_STATUS) == ["SIM no flame", "SIM max trials"]
    # Running normally (captured): on call, valve open, flame.
    assert decode_sim_faults(-419430400) == []
    assert decode_sim_faults(None) == []


def test_with_sim_detail_replaces_pointers():
    sim = ["SIM no flame", "SIM max trials"]
    assert with_sim_detail(["Short cycling", "See SIM menu/status"], sim) == [
        "Short cycling",
        "SIM no flame",
        "SIM max trials",
    ]
    assert with_sim_detail(["See error log/SIM"], sim) == sim
    # Nothing to add: the pointer stays.
    assert with_sim_detail(["See SIM menu/status"], []) == ["See SIM menu/status"]
    # No pointer: SIM detail is not added.
    assert with_sim_detail(["Short cycling"], sim) == ["Short cycling"]


def test_live_faults_and_warnings():
    lockout = {"MajorError": 1, "MinorError": 0, "SystemError": 0, "WarnFlags": 0x2000}
    assert live_faults(lockout, LOCKOUT_SIM_STATUS, "VX 150") == ["Ignition trials exceeded"]
    assert live_warnings(lockout, LOCKOUT_SIM_STATUS) == ["SIM no flame", "SIM max trials"]
    assert live_warnings(lockout, None) == ["See SIM menu/status"]


def test_live_faults_names_a_bare_error_code():
    """An error code with no error bits still gets a name."""
    assert live_faults({"ErrorCode": 12}, None, "VX 150") == ["Error code 12"]
    assert live_faults({"ErrorCode": 12, "MinorError": 8}, None, "VX 150") == ["No/low water flow"]
    assert live_faults({"ErrorCode": 0}, None, "VX 150") == []


def test_fault_severity():
    assert fault_severity(0, 0, 4) == "system_error"
    assert fault_severity(0x04, 0, 0) == "minor_error"
    assert fault_severity(0, 0x10, 0) == "major_error"
    assert fault_severity(0x01, 0, 4) == "major_error"
    assert fault_severity(0, 0x0100, 4) == "minor_error"
    assert fault_severity(0, 0, 0) == "none"


def test_parse_log_timestamp():
    expected = datetime(2026, 11, 29, 9, 47, 2, tzinfo=TZ)
    assert parse_log_timestamp("11/29/2026", "09:47:02", TZ) == expected
    parsed = parse_log_timestamp("11/29/2026", "09:47:02", TZ)
    assert parsed is not None
    assert parsed.utcoffset() == timedelta(hours=-8)
    assert parse_log_timestamp("13/45/2026", "09:47:02", TZ) is None
    assert parse_log_timestamp(None, None, TZ) is None
    assert parse_log_timestamp("11/29/2026", "garbage", TZ) is None


def test_decode_log_entry_fixture():
    """Decode the newest (log_no 1) entry from the captured error log."""
    entry = json.loads((FIXTURES / "req_7_log.json").read_text())[0]
    result = decode_log_entry(entry, "VX 150", TZ)
    assert result["log_no"] == 1
    assert result["severity"] == "system_error"
    assert result["faults"] == ["I2C bus 0 communication"]
    assert result["sim_status"] == []
    assert result["sim_status_raw"] == "0x07000000"
    assert result["description"] == (
        "Control board error: I2C bus 0 communication (no burner fault)"
    )
    assert result["inlet_pressure_psi"] == 15.4
    assert result["inlet_temp_c"] == 34.25
    assert result["outlet_temp_c"] == 41.25
    assert result["board_temp_c"] == 32.25
    assert result["fan_rpm"] == 400
    assert result["timestamp"] == datetime(2026, 11, 29, 9, 47, 2, tzinfo=TZ)
    assert result["raw"] == entry
    assert result["raw"] is not entry
    assert set(result) == {
        "log_no",
        "timestamp",
        "severity",
        "faults",
        "sim_status",
        "sim_status_raw",
        "description",
        "flame_current_ua",
        "inlet_temp_c",
        "outlet_temp_c",
        "board_temp_c",
        "inlet_pressure_psi",
        "fan_rpm",
        "fan_target_rpm",
        "heat_output_mbh",
        "signature",
        "raw",
    }


def test_decode_log_entry_info():
    """An entry with all error fields zero is info with no fault recorded."""
    entry = {
        "log_no": 99,
        "Date": "01/01/2026",
        "Time": "00:00:00",
        "MajErr": 0,
        "MinErr": 0,
        "SysErr": 0,
        "SIM_Status": 0,
        "SIM_Flame": 0,
        "InletTemp": 0,
        "OutletTemp": 0,
        "BoardTemp": 0,
        "InletPressure": 0,
        "FanRPM": 0,
        "FanTargetRPM": 0,
        "HeatOut": 0,
    }
    result = decode_log_entry(entry, "VX 150", TZ)
    assert result["severity"] == "info"
    assert result["faults"] == []
    assert result["sim_status"] == []
    assert result["description"] == "No fault recorded"


def test_log_entry_signatures():
    """Signatures ignore log_no but are computed for all fixture entries."""
    entries = json.loads((FIXTURES / "req_7_log.json").read_text())
    assert len(entries) == 28
    signatures = [log_entry_signature(entry) for entry in entries]
    # log_no 27 and 28 differ in content (DiffPressure, FanTargetRPM, SIM_Status)
    assert signatures[26] != signatures[27]
    relabeled = dict(entries[27])
    relabeled["log_no"] = 999
    assert log_entry_signature(relabeled) == signatures[27]


def test_decode_log_entry_non_sim_model_ignores_sim_status():
    """SIM status bits only mean something on SIM (G3/CX/EX/VX) controllers."""
    entry = {"log_no": 1, "MajErr": 0, "MinErr": 0, "SysErr": 0, "SIM_Status": 0x41}
    decoded = decode_log_entry(entry, "SL 28-160", ZoneInfo("UTC"))
    assert decoded["sim_status"] == []
    assert decoded["description"] == "No fault recorded"
    decoded = decode_log_entry(entry, "VX 150", ZoneInfo("UTC"))
    assert decoded["sim_status"] == ["SIM no spark", "SIM stack over temperature"]
