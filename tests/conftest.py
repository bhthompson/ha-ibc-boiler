"""Shared fixtures for the IBC Boiler tests."""

from __future__ import annotations

import copy
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ibc_boiler.api import ERROR_LOG_MAX_INDEX
from custom_components.ibc_boiler.const import DOMAIN

FIXTURES = Path(__file__).parent / "fixtures"
HOST = "192.168.1.50"
MAC = "7c:6a:b3:00:00:01"


def load_fixture(name: str) -> Any:
    """Load a JSON fixture captured from a real IBC VX 150."""
    return json.loads((FIXTURES / name).read_text())


class FakeBoiler:
    """Stands in for IBCBoilerClient, serving captured fixture data."""

    def __init__(self) -> None:
        self.responses: dict[str, dict[str, Any]] = {
            "site": load_fixture("req_34.json"),
            "boiler_info": load_fixture("req_11.json"),
            "status": load_fixture("req_19.json"),
            "detail": load_fixture("req_20.json"),
            "sensors": load_fixture("req_27.json"),
            "usage": load_fixture("req_6.json"),
            "load_settings": load_fixture("req_16.json"),
            "ignition": load_fixture("req_44.json"),
        }
        # Raw log entries, newest first, as the boiler numbers them.
        self.log: list[dict[str, Any]] = load_fixture("req_7_log.json")
        self.log_requests: list[int] = []
        self.fail: Exception | None = None
        self.fail_log: Exception | None = None
        self.fail_ignition: Exception | None = None
        self.ignition_requests = 0
        self.host = HOST

    def _get(self, name: str) -> dict[str, Any]:
        if self.fail:
            raise self.fail
        return copy.deepcopy(self.responses[name])

    async def async_get_site(self) -> dict[str, Any]:
        return self._get("site")

    async def async_get_boiler_info(self) -> dict[str, Any]:
        return self._get("boiler_info")

    async def async_get_status(self) -> dict[str, Any]:
        return self._get("status")

    async def async_get_detail(self) -> dict[str, Any]:
        return self._get("detail")

    async def async_get_sensors(self) -> dict[str, Any]:
        return self._get("sensors")

    async def async_get_usage(self) -> dict[str, Any]:
        usage = self._get("usage")
        usage["LogEntries"] = len(self.log)
        return usage

    async def async_get_ignition(self) -> dict[str, Any]:
        self.ignition_requests += 1
        if self.fail_ignition:
            raise self.fail_ignition
        return self._get("ignition")

    def set_ignition_lockout(self) -> None:
        """Serve the readings captured from the real boiler in an ignition lockout.

        The boiler was calling for heat but could not light: "Ignition trials
        exceeded", with the warning pointing at the SIM, whose status said
        no flame and max trials.
        """
        self.responses["status"].update(
            Status="Standby",
            Warnings="SIM - See SIM Status",
            MajorError=0x01,
            WarnFlags=0x2000,
            MBH=0,
        )
        self.responses["ignition"]["SIP_Status"] = 654311430  # 0x27000006

    def set_stuck_call(self) -> None:
        """Serve the SIM calling for heat with the controller in Standby.

        Seen on the real boiler between lockouts: no fault bits, no demand,
        but the SIM's "burner on call" bit set (0x27000000).
        """
        self.responses["status"].update(Status="Standby", Status_Enum=0, MBH=0, Pumps=0)
        self.responses["ignition"]["SIP_Status"] = 654311424  # 0x27000000

    def set_standby(self) -> None:
        """Serve a normal Standby: no demand and no call (0x07000000)."""
        self.responses["status"].update(Status="Standby", Status_Enum=0, MBH=0, Pumps=0)
        self.responses["ignition"]["SIP_Status"] = 117440512  # 0x07000000

    def clear_faults(self) -> None:
        """Serve the original, fault-free readings."""
        self.responses["status"] = load_fixture("req_19.json")
        self.responses["ignition"] = load_fixture("req_44.json")

    async def async_get_load_settings(self, load_no: int) -> dict[str, Any]:
        return self._get("load_settings")

    async def async_get_log_entry(self, index: int) -> dict[str, Any]:
        assert 1 <= index <= ERROR_LOG_MAX_INDEX, index
        self.log_requests.append(index)
        if self.fail_log:
            raise self.fail_log
        if self.fail:
            raise self.fail
        return {**self.log[index - 1], "log_no": index}

    def add_log_entry(self, **changes: Any) -> dict[str, Any]:
        """Prepend a new entry, like the boiler does, keeping at most 250."""
        entry = {**self.log[0], **changes}
        self.log = [entry, *self.log][:ERROR_LOG_MAX_INDEX]
        return entry


@pytest.fixture
def fake_boiler() -> Generator[FakeBoiler]:
    """Patch the client class everywhere the integration builds one."""
    boiler = FakeBoiler()
    with (
        patch("custom_components.ibc_boiler.IBCBoilerClient", return_value=boiler),
        patch("custom_components.ibc_boiler.config_flow.IBCBoilerClient", return_value=boiler),
    ):
        yield boiler


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry for the fixture boiler."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="IBC VX 150",
        unique_id=MAC,
        data={CONF_HOST: HOST},
    )
    entry.add_to_hass(hass)
    return entry
