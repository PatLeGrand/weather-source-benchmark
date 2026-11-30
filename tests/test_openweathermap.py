"""Contrats OpenWeatherMap 5 day / 3 hour hors réseau."""

import copy
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from wsb.providers import Location, OpenWeatherMapAdapter, PayloadError, RawPayload, adapter_for
from wsb.registry import load_registry

CLE = "owm-test-key-0123456789"
START = datetime(2026, 11, 4, 12, tzinfo=UTC)
LOCATION = Location(id="montreal", lat=45.5, lon=-73.6)
SOURCE = load_registry().source("openweathermap/forecast5")
STEPS = 40


def payload() -> dict[str, Any]:
    """Synthétique, construite d'après https://openweathermap.org/forecast5 (non enregistrée)."""
    items = []
    for i in range(STEPS):
        date = START + timedelta(hours=3 * i)
        item: dict[str, Any] = {
            "dt": int(date.timestamp()),
            "main": {"temp": 5.0 + i, "humidity": 80, "sea_level": 1012},
            "wind": {"speed": 3.5, "deg": 200, "gust": 6.1},
            "dt_txt": date.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if i % 4 == 1:
            item["rain"] = {"3h": 0.5}
        if i == 5:
            item["snow"] = {"3h": 0.25}
        items.append(item)
    return {"cod": "200", "message": 0, "cnt": STEPS, "list": items, "city": {"name": "Montréal"}}


def adapter(
    body: bytes, status: int = 200, client_error: bool = False
) -> tuple[OpenWeatherMapAdapter, list[httpx.Request]]:
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if client_error:
            raise AssertionError("réseau interdit")
        return httpx.Response(status, content=body)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    result = adapter_for(SOURCE, client, env={"OWM_API_KEY": CLE})
    assert isinstance(result, OpenWeatherMapAdapter)
    return result, requests


def fetch(data: dict[str, Any]) -> RawPayload:
    return adapter(json.dumps(data).encode())[0].fetch(LOCATION)[0]


def parse(raw: RawPayload) -> Any:
    return adapter(b"", client_error=True)[0].parse(raw)


def test_adapter_for_with_package_import_only() -> None:
    assert isinstance(adapter(b"")[0], OpenWeatherMapAdapter)


def test_one_request_masked_key_and_offline_replay() -> None:
    body = json.dumps(payload()).encode()
    instance, requests = adapter(body)
    [raw] = instance.fetch(LOCATION)
    assert len(requests) == 1
    url = requests[0].url
    assert (url.host, url.path) == ("api.openweathermap.org", "/data/2.5/forecast")
    assert dict(url.params) == {"units": "metric", "lat": "45.5", "lon": "-73.6", "appid": CLE}
    assert raw.body == body
    assert "appid=%2A%2A%2A" in raw.url
    assert CLE not in raw.url
    points = parse(raw)
    assert len(points) == STEPS * len(SOURCE.variables) == 280


def test_values_issued_at_and_precipitation_sum() -> None:
    points = parse(fetch(payload()))
    assert all(p.issued_at is None for p in points)
    assert all(
        p.valid_time.tzinfo is not None and p.valid_time.utcoffset() == timedelta(0) for p in points
    )
    rain = {p.valid_time: p.value for p in points if p.variable == "precipitation_1h"}
    assert rain[START] == 0.0
    assert rain[START + timedelta(hours=3)] == 0.5
    assert rain[START + timedelta(hours=15)] == 0.75
    assert {p.unite_source for p in points if p.variable == "precipitation_1h"} == {"mm"}
    temp = next(p for p in points if p.variable == "temperature_2m")
    assert (temp.valid_time, temp.value, temp.unite_source) == (START, 5.0, "degC")


def test_http_error_archived_and_refused() -> None:
    body = b'{"cod":401,"message":"Invalid API key"}'
    instance, _ = adapter(body, 401)
    [raw] = instance.fetch(LOCATION)
    assert (raw.http_status, raw.body) == (401, body)
    with pytest.raises(PayloadError, match="HTTP 401"):
        parse(raw)


def set_(*path: str | int, value: object) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        target: Any = data
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return mutate


def drop(*path: str | int) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        target: Any = data
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return mutate


def shift(index: int, hours: int) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        for item in data["list"][index:]:
            date = datetime.fromtimestamp(item["dt"], UTC) + timedelta(hours=hours)
            item["dt"] = int(date.timestamp())
            item["dt_txt"] = date.strftime("%Y-%m-%d %H:%M:%S")

    return mutate


def truncate(data: dict[str, Any]) -> None:
    data["list"].pop()
    data["cnt"] -= 1


def extend(data: dict[str, Any]) -> None:
    data["list"].append(copy.deepcopy(data["list"][-1]))
    data["cnt"] += 1


def duplicate(data: dict[str, Any]) -> None:
    data["list"][5] = copy.deepcopy(data["list"][4])


NEGATIVES = {
    "cod_int": set_("cod", value=200),
    "cod_error": set_("cod", value="401"),
    "cnt_mismatch": set_("cnt", value=39),
    "cnt_bool": set_("cnt", value=True),
    "cnt_string": set_("cnt", value="40"),
    "list_empty": set_("list", value=[]),
    "short_horizon": truncate,
    "long_horizon": extend,
    "gap": shift(10, 3),
    "duplicate": duplicate,
    "dt_txt": set_("list", 3, "dt_txt", value="2026-11-04 12:00:00"),
    "dt_bool": set_("list", 3, "dt", value=True),
    "dt_too_large": set_("list", 0, "dt", value=10**18 - 10**18 % 10800),
    "dt_negative": set_("list", 0, "dt", value=-10800),
    "dt_unaligned": set_("list", 0, "dt", value=int(START.timestamp()) + 3600),
    "all_unaligned": shift(0, 1),
    "missing_gust": drop("list", 7, "wind", "gust"),
    "missing_main": drop("list", 7, "main"),
    "rain_list": set_("list", 1, "rain", value=[0.5]),
    "rain_null": set_("list", 1, "rain", value=None),
    "rain_without_3h": set_("list", 1, "rain", value={"1h": 0.5}),
    "rain_string": set_("list", 1, "rain", "3h", value="0.5"),
    "rain_bool": set_("list", 1, "rain", "3h", value=True),
    "snow_without_3h": set_("list", 5, "snow", value={}),
    **{
        f"{name}_{label}": set_("list", 3, "main", "temp", value=bad)
        for name, label, bad in [
            ("temp", "null", None),
            ("temp", "bool", True),
            ("temp", "string", "1.5"),
            ("temp", "nan", float("nan")),
            ("temp", "inf", float("inf")),
            ("temp", "neg_inf", float("-inf")),
        ]
    },
    "rain_nan": set_("list", 1, "rain", "3h", value=float("nan")),
}


@pytest.mark.parametrize("mutation", NEGATIVES.values(), ids=NEGATIVES.keys())
def test_invalid_payload_fails_entirely(mutation: Callable[[dict[str, Any]], None]) -> None:
    data = payload()
    mutation(data)
    with pytest.raises(PayloadError):
        parse(fetch(data))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("units=metric", "units=imperial"),
        ("units=metric&", ""),
        ("api.openweathermap.org", "example.org"),
        ("/data/2.5/forecast", "/data/2.5/weather"),
        ("lat=45.5", "lat=95"),
        ("lat=45.5", "lat=45.5&lat=46"),
        ("appid=%2A%2A%2A", "appid=%2A%2A%2A#x"),
    ],
)
def test_archived_url_refused(old: str, new: str) -> None:
    raw = fetch(payload())
    assert old in raw.url
    with pytest.raises(PayloadError):
        parse(raw.model_copy(update={"url": raw.url.replace(old, new)}))
