"""Contrat HTTP et archive PWS, entièrement hors réseau."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy import Connection, select
from typer.testing import CliRunner

from wsb.archive import archiver_wu_pws, lire_blob
from wsb.cli import app
from wsb.providers.base import FetchError, SecretError
from wsb.schema import raw_payloads
from wsb.station.wu_pws import (
    collecter,
    configuration,
    jour_history,
    jours_rattrapage,
    recevoir,
)

CLE = "cle-factice-wu-150"
MAINTENANT = datetime(2026, 11, 2, 5, tzinfo=UTC)
CORPS = (Path(__file__).parent / "fixtures/wu_pws/all_1day.json").read_bytes()


class _Moteur:
    """Moteur réduit à une connexion de test : tout reste dans sa transaction annulée."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    @contextmanager
    def connect(self) -> Iterator[Connection]:
        yield self.conn

    begin = connect


@pytest.mark.db
def test_rattrapage_204_clot_le_jour_5xx_le_redemande(conn: Connection, tmp_path: Path) -> None:
    code = "sta-test-wu-pws-150"
    base = "https://api.weather.com/v2/pws/"

    def archiver(statut: int, recu: datetime, chemin: str, jour: str | None = None) -> None:
        url = f"{base}{chemin}?stationId=ISOREL43" + (f"&date={jour}" if jour else "")
        conn.execute(
            raw_payloads.insert().values(
                sha256=f"{len(url) + statut:064x}",
                body_sha256="b" * 64,
                hash_version=1,
                source=f"wu-pws/{code}",
                fetched_at=recu,
                url=url + "&apiKey=***",
                http_status=statut,
                body_bytes=0,
                blob_path=f"wu-pws/{code}/{statut}-{jour}.json.gz",
            )
        )

    archiver(200, datetime(2026, 10, 30, 16, tzinfo=UTC), "observations/all/1day")
    archiver(204, datetime(2026, 10, 31, 6, tzinfo=UTC), "history/all", "20261030")
    archiver(500, datetime(2026, 10, 31, 6, tzinfo=UTC), "history/all", "20261031")
    requetes: list[str] = []

    def repondre(request: httpx.Request) -> httpx.Response:
        requetes.append(request.url.params.get("date", "courant"))
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(repondre)) as client:
        collecter(
            _Moteur(conn),  # type: ignore[arg-type]
            client,
            code,
            env={"WU_API_KEY": CLE, "WU_STATION_ID": "ISOREL43"},
            now=lambda: MAINTENANT,
            racine=tmp_path,
        )
    # 30 oct. clos par le 204 ; 31 oct. (500) et 1er nov. (jamais demandé) redemandés.
    assert requetes == ["20261031", "20261101", "courant"]


def test_reponse_et_url(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="httpx")

    def repondre(request: httpx.Request) -> httpx.Response:
        assert request.url.params["apiKey"] == CLE
        assert request.url.params["numericPrecision"] == "decimal"
        assert request.url.params["units"] == "e"
        assert request.url.path == "/v2/pws/observations/all/1day"
        logging.getLogger("httpx").warning("HTTP Request: %s", request.url)
        return httpx.Response(200, content=CORPS)

    with httpx.Client(transport=httpx.MockTransport(repondre)) as client:
        e = recevoir(client, "ISOREL43", CLE, "sta-01", now=lambda: MAINTENANT)
    assert e.url == (
        "https://api.weather.com/v2/pws/observations/all/1day?stationId=ISOREL43"
        "&format=json&units=e&numericPrecision=decimal&apiKey=***"
    )
    assert e.location is None
    assert e.source == "wu-pws/sta-01"
    assert e.fetched_at == MAINTENANT
    assert e.body == CORPS
    assert CLE not in repr(e)
    assert CLE not in caplog.text


@pytest.mark.parametrize("statut,corps", [(401, b'{"error":"unauthorized"}'), (204, b"")])
def test_statuts_et_dedoublonnage(statut: int, corps: bytes) -> None:
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(statut, content=corps))
    ) as c:
        a = recevoir(c, "ISOREL43", CLE, "sta-01", jour=date(2026, 11, 1))
        b = recevoir(c, "ISOREL43", CLE, "sta-01", jour=date(2026, 11, 1))
    assert a.body == corps
    assert a.http_status == statut
    assert a.sha256 == b.sha256
    assert "history/all?" in a.url
    assert "&date=20261101&apiKey=***" in a.url


@pytest.mark.parametrize("env", [{}, {"WU_API_KEY": ""}, {"WU_API_KEY": CLE}])
def test_env_absente(env: dict[str, str]) -> None:
    with pytest.raises(SecretError, match="manquante ou vide"):
        configuration(env)


def test_cli_env_absente(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WU_API_KEY", raising=False)
    resultat = CliRunner().invoke(app, ["station-wu"])
    assert resultat.exit_code == 1
    assert "WU_API_KEY" in resultat.output


def test_erreur_reseau_sans_secret() -> None:
    def echec(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(str(request.url), request=request)

    with (
        httpx.Client(transport=httpx.MockTransport(echec)) as client,
        pytest.raises(FetchError) as erreur,
    ):
        recevoir(client, "ISOREL43", CLE, "sta-01")
    assert CLE not in str(erreur.value)
    assert erreur.value.__suppress_context__


def test_rattrapage_bornes_et_dst() -> None:
    tz = "America/Toronto"
    assert jours_rattrapage(None, set(), MAINTENANT, tz) == []
    # Retour à l'heure standard le 1 novembre : dates calendaires, pas blocs de 24 h.
    assert jours_rattrapage(datetime(2026, 11, 1, 3, tzinfo=UTC), set(), MAINTENANT, tz) == [
        date(2026, 10, 31),
        date(2026, 11, 1),
    ]
    assert jours_rattrapage(MAINTENANT, set(), MAINTENANT, tz) == []
    jours = jours_rattrapage(datetime(2026, 1, 1, tzinfo=UTC), set(), MAINTENANT, tz)
    assert len(jours) == 7
    assert jours[0] == date(2026, 10, 26)
    assert jours[-1] == date(2026, 11, 1)


def test_rattrapage_jour_en_echec_redemande() -> None:
    # 31 octobre clos par history/all ; 1 novembre en échec (aucune réponse 200) : redemandé,
    # même si all/1day du jour courant a réussi entre-temps.
    premier = datetime(2026, 10, 30, 16, tzinfo=UTC)
    completes = {date(2026, 10, 30), date(2026, 10, 31)}
    assert jours_rattrapage(premier, completes, MAINTENANT, "America/Toronto") == [
        date(2026, 11, 1)
    ]


def test_jour_history_depuis_l_url_archivee() -> None:
    base = "https://api.weather.com/v2/pws/"
    url = f"{base}history/all?stationId=X&format=json&date=20261101&apiKey=***"
    assert jour_history(url) == date(2026, 11, 1)
    assert jour_history(f"{base}observations/all/1day?stationId=X&apiKey=***") is None


def test_refus_fuite_avant_ecriture(tmp_path: Path) -> None:
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=CORPS))
    ) as c:
        e = recevoir(c, "ISOREL43", CLE, "sta-01")
    for corps in [CLE.encode(), CLE.upper().encode(), CLE.replace("-", "%2d").encode()]:
        with pytest.raises(SecretError):
            archiver_wu_pws(None, replace(e, body=corps), secret=CLE, racine=tmp_path)  # type: ignore[arg-type]
    with pytest.raises(SecretError):
        archiver_wu_pws(None, replace(e, url=e.url + CLE), secret=CLE, racine=tmp_path)  # type: ignore[arg-type]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.db
@pytest.mark.parametrize("statut,corps", [(200, CORPS), (401, b"unauthorized"), (204, b"")])
def test_archive_db(conn: Connection, tmp_path: Path, statut: int, corps: bytes) -> None:
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(statut, content=corps))
    ) as c:
        e = recevoir(c, "ISOREL43", CLE, "sta-test-wu-pws-150")
    assert archiver_wu_pws(conn, e, secret=CLE, racine=tmp_path)
    assert not archiver_wu_pws(conn, e, secret=CLE, racine=tmp_path)
    ligne = conn.execute(select(raw_payloads).where(raw_payloads.c.sha256 == e.sha256)).one()
    assert ligne.location is None
    assert ligne.http_status == statut
    assert ligne.url == e.url
    assert lire_blob(ligne.blob_path, tmp_path) == corps
    assert CLE not in str(ligne)


@pytest.mark.parametrize("rattrapage", [True, False])
def test_collecte_rattrapage_et_transactions(tmp_path: Path, rattrapage: bool) -> None:
    engine = MagicMock()
    lecture = MagicMock()
    lecture.execute.return_value.scalar_one_or_none.side_effect = [
        "America/Toronto",
        datetime(2026, 10, 31, 16, tzinfo=UTC),
    ]
    lecture.execute.return_value.scalars.return_value = []
    engine.connect.return_value.__enter__.return_value = lecture
    requetes: list[str] = []
    transaction = False

    @contextmanager
    def commencer() -> Iterator[MagicMock]:
        nonlocal transaction
        transaction = True
        try:
            yield MagicMock()
        finally:
            transaction = False

    engine.begin.side_effect = commencer

    def repondre(request: httpx.Request) -> httpx.Response:
        assert not transaction
        if not rattrapage:
            assert request.url.path == "/v2/pws/observations/all/1day"
        requetes.append(request.url.params.get("date", "courant"))
        return httpx.Response(200, content=CORPS)

    with (
        httpx.Client(transport=httpx.MockTransport(repondre)) as client,
        patch("wsb.station.wu_pws.archiver_wu_pws", return_value=True) as archiver,
    ):
        bilan = collecter(
            engine,
            client,
            env={"WU_API_KEY": CLE, "WU_STATION_ID": "ISOREL43"},
            now=lambda: MAINTENANT,
            racine=tmp_path,
            rattrapage=rattrapage,
        )
    attendues = ["20261031", "20261101", "courant"] if rattrapage else ["courant"]
    assert requetes == attendues
    assert engine.begin.call_count == len(attendues)
    assert archiver.call_count == len(attendues)
    assert bilan.appels == bilan.nouveaux == len(attendues)
    assert bilan.statuts == {200: len(attendues)}
