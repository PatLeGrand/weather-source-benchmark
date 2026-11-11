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
        assert points[0].value == pytest.approx(5.8925109)
        for value in (None, True, "5", float("nan"), float("inf")):
            data = json.loads(raw.body)
            data["features"][0]["properties"]["value"] = value
            with pytest.raises(PayloadError):
                adapter.parse(raw.model_copy(update={"body": json.dumps(data).encode()}))
