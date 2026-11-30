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


@pytest.mark.parametrize(("model", "count"), [("gdps", 1043), ("rdps", 679), ("hrdps", 390)])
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
        zero_layers = {
            r.url.params["LAYERS"]
            for r in requests
            if r.url.params["TIME"] == r.url.params["DIM_REFERENCE_TIME"]
        }
        if model == "hrdps":
            # 8 variables sur 49 échéances, moins les deux couches absentes à 0 h.
            assert count == 8 * 49 - 2
            assert "HRDPS.CONTINENTAL_TT" in zero_layers
            assert "HRDPS-WEonG_2.5km_WindGust" not in zero_layers
            assert "HRDPS.CONTINENTAL_PR" not in zero_layers
        elif model == "rdps":
            assert "RDPS_10km_WindGust_10m" in zero_layers
        with pytest.raises(PayloadError):
            adapter.parse(payloads[0])
        if model == "gdps":
            hours = adapter._hours()
            assert len(hours) == 137
            assert hours[83:88] == [83, 84, 87, 90, 93]
            assert hours[-1] == 240


@pytest.mark.parametrize(
    ("filename", "message"),
    [
        ("hrdps_vide.json", "aucune valeur au point"),
        ("hrdps_exception_wms.xml", r"exception WMS NoMatch \(time\)"),
    ],
)
def test_hrdps_nonconforming_archive(filename: str, message: str) -> None:
    folder = Path("tests/fixtures/geomet")
    meta = json.loads((folder / "provenance_hrdps.json").read_text())[filename]
    raw = RawPayload(
        source_id="environnement-canada/hrdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat(meta["fetched_at"]),
        url=meta["url"],
        http_status=200,
        body=(folder / filename).read_bytes(),
    )
    with (
        httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client,
        pytest.raises(PayloadError, match=message),
    ):
        GeoMetAdapter(load_registry().source(raw.source_id), client).parse(raw)


@pytest.mark.parametrize("hour", [0, 1])
def test_hrdps_minimum_hour(hour: int) -> None:
    folder = Path("tests/fixtures/geomet")
    meta = json.loads((folder / "provenance.json").read_text())
    data = json.loads((folder / "rdps.json").read_bytes())
    layer = "HRDPS-WEonG_2.5km_WindGust"
    data["layer"] = layer
    props = data["features"][0]["properties"]
    props["time"] = f"2026-11-11T0{6 + hour}:00:00Z"
    props["title_en"] = "Wind gust [m/s]"
    url = httpx.URL(meta["url"]).copy_merge_params(
        {"LAYERS": layer, "QUERY_LAYERS": layer, "TIME": props["time"]}
    )
    raw = RawPayload(
        source_id="environnement-canada/hrdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat(meta["fetched_at"]),
        url=str(url),
        http_status=200,
        body=json.dumps(data).encode(),
    )
    with httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client:
        adapter = GeoMetAdapter(load_registry().source(raw.source_id), client)
        if hour == 0:
            with pytest.raises(PayloadError, match="échéance GEM invalide"):
                adapter._parse(raw)
        else:
            assert adapter._parse(raw)[0].variable == "wind_gusts_10m"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b" \n<unexpected/>", "réponse XML inattendue"),
        (
            b" <ServiceException locator='time' code='NoMatch'>"
            + b"x" * 250
            + b"</ServiceException>",
            "exception WMS NoMatch (time) : " + "x" * 200,
        ),
    ],
)
def test_xml_response(body: bytes, message: str) -> None:
    raw = RawPayload(
        source_id="environnement-canada/hrdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat("2026-11-18T14:00:00+00:00"),
        url="https://geo.weather.gc.ca/geomet",
        http_status=200,
        body=body,
    )
    with httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client:
        with pytest.raises(PayloadError) as exc:
            GeoMetAdapter(load_registry().source(raw.source_id), client).parse(raw)
        assert str(exc.value) == f"{raw.source_id} : {message}"


def test_xml_response_bounded_and_status_first() -> None:
    raw = RawPayload(
        source_id="environnement-canada/hrdps",
        location_id="montreal",
        fetched_at=datetime.fromisoformat("2026-11-18T14:00:00+00:00"),
        url="https://geo.weather.gc.ca/geomet",
        http_status=200,
        body=b"<x>" + b"<ServiceException a='b'>" * 100_000,
    )
    with httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client:
        adapter = GeoMetAdapter(load_registry().source(raw.source_id), client)
        with pytest.raises(PayloadError, match="réponse XML inattendue"):
            adapter.parse(raw)
        with pytest.raises(PayloadError, match="réponse HTTP 503"):
            adapter.parse(raw.model_copy(update={"http_status": 503}))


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
