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
        assert request.url.params["days"] == "3"
        assert request.url.params["q"] == "45.5,-73.6"
        return httpx.Response(200, content=BODY)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        source = load_registry().source("weatherapi/forecast")
        adapter = adapter_for(source, client, env={"WEATHERAPI_KEY": "fixture-only-key"})
        raw = adapter.fetch(Location(id="montreal", lat=45.5, lon=-73.6))[0]
        assert raw.body == BODY
        assert "fixture-only-key" not in raw.url
        points = adapter_for(source, client).parse(raw)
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
