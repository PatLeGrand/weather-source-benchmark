"""Contrats Open-Meteo hors réseau : schéma strict et run épinglé."""

import copy
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from wsb.providers import Location, OpenMeteoAdapter, PayloadError, adapter_for
from wsb.registry import load_registry

NOW = datetime(2026, 11, 4, 17, tzinfo=UTC)
RUN = datetime(2026, 11, 4, 6, tzinfo=UTC)
LOCATION = Location(id="montreal", lat=45.5, lon=-73.6)
MODELS = list(load_registry().fournisseurs["open-meteo"].modeles)


def response(model: str) -> dict[str, Any]:
    source = load_registry().source(f"open-meteo/{model}")
    run = RUN if model != "gem_global" else RUN.replace(hour=0)
    horizon = source.modele.echeances_par_cycle_h.get(run.hour, source.modele.echeance_max_h) + 1
    times = [int((run + timedelta(hours=h)).timestamp()) for h in range(horizon)]
    units = {"degC": "°C", "percent": "%", "hPa": "hPa", "m/s": "m/s", "deg": "°", "mm": "mm"}
    return {
        "utc_offset_seconds": 0,
        "hourly": {
            "time": times,
            **{str(v.champ).split(".")[1]: [1.5] * len(times) for v in source.variables.values()},
        },
        "hourly_units": {
            "time": "unixtime",
            **{
                str(v.champ).split(".")[1]: units[v.unite_source] for v in source.variables.values()
            },
        },
    }


def adapter(
    model: str, body: bytes, status: int = 200
) -> tuple[OpenMeteoAdapter, list[httpx.Request]]:
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, content=body)

    source = load_registry().source(f"open-meteo/{model}")
    client = httpx.Client(transport=httpx.MockTransport(handle))
    result = adapter_for(source, client, now=lambda: NOW)
    assert isinstance(result, OpenMeteoAdapter)
    return result, requests


@pytest.mark.parametrize("model", MODELS)
def test_all_sources_one_request_and_replay(model: str) -> None:
    body = json.dumps(response(model)).encode()
    instance, requests = adapter(model, body)
    [raw] = instance.fetch(LOCATION)
    assert raw.body == body
    assert len(requests) == 1
    query = requests[0].url.params
    assert query["models"] == model
    assert query["wind_speed_unit"] == "ms"
    assert query["timezone"] == "GMT"
    assert query["timeformat"] == "unixtime"
    assert query["run"] == ("2026-11-04T00:00" if model == "gem_global" else "2026-11-04T06:00")
    fresh, _ = adapter(model, b"unused")
    points = fresh.parse(raw)
    assert len(points) == -2 + sum(
        min(variable.echeance_max_h + 1, instance._horizon(RUN) + 1)
        if variable.echeance_max_h is not None
        else instance._horizon(RUN) + 1
        for variable in instance.source.variables.values()
    )
    assert all(point.issued_at != raw.fetched_at for point in points)
    rain = next(point for point in points if point.variable == "precipitation_1h")
    assert rain.value == 1.5
    assert rain.issued_at is not None
    assert rain.valid_time == rain.issued_at + timedelta(hours=1)
    assert rain.unite_source == "mm"
    assert len(requests) == 1


@pytest.mark.parametrize("bad", [None, True, "1.5", float("nan"), float("inf")])
def test_invalid_values_fail_entire_payload(bad: Any) -> None:
    data = response("gfs_global")
    data["hourly"]["precipitation"][2] = bad
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


@pytest.mark.parametrize(
    "mutation", ["unit", "offset", "length", "duplicate", "missing", "extra", "time_type", "gap"]
)
def test_schema_failures(mutation: str) -> None:
    data = copy.deepcopy(response("gfs_global"))
    if mutation == "unit":
        data["hourly_units"]["wind_speed_10m"] = "km/h"
    elif mutation == "offset":
        data["utc_offset_seconds"] = False
    elif mutation == "length":
        data["hourly"]["temperature_2m"].pop()
    elif mutation == "duplicate":
        data["hourly"]["time"][1] = data["hourly"]["time"][0]
    elif mutation == "missing":
        del data["hourly"]["precipitation"]
    elif mutation == "extra":
        data["hourly"]["surprise"] = []
    elif mutation == "time_type":
        data["hourly"]["time"][0] = str(data["hourly"]["time"][0])
    else:
        for values in data["hourly"].values():
            values.pop(2)
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


@pytest.mark.parametrize("suffix", ["&run=2026-11-04T00:00", "&models=gfs_global"])
def test_ambiguous_url_refused(suffix: str) -> None:
    instance, _ = adapter("gfs_global", json.dumps(response("gfs_global")).encode())
    raw = instance.fetch(LOCATION)[0]
    with pytest.raises(PayloadError):
        instance.parse(raw.model_copy(update={"url": raw.url + suffix}))


def test_error_response_is_archived() -> None:
    instance, _ = adapter("gfs_global", b'{"error":true}', 400)
    [raw] = instance.fetch(LOCATION)
    assert raw.body == b'{"error":true}'
    assert raw.http_status == 400
    with pytest.raises(PayloadError, match="HTTP 400"):
        instance.parse(raw)


@pytest.mark.parametrize("model", MODELS)
def test_real_contract_fixture(model: str) -> None:
    from pathlib import Path

    from wsb.providers import RawPayload

    directory = Path(__file__).parent / "fixtures" / "open_meteo_real"
    entry = next(
        row
        for row in json.loads((directory / "manifest.json").read_text())
        if row["model"] == model
    )
    body = (directory / f"{model}.json").read_bytes()
    issued = datetime(2026, 11, 3, tzinfo=UTC)
    source = load_registry().source(f"open-meteo/{model}")
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(entry["http_status"], content=body)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        instance = OpenMeteoAdapter(source, client, now=lambda: issued + timedelta(hours=6))
        location = Location(id="montreal", lat=45.5017, lon=-73.5673)
        raw = RawPayload(
            source_id=source.id,
            location_id=location.id,
            fetched_at=datetime.fromisoformat(entry["fetched_at"]),
            url=entry["url"],
            http_status=entry["http_status"],
            body=body,
        )
        points = instance.parse(raw)
        data = json.loads(body)
        assert all(point.issued_at == issued for point in points)
        assert max(point.valid_time for point in points) == issued + timedelta(
            hours=source.modele.echeance_max_h - 1
        )
        assert len(calls) == 0
        rain = [point for point in points if point.variable == "precipitation_1h"]
        assert rain
        for point in rain:
            index = int((point.valid_time - issued).total_seconds() // 3600)
            assert point.value == data["hourly"]["precipitation"][index]
            assert point.unite_source == "mm"
        expected_count = sum(
            value is not None
            for variable in source.variables.values()
            for index, value in enumerate(data["hourly"][str(variable.champ).split(".")[1]])
            if (variable.echeance_max_h is None or index <= variable.echeance_max_h)
            and not (index == 0 and variable.semantique != "instant")
        )
        assert len(points) == expected_count


@pytest.mark.parametrize("field", ["precipitation", "wind_gusts_10m"])
def test_only_structural_initial_null_allowed(field: str) -> None:
    data = response("ecmwf_ifs025")
    data["hourly"][field][:3] = [None] * 3
    instance, _ = adapter("ecmwf_ifs025", json.dumps(data).encode())
    assert len(instance.parse(instance.fetch(LOCATION)[0])) == 7 * 145 + 91 - 4
    data["hourly"][field][3] = None
    instance, _ = adapter("ecmwf_ifs025", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 11, 4, 7, 59, tzinfo=UTC), "2026-11-03T18:00"),
        (datetime(2026, 11, 4, 8, tzinfo=UTC), "2026-11-04T00:00"),
    ],
)
def test_publication_margin_and_day_rollover(now: datetime, expected: str) -> None:
    instance, requests = adapter("gfs_global", b"{}")
    instance._now = lambda: now
    instance.fetch(LOCATION)
    assert requests[0].url.params["run"] == expected


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("single-runs-api.open-meteo.com", "api.open-meteo.com"),
        ("models=gfs_global", "models=icon_global"),
        ("timezone=GMT", "timezone=Europe%2FParis"),
        ("run=2026-11-04T06%3A00", "run=2026-11-04T06%3A00Z"),
        ("forecast_hours=385", "forecast_hours=48"),
    ],
)
def test_archived_identity_and_run_must_match(old: str, new: str) -> None:
    instance, _ = adapter("gfs_global", json.dumps(response("gfs_global")).encode())
    [raw] = instance.fetch(LOCATION)
    assert old in raw.url
    with pytest.raises(PayloadError):
        instance.parse(raw.model_copy(update={"url": raw.url.replace(old, new)}))


def test_instantaneous_initial_null_is_not_structural() -> None:
    data = response("gfs_global")
    data["hourly"]["temperature_2m"][0] = None
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


def test_ifs025_declared_limit_preserves_other_variables() -> None:
    data = response("ecmwf_ifs025")
    data["hourly"]["wind_gusts_10m"][91:] = [None] * (145 - 91)
    instance, _ = adapter("ecmwf_ifs025", json.dumps(data).encode())
    points = instance.parse(instance.fetch(LOCATION)[0])
    gusts = [point for point in points if point.variable == "wind_gusts_10m"]
    assert len(gusts) == 90
    assert max(point.valid_time for point in gusts) == RUN + timedelta(hours=90)
    assert len([point for point in points if point.variable == "temperature_2m"]) == 145
    data["hourly"]["wind_gusts_10m"][90] = None
    instance, _ = adapter("ecmwf_ifs025", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


@pytest.mark.parametrize("model", ["ecmwf_ifs", "ecmwf_ifs025", "icon_global"])
@pytest.mark.parametrize("hour", [0, 6, 12, 18])
def test_ifs_cycle_horizons(model: str, hour: int) -> None:
    instance, requests = adapter(model, b"{}")
    run = RUN.replace(hour=hour)
    instance._now = lambda: run + timedelta(hours=instance.source.modele.delai_publication_h or 0)
    instance.fetch(LOCATION)
    expected = (
        (120 if hour in {6, 18} else 180)
        if model == "icon_global"
        else (144 if hour in {6, 18} else 360)
    )
    assert requests[0].url.params["forecast_hours"] == str(expected + 1)


@pytest.mark.parametrize("model", ["ecmwf_ifs", "ecmwf_ifs025", "icon_global"])
def test_real_intermediate_ifs_run(model: str) -> None:
    from pathlib import Path

    from wsb.providers import RawPayload

    directory = Path(__file__).parent / "fixtures" / "open_meteo_real"
    manifest = "icon_run06_manifest.json" if model == "icon_global" else "run06_manifest.json"
    entry = next(
        row for row in json.loads((directory / manifest).read_text()) if row["model"] == model
    )
    body = (directory / f"{model}_run06.json").read_bytes()
    instance, _ = adapter(model, body)
    raw = RawPayload(
        source_id=f"open-meteo/{model}",
        location_id="montreal",
        fetched_at=datetime.fromisoformat(entry["fetched_at"]),
        url=entry["url"],
        http_status=entry["http_status"],
        body=body,
    )
    points = instance.parse(raw)
    run = datetime(2026, 11, 3, 6, tzinfo=UTC)
    assert all(point.issued_at == run for point in points)
    horizon = 120 if model == "icon_global" else 144
    assert max(point.valid_time for point in points) == run + timedelta(hours=horizon - 1)
    assert sum(point.variable == "temperature_2m" for point in points) == horizon


def archived_url(raw: Any, **updates: str | None) -> Any:
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    url = urlsplit(raw.url)
    query = dict(parse_qsl(url.query))
    for key, value in updates.items():
        if value is None:
            query.pop(key, None)
        else:
            query[key] = value
    return raw.model_copy(update={"url": urlunsplit(url._replace(query=urlencode(query)))})


def test_archive_replay_independent_of_current_selection_and_parameters() -> None:
    instance, _ = adapter("gfs_global", json.dumps(response("gfs_global")).encode())
    raw = instance.fetch(LOCATION)[0]
    expected = instance.parse(raw)
    # Ancienne requête permutée, paramètres facultatifs et unités par défaut.
    raw = archived_url(
        raw,
        hourly=",".join(reversed(list(instance._fields().values()))),
        temperature_unit=None,
        precipitation_unit=None,
        cell_selection="nearest",
    )
    variables = dict(reversed(list(instance.source.variables.items())))
    variables.pop("precipitation_1h")
    variables["future_temperature"] = variables["temperature_2m"].model_copy(
        update={"champ": "hourly.future_temperature"}
    )
    instance.source = instance.source.model_copy(
        update={"variables": variables, "parametres": {"future_option": "changed"}}
    )
    assert sorted(instance.parse(raw), key=lambda p: (p.valid_time, p.variable)) == sorted(
        expected, key=lambda p: (p.valid_time, p.variable)
    )


def test_legacy_cycle_count_and_removed_cycle_still_replay() -> None:
    instance, _ = adapter("ecmwf_ifs025", json.dumps(response("ecmwf_ifs025")).encode())
    raw = instance.fetch(LOCATION)[0]
    data = json.loads(raw.body)
    for values in data["hourly"].values():
        values.pop()  # Archive ancienne : count=144, dernière échéance 143.
    raw = archived_url(
        raw.model_copy(update={"body": json.dumps(data).encode()}), forecast_hours="144"
    )
    instance.source = instance.source.model_copy(
        update={
            "modele": instance.source.modele.model_copy(
                update={
                    "runs_utc": [0, 12],
                    "echeances_par_cycle_h": {6: 150},
                }
            )
        }
    )
    points = instance.parse(raw)
    assert max(p.valid_time for p in points) == RUN + timedelta(hours=143)


@pytest.mark.parametrize("count", ["0", "-1", "1.0", "True", "0385", "386"])
def test_archived_count_is_strict_and_bounded(count: str) -> None:
    instance, _ = adapter("gfs_global", json.dumps(response("gfs_global")).encode())
    with pytest.raises(PayloadError):
        instance.parse(archived_url(instance.fetch(LOCATION)[0], forecast_hours=count))


@pytest.mark.parametrize("value", [0, 2.5])
@pytest.mark.parametrize("model", ["gfs_global", "gem_global"])
def test_window_at_run_is_excluded_but_hour_one_is_preserved(model: str, value: float) -> None:
    data = response(model)
    data["hourly"]["precipitation"][0] = value
    instance, _ = adapter(model, json.dumps(data).encode())
    points = instance.parse(instance.fetch(LOCATION)[0])
    rain = [p for p in points if p.variable == "precipitation_1h"]
    assert rain[0].issued_at is not None
    assert rain[0].valid_time == rain[0].issued_at + timedelta(hours=1)
    assert rain[0].value == 1.5
    assert not any(
        p.valid_time == p.issued_at
        and p.variable
        in {
            "precipitation_1h",
            "wind_gusts_10m",
        }
        for p in points
    )


@pytest.mark.parametrize("bad", [True, "0", float("nan"), float("inf")])
def test_initial_window_invalid_type_is_not_hidden(bad: Any) -> None:
    data = response("gem_global")
    data["hourly"]["precipitation"][0] = bad
    instance, _ = adapter("gem_global", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


@pytest.mark.parametrize("model", MODELS)
def test_each_model_publication_delay_and_utc_day_rollover(model: str) -> None:
    expected_delays = {
        "gfs_global": 8,
        "icon_global": 6,
        "gem_global": 8,
        "gem_regional": 6,
        "gem_hrdps_continental": 7,
        "ecmwf_ifs025": 9,
        "ecmwf_ifs": 8,
    }
    instance, _ = adapter(model, b"{}")
    assert instance.source.modele.delai_publication_h == expected_delays[model]
    run = datetime(2026, 11, 4, tzinfo=UTC)
    boundary = run + timedelta(hours=expected_delays[model])
    instance._now = lambda: boundary
    assert instance._run() == run
    instance._now = lambda: boundary - timedelta(seconds=1)
    assert instance.source.modele.runs_utc is not None
    assert instance._run() == run - timedelta(hours=24 - instance.source.modele.runs_utc[-1])
    instance._now = lambda: boundary.replace(tzinfo=timezone(timedelta(hours=1)))
    with pytest.raises(ValueError, match="UTC"):
        instance._run()


@pytest.mark.parametrize("model", MODELS)
def test_real_inclusive_endpoint_and_current_fetch_policy(model: str) -> None:
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from wsb.providers import RawPayload

    directory = Path(__file__).parent / "fixtures" / "open_meteo_real" / "inclusive"
    entry = next(
        row
        for row in json.loads((directory / "manifest.json").read_text())
        if row["model"] == model
    )
    body = (directory / f"{model}.json").read_bytes()
    instance, requests = adapter(model, body)
    instance._now = lambda: datetime.fromisoformat(entry["fetched_at"])
    [fetched] = instance.fetch(Location(id="montreal", lat=45.5017, lon=-73.5673))
    assert parse_qs(urlsplit(fetched.url).query) == parse_qs(urlsplit(entry["url"]).query)
    raw = RawPayload(
        source_id=instance.source.id,
        location_id="montreal",
        body=body,
        url=entry["url"],
        http_status=entry["http_status"],
        fetched_at=datetime.fromisoformat(entry["fetched_at"]),
    )
    points = instance.parse(raw)
    assert len(requests) == 1
    assert len(json.loads(body)["hourly"]["time"]) == entry["max_lead_h"] + 1
    assert (
        max(
            (p.valid_time - p.issued_at).total_seconds() / 3600
            for p in points
            if p.issued_at is not None
        )
        == entry["max_lead_h"]
    )


def test_publication_metadata_supports_conservative_model_delays() -> None:
    from pathlib import Path

    directory = Path(__file__).parent / "fixtures" / "open_meteo_real" / "publication"
    entries = json.loads((directory / "manifest.json").read_text())
    assert {entry["model"] for entry in entries} == set(MODELS)
    for entry in entries:
        metadata = json.loads((directory / f"{entry['model']}.json").read_text())
        lag = metadata["last_run_availability_time"] - metadata["last_run_initialisation_time"]
        source = load_registry().source(f"open-meteo/{entry['model']}")
        assert source.modele.delai_publication_h is not None
        assert source.modele.delai_publication_h * 3600 >= lag + 600


def test_real_gfs_run_with_unpublished_variables(caplog: pytest.LogCaptureFixture) -> None:
    """#136 : GFS 2026-11-18 06Z servi sans pression ni rafales ; le reste est conservé."""
    from pathlib import Path

    from wsb.providers import RawPayload

    directory = Path(__file__).parent / "fixtures" / "open_meteo_real"
    entry = json.loads((directory / "gfs_partiel_manifest.json").read_text())
    body = (directory / "gfs_global_run06_partiel.json").read_bytes()
    source = load_registry().source("open-meteo/gfs_global")
    issued = datetime(2026, 11, 18, 6, tzinfo=UTC)
    with httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("réseau"))) as client:
        instance = OpenMeteoAdapter(source, client, now=lambda: issued + timedelta(hours=8))
        raw = RawPayload(
            source_id=source.id,
            location_id="montreal",
            fetched_at=datetime.fromisoformat(entry["fetched_at"]),
            url=entry["url"],
            http_status=entry["http_status"],
            body=body,
        )
        with caplog.at_level("WARNING", logger="wsb.providers.open_meteo"):
            points = instance.parse(raw)
    variables = {point.variable for point in points}
    assert variables == set(source.variables) - {"pressure_msl", "wind_gusts_10m"}
    assert "pressure_msl, wind_gusts_10m" in caplog.text
    assert all(point.issued_at == issued for point in points)
    # 5 instantanées sur 385 heures + cumul horaire sans l'échéance 0.
    assert len(points) == 5 * 385 + 384


def test_wholly_null_variable_is_dropped_but_partial_null_still_fails() -> None:
    data = response("gfs_global")
    data["hourly"]["pressure_msl"] = [None] * len(data["hourly"]["time"])
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    points = instance.parse(instance.fetch(LOCATION)[0])
    assert "pressure_msl" not in {point.variable for point in points}
    assert len(points) == 5 * 385 + 2 * 384
    data["hourly"]["pressure_msl"][5] = 1013.0
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])


def test_run_without_any_value_is_not_published() -> None:
    data = response("gfs_global")
    for field in data["hourly"]:
        if field != "time":
            data["hourly"][field] = [None] * len(data["hourly"]["time"])
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    with pytest.raises(PayloadError, match="run non publié"):
        instance.parse(instance.fetch(LOCATION)[0])


def test_cumulative_with_only_initial_value_is_not_unpublished() -> None:
    data = response("gfs_global")
    data["hourly"]["precipitation"] = [0.0] + [None] * (len(data["hourly"]["time"]) - 1)
    instance, _ = adapter("gfs_global", json.dumps(data).encode())
    with pytest.raises(PayloadError):
        instance.parse(instance.fetch(LOCATION)[0])
