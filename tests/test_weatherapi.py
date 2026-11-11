"""Contrat hors réseau sur fixture synthétique documentée."""

import json
from pathlib import Path

import httpx
import pytest

from wsb.providers import Location, PayloadError, adapter_for
from wsb.registry import load_registry

BODY = Path("tests/fixtures/weatherapi/forecast.json").read_bytes()


def test_contract() -> None:
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.weatherapi.com"
        assert request.url.path == "/v1/forecast.json"
        assert request.url.params["key"] == "fixture-only-key"
        assert request.url.params["aqi"] == "no"
        assert request.url.params["alerts"] == "no"
        assert request.url.params["days"] == "3"
        assert request.url.params["q"] == "45.5,-73.6"
        return httpx.Response(200, content=BODY)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        source = load_registry().source("weatherapi/forecast")
        adapter = adapter_for(source, client, env={"WEATHERAPI_KEY": "fixture-only-key"})
        raw = adapter.fetch(Location(id="montreal", lat=45.5, lon=-73.6))[0]
        assert httpx.URL(raw.url).params["key"] == "***"
        assert raw.body == BODY
        assert "fixture-only-key" not in raw.url

        def fail_network(request: httpx.Request) -> httpx.Response:
            raise AssertionError("accès réseau interdit lors du parse")

        with httpx.Client(transport=httpx.MockTransport(fail_network)) as offline_client:
            points = adapter_for(source, offline_client).parse(raw)
        assert len(calls) == 1
        assert len(points) == 72 * 8
        assert all(p.issued_at is None for p in points)
        rain = next(p for p in points if p.variable == "precipitation_1h")
        assert rain.value == 0.7
        assert rain.unite_source == "mm"
        assert rain.valid_time.timestamp() == 1793836800


@pytest.mark.parametrize("value", [None, True, "2", float("nan"), float("inf")])
def test_invalid_value(value: object) -> None:
    data = json.loads(BODY)
    data["forecast"]["forecastday"][0]["hour"][0]["temp_c"] = value
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=json.dumps(data).encode())
        )
    ) as client:
        adapter = adapter_for(
            load_registry().source("weatherapi/forecast"),
            client,
            env={"WEATHERAPI_KEY": "fixture-only-key"},
        )
        raw = adapter.fetch(Location(id="montreal", lat=45.5, lon=-73.6))[0]
        with pytest.raises(PayloadError):
            adapter.parse(raw)


def test_http_error_archived_and_refused() -> None:
    body = b'{"error":{"code":1002,"message":"API key is invalid."}}'
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(401, content=body))
    ) as client:
        adapter = adapter_for(
            load_registry().source("weatherapi/forecast"),
            client,
            env={"WEATHERAPI_KEY": "fixture-only-key"},
        )
        raw = adapter.fetch(Location(id="montreal", lat=45.5, lon=-73.6))[0]
        assert (raw.http_status, raw.body) == (401, body)
        with pytest.raises(PayloadError, match="HTTP 401"):
            adapter.parse(raw)


@pytest.mark.parametrize(
    "mutation",
    [
        "short",
        "long",
        "days",
        "forecast",
        "field",
        "duplicate",
        "gap",
        "reverse",
        "epoch_bool",
        "epoch_string",
        "epoch_null",
        "epoch_negative",
        "epoch_unaligned",
    ],
)
def test_malformed_payload(mutation: str) -> None:
    data = json.loads(BODY)
    days = data["forecast"]["forecastday"]
    hours = days[0]["hour"]
    if mutation == "short":
        hours.pop()
    elif mutation == "long":
        hours.append(hours[-1].copy())
    elif mutation == "days":
        days.pop()
    elif mutation == "forecast":
        del data["forecast"]
    elif mutation == "field":
        del hours[0]["precip_mm"]
    elif mutation == "duplicate":
        hours[1]["time_epoch"] = hours[0]["time_epoch"]
    elif mutation == "gap":
        hours[1]["time_epoch"] += 3600
    elif mutation == "reverse":
        hours[0], hours[1] = hours[1], hours[0]
    else:
        replacements = {
            "epoch_bool": True,
            "epoch_string": "1793836800",
            "epoch_null": None,
            "epoch_negative": -3600,
            "epoch_unaligned": 1793836801,
        }
        hours[0]["time_epoch"] = replacements[mutation]
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=json.dumps(data).encode())
        )
    ) as client:
        adapter = adapter_for(
            load_registry().source("weatherapi/forecast"),
            client,
            env={"WEATHERAPI_KEY": "fixture-only-key"},
        )
        raw = adapter.fetch(Location(id="montreal", lat=45.5, lon=-73.6))[0]
        with pytest.raises(PayloadError):
            adapter.parse(raw)
