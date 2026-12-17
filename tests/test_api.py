"""Tests for the IBC boiler API client (local fake server on 127.0.0.1 only)."""

import asyncio
import json
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.ibc_boiler.api import (
    IBCBoilerClient,
    IBCBoilerConnectionError,
    IBCBoilerResponseError,
    Request,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    """Load a captured boiler response fixture."""
    return json.loads((FIXTURES / name).read_text())


class FakeBoiler:
    """Handler that records queries and returns a canned boiler response."""

    def __init__(
        self,
        body: object | None = None,
        *,
        status: int = 200,
        raw_body: str | None = None,
        sleep_s: float = 0.0,
    ) -> None:
        self.queries: list[dict] = []
        self.raw: list[str] = []
        self._body = body
        self._status = status
        self._raw_body = raw_body
        self._sleep_s = sleep_s

    async def __call__(self, request: web.Request) -> web.Response:
        raw = request.query["json"]
        self.raw.append(raw)
        self.queries.append(json.loads(raw))
        if self._sleep_s:
            await asyncio.sleep(self._sleep_s)
        if self._raw_body is not None:
            return web.Response(text=self._raw_body, status=self._status, content_type="text/html")
        return web.Response(
            text="\n\n" + json.dumps(self._body),
            status=self._status,
            content_type="text/html",
        )


def make_app(handler: object) -> web.Application:
    """Build an app exposing the boiler CGI path."""

    async def handle(request: web.Request) -> web.Response:
        return await handler(request)

    app = web.Application()
    app.router.add_get("/cgi-bin/bc2-cgi", handle)
    return app


async def test_get_status(socket_enabled):
    """The read query is exact, object_no stays 100, serialization is compact."""
    fixture = load_fixture("req_19.json")
    boiler = FakeBoiler(fixture)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        result = await client.async_get_status()
    assert result == fixture
    assert boiler.queries == [{"object_no": 100, "object_request": 19, "boiler_no": 0}]
    assert " " not in boiler.raw[0]


async def test_ignition_helper(socket_enabled):
    fixture = load_fixture("req_44.json")
    boiler = FakeBoiler(fixture)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        result = await client.async_get_ignition()
    assert result == fixture
    assert boiler.queries == [{"object_no": 100, "object_request": 44, "boiler_no": 0}]


async def test_load_status_helper(socket_enabled):
    fixture = load_fixture("req_32_load1.json")
    boiler = FakeBoiler(fixture)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        result = await client.async_get_load_status(1)
    assert result == fixture
    assert boiler.queries == [
        {"object_no": 100, "object_request": 32, "boiler_no": 0, "load_no": 1}
    ]


async def test_load_settings_helper(socket_enabled):
    fixture = load_fixture("req_16.json")
    boiler = FakeBoiler(fixture)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        result = await client.async_get_load_settings(1)
    assert result == fixture
    assert boiler.queries == [
        {"object_no": 100, "object_request": 16, "boiler_no": 0, "object_index": 1}
    ]


async def test_log_entry_helper(socket_enabled):
    # A single log entry (dict) with dump 7; the full log list is non-dict JSON.
    body = load_fixture("req_7_log.json")[0]
    boiler = FakeBoiler(body)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        result = await client.async_get_log_entry(3)
    assert result == body
    assert boiler.queries == [
        {"object_no": 100, "object_request": 7, "boiler_no": 0, "object_index": 3}
    ]


@pytest.mark.parametrize("bad_index", [0, 251, 255, -1])
async def test_log_entry_bad_index(socket_enabled, bad_index):
    """Index 255 would clear the boiler's log; it must never reach the wire."""
    boiler = FakeBoiler(load_fixture("req_7_log.json"))
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(ValueError):
            await client.async_get_log_entry(bad_index)
    assert boiler.queries == []


async def test_error_log_requires_valid_index(socket_enabled):
    boiler = FakeBoiler(load_fixture("req_7_log.json"))
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(ValueError):
            await client.async_request(Request.ERROR_LOG)
        with pytest.raises(ValueError):
            await client.async_request(Request.ERROR_LOG, object_index=255)
    assert boiler.queries == []


@pytest.mark.parametrize(
    "extra",
    [
        {"object_no": 7},
        {"object_request": 1},
        {"boiler_no": 2},
        {"foo": 1},
        {"object_index": True},
        {"object_index": "1"},
    ],
    ids=["object_no", "object_request", "boiler_no", "foo", "bool", "str"],
)
async def test_bad_extra_key(socket_enabled, extra):
    boiler = FakeBoiler(load_fixture("req_19.json"))
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(ValueError):
            await client.async_request(Request.STATUS, **extra)
    assert boiler.queries == []


async def test_plain_int_request_rejected(socket_enabled):
    boiler = FakeBoiler(load_fixture("req_19.json"))
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(ValueError):
            await client.async_request(30)
    assert boiler.queries == []


@pytest.mark.parametrize("bad_load_no", [0, 6])
async def test_bad_load_number(socket_enabled, bad_load_no):
    boiler = FakeBoiler(load_fixture("req_16.json"))
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(ValueError):
            await client.async_get_load_settings(bad_load_no)
        with pytest.raises(ValueError):
            await client.async_get_load_status(bad_load_no)
    assert boiler.queries == []


async def test_http_500_is_response_error(socket_enabled):
    boiler = FakeBoiler(raw_body="<html>error</html>", status=500)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError, match="19"):
            await client.async_get_status()


async def test_fail_code_reply_is_response_error(socket_enabled):
    boiler = FakeBoiler({"object_no": 201, "fail_code": 1, "operation": 7, "object_index": -1})
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError):
            await client.async_get_status()


async def test_dump_mismatch_is_response_error(socket_enabled):
    boiler = FakeBoiler({"dump": 99, "object_no": 19})
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError):
            await client.async_get_status()


async def test_unparsable_body_is_response_error(socket_enabled):
    boiler = FakeBoiler(raw_body="not json")
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError):
            await client.async_get_status()


async def test_non_dict_body_is_response_error(socket_enabled):
    boiler = FakeBoiler(raw_body="[1, 2]")
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError):
            await client.async_get_status()


async def test_timeout_is_connection_error(socket_enabled):
    boiler = FakeBoiler(load_fixture("req_19.json"), sleep_s=1.0)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session, timeout=0.2)
        with pytest.raises(IBCBoilerConnectionError):
            await client.async_get_status()


async def test_connection_refused_is_connection_error(socket_enabled):
    server = TestServer(web.Application(), host="127.0.0.1")
    async with server:
        port = server.port
    async with aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{port}", session)
        with pytest.raises(IBCBoilerConnectionError):
            await client.async_get_status()


async def test_requests_are_serialized(socket_enabled):
    """At most one request may be in flight; five gathered calls stay serial."""
    fixture = load_fixture("req_19.json")
    in_flight = 0
    peak = 0

    async def handle(request: web.Request) -> web.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return web.Response(text="\n\n" + json.dumps(fixture), content_type="text/html")

    server = TestServer(make_app(handle), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        results = await asyncio.gather(*(client.async_get_status() for _ in range(5)))
    assert all(result == fixture for result in results)
    assert peak == 1


async def test_host_normalization(socket_enabled):
    """Scheme prefixes and trailing slashes are stripped from the host."""
    async with aiohttp.ClientSession() as session:
        assert IBCBoilerClient("http://1.2.3.4/", session).host == "1.2.3.4"
        assert IBCBoilerClient("https://1.2.3.4", session).host == "1.2.3.4"
        assert IBCBoilerClient("1.2.3.4///", session).host == "1.2.3.4"


async def test_undecodable_body_is_response_error(socket_enabled):
    """Bytes that are not valid text become a response error, not a crash."""

    async def handle(request: web.Request) -> web.Response:
        return web.Response(body=b"\n\xff\xfe\xfa{", content_type="text/html")

    server = TestServer(make_app(handle), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError):
            await client.async_get_status()


@pytest.mark.parametrize("status", [404, 503])
async def test_non_200_with_valid_json_is_response_error(socket_enabled, status):
    """A non-200 reply is refused even if its body parses."""
    boiler = FakeBoiler(load_fixture("req_19.json"), status=status)
    server = TestServer(make_app(boiler), host="127.0.0.1")
    async with server, aiohttp.ClientSession() as session:
        client = IBCBoilerClient(f"127.0.0.1:{server.port}", session)
        with pytest.raises(IBCBoilerResponseError, match=str(status)):
            await client.async_get_status()
