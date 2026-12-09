"""Alertes de monitoring (#67) : chaque condition simulée part sur un Discord mocké."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Connection, insert, select, update

from wsb.alertes import (
    WEBHOOK_ENV,
    Envoi,
    _messages,
    _sauvegarde,
    _stations_muettes,
    controler,
    envoi_discord,
)
from wsb.referentiel import load_referentiel
from wsb.schema import alerts, job_runs, provider_calls, providers, raw_payloads, stations
from wsb.seed import seed

MAINTENANT = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
WEBHOOK = "https://discord.test/api/webhooks/1/jeton-factice"


class Discord:
    """Webhook mocké : garde le contenu de chaque message reçu."""

    def __init__(self, statut: int = 204) -> None:
        self.messages: list[str] = []
        self.statut = statut

    def __call__(self, requete: httpx.Request) -> httpx.Response:
        corps = json.loads(requete.content)
        assert str(requete.url) == WEBHOOK
        assert corps["allowed_mentions"] == {"parse": []}
        self.messages.append(corps["content"])
        return httpx.Response(self.statut)

    def lignes(self) -> list[str]:
        return [ligne for m in self.messages for ligne in m.split("\n")]


@pytest.fixture
def discord(monkeypatch: pytest.MonkeyPatch) -> Discord:
    monkeypatch.setenv(WEBHOOK_ENV, WEBHOOK)
    return Discord()


def _envoi(discord: Discord) -> Envoi:
    return envoi_discord(httpx.Client(transport=httpx.MockTransport(discord)))


def _temoin(tmp_path: Path, quand: datetime) -> Path:
    temoin = tmp_path / "last-success"
    temoin.write_text(quand.strftime("%Y-%m-%dT%H:%M:%SZ\n"))
    return temoin


def _reception_station(conn: Connection, quand: datetime, n: int) -> None:
    conn.execute(
        insert(raw_payloads).values(
            sha256=f"{n + 670000:064x}",
            hash_version=1,
            source="station:sta-test",
            fetched_at=quand,
            url="https://example.test",
            http_status=200,
            body_bytes=0,
            body_sha256="0" * 64,
            blob_path=f"alertes-test-{n}",
        )
    )


@pytest.mark.parametrize(
    ("age", "alerte"),
    [
        (timedelta(hours=26), False),
        (timedelta(hours=26, seconds=1), True),
        (timedelta(seconds=-1), True),
    ],
)
def test_sauvegarde_seuil_26_h(tmp_path: Path, age: timedelta, alerte: bool) -> None:
    assert bool(_sauvegarde(_temoin(tmp_path, MAINTENANT - age), MAINTENANT)) is alerte


@pytest.mark.parametrize("contenu", [None, "", "2026-11-11T10:00:00", "n'importe quoi"])
def test_sauvegarde_temoin_absent_ou_illisible(tmp_path: Path, contenu: str | None) -> None:
    temoin = tmp_path / "last-success"
    if contenu is not None:
        temoin.write_text(contenu)
    assert "sauvegarde" in _sauvegarde(temoin, MAINTENANT)


def test_messages_decoupes_sous_la_limite_discord() -> None:
    lignes = ["a" * 1500, "b" * 400, "c" * 200, "d" * 3000]
    messages = _messages(lignes)
    assert [len(m) for m in messages] == [1500 + 1 + 400, 200, 2000]


def test_webhook_absent_ou_non_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(WEBHOOK_ENV, raising=False)
    with pytest.raises(RuntimeError, match=WEBHOOK_ENV):
        envoi_discord()
    monkeypatch.setenv(WEBHOOK_ENV, "http://discord.test/api/webhooks/1/x")
    with pytest.raises(RuntimeError, match=WEBHOOK_ENV):
        envoi_discord()


def test_erreur_discord_sans_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WEBHOOK_ENV, WEBHOOK)
    envoi = envoi_discord(httpx.Client(transport=httpx.MockTransport(Discord(statut=404))))
    with pytest.raises(RuntimeError) as e:
        envoi(["essai"])
    assert "404" in str(e.value)
    assert "jeton-factice" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


@pytest.mark.db
def test_chaque_condition_alerte_une_fois_puis_se_retablit(
    conn: Connection, config_dir: Path, tmp_path: Path, discord: Discord
) -> None:
    seed(conn, load_referentiel(config_dir))
    envoi = _envoi(discord)
    om = conn.execute(select(providers.c.id).where(providers.c.code == "open-meteo")).scalar_one()
    conn.execute(update(providers).where(providers.c.id == om).values(quota={"par_jour": 10}))
    jour = MAINTENANT.replace(hour=0)
    # Valeurs de référence : 9 appels > 80 % de 10 ; station muette depuis 15 min et 1 s.
    conn.execute(insert(provider_calls), [{"provider_id": om, "called_at": jour} for _ in range(9)])
    _reception_station(conn, MAINTENANT - timedelta(minutes=15, seconds=1), 1)
    conn.execute(
        insert(job_runs).values(
            job="collecte",
            started_at=MAINTENANT - timedelta(hours=1),
            finished_at=MAINTENANT - timedelta(hours=1),
            status="echec",
            detail="FetchError",
        )
    )
    temoin = tmp_path / "absent"

    controler(conn, MAINTENANT, envoi, temoin)
    cles = set(conn.execute(select(alerts.c.cle).where(alerts.c.resolved_at.is_(None))).scalars())
    assert {
        "station_muette:sta-test",
        "completude:station:station:sta-test:",
        "job:collecte",
        "quota:open-meteo:par_jour",
        "sauvegarde",
    } <= cles
    lignes = discord.lignes()
    assert len(lignes) == len(cles)
    for attendu in (
        "Station sta-test muette",
        "Job collecte en échec (FetchError)",
        "Quota open-meteo par jour : 9/10",
        "Sauvegarde absente",
        "Complétude 2026-11-10 UTC de station:sta-test : 0.0 %",
    ):
        assert any(attendu in ligne for ligne in lignes), attendu

    # Conditions persistantes : rien n'est renvoyé.
    discord.messages.clear()
    controler(conn, MAINTENANT, envoi, temoin)
    assert discord.messages == []

    # Rétablissement de la station, du job et de la sauvegarde.
    _reception_station(conn, MAINTENANT - timedelta(minutes=15), 2)
    conn.execute(
        insert(job_runs).values(
            job="collecte",
            started_at=MAINTENANT - timedelta(minutes=10),
            finished_at=MAINTENANT - timedelta(minutes=9),
            status="succes",
        )
    )
    controler(conn, MAINTENANT, envoi, _temoin(tmp_path, MAINTENANT))
    retablies = [ligne for ligne in discord.lignes() if ligne.startswith("✅ Rétabli")]
    assert len(retablies) == 3 == len(discord.lignes())
    ouvertes = set(
        conn.execute(select(alerts.c.cle).where(alerts.c.resolved_at.is_(None))).scalars()
    )
    assert ouvertes == cles - {"station_muette:sta-test", "job:collecte", "sauvegarde"}
    assert conn.execute(select(alerts.c.id)).all().__len__() == len(cles)


@pytest.mark.db
def test_quota_a_80_pourcent_exactement_sans_alerte(
    conn: Connection, config_dir: Path, tmp_path: Path, discord: Discord
) -> None:
    seed(conn, load_referentiel(config_dir))
    om = conn.execute(select(providers.c.id).where(providers.c.code == "open-meteo")).scalar_one()
    conn.execute(update(providers).where(providers.c.id == om).values(quota={"par_jour": 10}))
    conn.execute(
        insert(provider_calls),
        [{"provider_id": om, "called_at": MAINTENANT.replace(hour=0)} for _ in range(8)],
    )
    controler(conn, MAINTENANT, _envoi(discord), tmp_path / "absent")
    assert not any("Quota open-meteo" in ligne for ligne in discord.lignes())


@pytest.mark.db
def test_envoi_en_echec_ne_modifie_pas_l_etat(
    conn: Connection, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(conn, load_referentiel(config_dir))
    monkeypatch.setenv(WEBHOOK_ENV, WEBHOOK)
    envoi = envoi_discord(httpx.Client(transport=httpx.MockTransport(Discord(statut=500))))
    with pytest.raises(RuntimeError, match="500"):
        controler(conn, MAINTENANT, envoi, tmp_path / "absent")
    assert conn.execute(select(alerts.c.id)).first() is None


def _seed_en_service(conn: Connection) -> None:
    """Référentiel réel, sta-01 en service avant MAINTENANT quelle que soit sa date réelle."""
    seed(conn, load_referentiel())
    conn.execute(
        update(stations)
        .where(stations.c.code == "sta-01")
        .values(commissioned_on=(MAINTENANT - timedelta(days=30)).date())
    )


@pytest.mark.db
@pytest.mark.parametrize(
    ("minutes", "statut", "quarantaine", "message"),
    [
        (50, 200, None, None),
        (60, 200, None, None),
        (61, 200, None, "2026-11-11 10:59 UTC"),
        (1, 401, None, "jamais"),
        (1, 200, "invalide", "jamais"),
        (-1, 200, None, "jamais"),
    ],
)
def test_station_wu_silence(
    conn: Connection,
    minutes: int,
    statut: int,
    quarantaine: str | None,
    message: str | None,
) -> None:
    _seed_en_service(conn)
    conn.execute(
        insert(raw_payloads).values(
            sha256=f"{671152:064x}",
            hash_version=1,
            source="wu-pws/sta-01",
            fetched_at=MAINTENANT - timedelta(minutes=minutes),
            url="https://example.test",
            http_status=statut,
            quarantine_reason=quarantaine,
            body_bytes=0,
            body_sha256="0" * 64,
            blob_path="alertes-wu-151",
        )
    )
    conditions = _stations_muettes(conn, MAINTENANT)
    if message is None:
        assert "station_muette:sta-01" not in conditions
    else:
        assert conditions["station_muette:sta-01"] == (
            f"Station sta-01 muette : dernière réception valide {message}"
        )


@pytest.mark.db
@pytest.mark.parametrize(
    ("minutes_poussee", "minutes_wu", "muette"),
    [(20, 30, False), (10, 120, False), (20, 120, True)],
)
def test_station_silence_combine_poussee_et_wu(
    conn: Connection, minutes_poussee: int, minutes_wu: int, muette: bool
) -> None:
    _seed_en_service(conn)
    for identifiant, source, minutes in (
        (671153, "station:sta-01", minutes_poussee),
        (671154, "wu-pws/sta-01", minutes_wu),
    ):
        conn.execute(
            insert(raw_payloads).values(
                sha256=f"{identifiant:064x}",
                hash_version=1,
                source=source,
                fetched_at=MAINTENANT - timedelta(minutes=minutes),
                url="https://example.test",
                http_status=200,
                body_bytes=0,
                body_sha256="0" * 64,
                blob_path=f"alertes-combinees-{identifiant}",
            )
        )
    assert ("station_muette:sta-01" in _stations_muettes(conn, MAINTENANT)) is muette
