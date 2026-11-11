import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from wsb.providers.base import PayloadError, RawPayload
from wsb.providers.geomet import GeoMetAdapter
from wsb.registry import load_registry


def test_archive() -> None:
    folder = Path("tests/fixtures/geomet")
    meta = json.loads((folder / "provenance.json").read_text())
    raw = RawPayload(
        source_id="environnement-canada/rdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat(meta["fetched_at"]),
        url=meta["url"],
        http_status=200,
        body=(folder / "rdps.json").read_bytes(),
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: pytest.fail("réseau au parse"))
    ) as client:
        adapter = GeoMetAdapter(load_registry().source(raw.source_id), client)
        points = adapter.parse(raw)
        assert points[0].issued_at == datetime.fromisoformat("2026-11-11T06:00:00+00:00")
        assert points[0].variable == "temperature_2m"
        assert points[0].unite_source == "degC"
        assert points[0].valid_time == datetime.fromisoformat("2026-11-11T18:00:00+00:00")
        assert points[0].value == pytest.approx(5.8925109)
        for value in (None, True, "5", float("nan"), float("inf")):
            data = json.loads(raw.body)
            data["features"][0]["properties"]["value"] = value
            with pytest.raises(PayloadError):
                adapter.parse(raw.model_copy(update={"body": json.dumps(data).encode()}))


@pytest.mark.parametrize(("model", "count"), [("gdps", 1043), ("rdps", 679), ("hrdps", 392)])
def test_fetch(model: str, count: int) -> None:
    from wsb.providers import Location, adapter_for

    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        params = request.url.params
        assert params["LAYERS"] == params["QUERY_LAYERS"]
        assert params["CRS"] == "EPSG:4326"
        assert params["WIDTH"] == params["HEIGHT"] == "101"
        assert params["I"] == params["J"] == "50"
        assert params["DIM_REFERENCE_TIME"] == "2026-11-11T00:00:00Z"
        return httpx.Response(503, content=b"upstream error")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        source = load_registry().source(f"environnement-canada/{model}")
        adapter = adapter_for(
            source, client, now=lambda: datetime.fromisoformat("2026-11-11T05:00:00+00:00")
        )
        payloads = adapter.fetch(Location(id="montreal", lat=45.5, lon=-73.57))
        assert isinstance(adapter, GeoMetAdapter)
        assert len(requests) == len(payloads) == count
        assert all(p.body == b"upstream error" and p.http_status == 503 for p in payloads)
        with pytest.raises(PayloadError):
            adapter.parse(payloads[0])
        if model == "gdps":
            hours = adapter._hours()
            assert len(hours) == 137
            assert hours[83:88] == [83, 84, 87, 90, 93]
            assert hours[-1] == 240


@pytest.mark.parametrize("field", ["time", "dim_reference_time", "title_en"])
def test_invalid_metadata(field: str) -> None:
    folder = Path("tests/fixtures/geomet")
    meta = json.loads((folder / "provenance.json").read_text())
    data = json.loads((folder / "rdps.json").read_bytes())
    data["features"][0]["properties"][field] = "invalid"
    raw = RawPayload(
        source_id="environnement-canada/rdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat(meta["fetched_at"]),
        url=meta["url"],
        http_status=200,
        body=json.dumps(data).encode(),
    )
    with (
        httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client,
        pytest.raises(PayloadError),
    ):
        GeoMetAdapter(load_registry().source(raw.source_id), client).parse(raw)


@pytest.mark.parametrize("title", [None, 42, True, [], {}])
def test_title_type(title: object) -> None:
    folder = Path("tests/fixtures/geomet")
    meta = json.loads((folder / "provenance.json").read_text())
    data = json.loads((folder / "rdps.json").read_bytes())
    data["features"][0]["properties"]["title_en"] = title
    raw = RawPayload(
        source_id="environnement-canada/rdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat(meta["fetched_at"]),
        url=meta["url"],
        http_status=200,
        body=json.dumps(data).encode(),
    )
    with (
        httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client,
        pytest.raises(PayloadError),
    ):
        GeoMetAdapter(load_registry().source(raw.source_id), client).parse(raw)
