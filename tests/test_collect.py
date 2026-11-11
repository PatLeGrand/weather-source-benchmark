"""Collecte des fournisseurs (#54) : idempotence, quota, retry, incidents, hors réseau."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Connection, func, select, update
from tenacity import wait_none
from typer.testing import CliRunner

from wsb.cli import app
from wsb.collect import Bilan, collecter
from wsb.providers.base import SecretError
from wsb.referentiel import load_referentiel
from wsb.registry import Quota, Registre, load_registry
from wsb.schema import locations, provider_calls, provider_incidents, raw_payloads
from wsb.seed import seed

pytestmark = pytest.mark.db

NOW = datetime(2026, 11, 4, 17, 30, tzinfo=UTC)
MODELES = ("ecmwf_ifs025", "gfs_global")


def registre(par_jour: int | None = None) -> Registre:
    """Open-Meteo réduit à deux modèles, avec un quota journalier éventuel."""
    base = load_registry()
    f = base.fournisseurs["open-meteo"]
    quota = Quota(par_jour=par_jour)
    reduit = f.model_copy(
        update={"modeles": {m: f.modeles[m] for m in MODELES}, "quota": quota},
    )
    return base.model_copy(update={"fournisseurs": {"open-meteo": reduit}})


@pytest.fixture(autouse=True)
def racine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WSB_RAW_DIR", str(tmp_path / "raw"))


@pytest.fixture
def base(conn: Connection, config_dir: Path) -> Connection:
    seed(conn, load_referentiel(config_dir))
    conn.execute(update(locations).where(locations.c.code != "sta-test").values(active=False))
    return conn


def client(
    reponses: dict[str, list[int]] | None = None,
) -> tuple[httpx.Client, list[httpx.Request]]:
    """Statuts successifs par modèle (le dernier se répète) ; 200 par défaut."""
    vus: list[httpx.Request] = []
    restants = {m: list(s) for m, s in (reponses or {}).items()}

    def handle(request: httpx.Request) -> httpx.Response:
        vus.append(request)
        statuts = restants.get(request.url.params["models"], [200])
        statut = statuts.pop(0) if len(statuts) > 1 else statuts[0]
        return httpx.Response(statut, content=b'{"hourly": {}}', request=request)

    return httpx.Client(transport=httpx.MockTransport(handle)), vus


def appels(conn: Connection) -> int:
    return conn.execute(select(func.count()).select_from(provider_calls)).scalar_one()


def incidents(conn: Connection) -> list[tuple[str, str, int | None]]:
    rows = conn.execute(
        select(
            provider_incidents.c.kind,
            provider_incidents.c.message,
            provider_incidents.c.payload_id,
        ).order_by(provider_incidents.c.id)
    )
    return [(r.kind, r.message, r.payload_id) for r in rows]


def lancer(conn: Connection, http: httpx.Client, par_jour: int | None = None) -> Bilan:
    return collecter(conn, registre(par_jour), client=http, now=lambda: NOW, wait=wait_none())


def test_succes_archive_et_compte_les_appels(base: Connection) -> None:
    http, vus = client()
    bilan = lancer(base, http)
    assert (bilan.nouveaux, bilan.connus, bilan.sautes, bilan.incidents) == (2, 0, 0, 0)
    assert len(vus) == 2
    assert appels(base) == 2
    assert base.execute(select(func.count()).select_from(raw_payloads)).scalar_one() >= 2
    assert incidents(base) == []


def test_seulement_restreint_aux_sources_dues(base: Connection) -> None:
    http, vus = client()
    bilan = collecter(
        base,
        registre(),
        client=http,
        now=lambda: NOW,
        wait=wait_none(),
        seulement={"open-meteo/gfs_global"},
    )
    assert bilan.nouveaux == 1
    assert [r.url.params["models"] for r in vus] == ["gfs_global"]


def test_relance_dans_la_meme_heure_ne_fait_rien(base: Connection) -> None:
    lancer(base, client()[0])
    avant = appels(base)
    http, vus = client()
    bilan = lancer(base, http)
    assert vus == []
    assert appels(base) == avant
    assert (bilan.nouveaux, bilan.sautes, bilan.incidents) == (0, 2, 0)


def test_retry_puis_succes(base: Connection) -> None:
    http, vus = client({"gfs_global": [503, 200]})
    bilan = lancer(base, http)
    assert bilan.incidents == 0
    assert len(vus) == 3
    assert appels(base) == 3
    assert bilan.nouveaux == 3


def test_echec_d_une_source_n_arrete_pas_l_autre(base: Connection) -> None:
    http, vus = client({"gfs_global": [503]})
    bilan = lancer(base, http)
    assert bilan.incidents == 1
    assert bilan.nouveaux >= 2
    assert len(vus) == 4
    [(kind, message, payload_id)] = incidents(base)
    assert (kind, message) == ("http_error", "HTTP 503")
    assert payload_id is not None
    ok = base.execute(
        select(raw_payloads.c.source).where(raw_payloads.c.http_status == 200)
    ).scalars()
    assert "open-meteo/ecmwf_ifs025" in set(ok)


def test_quota_atteint_sans_appel(base: Connection) -> None:
    lancer(base, client()[0])
    http, vus = client()
    bilan = collecter(
        base,
        registre(par_jour=2),
        client=http,
        now=lambda: datetime(2026, 11, 4, 18, 30, tzinfo=UTC),
        wait=wait_none(),
    )
    assert vus == []
    assert bilan.incidents == 2
    assert {k for k, _, _ in incidents(base)} == {"quota"}


def test_panne_reseau_compte_chaque_tentative(base: Connection) -> None:
    def coupe(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("réseau coupé", request=request)

    http = httpx.Client(transport=httpx.MockTransport(coupe))
    bilan = lancer(base, http)
    assert bilan.incidents == 2
    assert appels(base) == 6
    assert {(k, m) for k, m, _ in incidents(base)} == {
        ("fetch_error", "open-meteo/ecmwf_ifs025 : ConnectError"),
        ("fetch_error", "open-meteo/gfs_global : ConnectError"),
    }


def test_secret_error_sans_retry(base: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> bool:
        raise SecretError("clé détectée")

    monkeypatch.setattr("wsb.collect.archiver_payload", refuse)
    http, vus = client()
    bilan = lancer(base, http)
    assert len(vus) == 2
    assert appels(base) == 2
    assert bilan.incidents == 2
    assert {(k, m) for k, m, _ in incidents(base)} == {("secret", "clé détectée")}


def test_erreur_inattendue_ne_garde_que_le_type(
    base: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def casse(*_: object, **__: object) -> bool:
        raise KeyError("https://x/?appid=secret")

    monkeypatch.setattr("wsb.collect.archiver_payload", casse)
    bilan = lancer(base, client()[0])
    assert appels(base) == 2
    assert bilan.incidents == 2
    assert {(k, m) for k, m, _ in incidents(base)} == {("erreur", "KeyError")}


@pytest.mark.parametrize(("incidents_", "code"), [(0, 0), (1, 1)])
def test_cli_code_de_sortie(monkeypatch: pytest.MonkeyPatch, incidents_: int, code: int) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
    monkeypatch.setattr(
        "wsb.collect.collecter", lambda *_, **__: Bilan(nouveaux=2, incidents=incidents_)
    )
    result = CliRunner().invoke(app, ["collect-providers"])
    assert result.exit_code == code
    assert f"2 archivés, 0 déjà connus, 0 sautés, {incidents_} incidents" in result.output
