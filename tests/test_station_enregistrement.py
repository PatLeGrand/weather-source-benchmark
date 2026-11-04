"""Masquage et identifiant des envois de la console (décision #30, `docs/collecte.md`)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from wsb.station.enregistrement import (
    MASQUE,
    MasquageError,
    enregistrer,
    horodatage,
    identifiant,
    masquer,
    masquer_corps,
)

PATH = "/weatherstation/updateweatherstation.php"
QUERY = (
    "ID=TEST01&PASSWORD=s%3Dcr+t&dateutc=2026-10-21+17%3A0%3A36&baromin=29.92"
    "&tempf=71.9&humidity=35&rainin=0&dailyrainin=0.00"
)
RECU = datetime(2026, 10, 21, 16, 0, 36, 123456, tzinfo=UTC)


def _enr(query: str = QUERY, recu: datetime = RECU, body: bytes = b"") -> str:
    return enregistrer(
        station_id="maison",
        method="GET",
        path=PATH,
        query=query,
        body=body,
        recu_le=recu,
        clock_synced=True,
        monotonic_ns=1,
        boot_id="b",
    ).id


def test_masquage_sans_decoder_ni_reencoder() -> None:
    assert masquer(QUERY) == QUERY.replace("PASSWORD=s%3Dcr+t", f"PASSWORD={MASQUE}")


@pytest.mark.parametrize(
    "segment",
    ["PASSWORD=x", "password=x", "PassKey=x", "KEY=x", "PASS%57ORD=x", "+key+=x", "KEY="],
)
def test_cles_secretes_masquees(segment: str) -> None:
    cle = segment.split("=", 1)[0]
    assert masquer(f"a=1&{segment}&b=2") == f"a=1&{cle}={MASQUE}&b=2"


@pytest.mark.parametrize("segment", ["apikey=x", "keyboard=x", "PASSWORD", "x=PASSWORD"])
def test_autres_cles_intactes(segment: str) -> None:
    assert masquer(f"a=1&{segment}") == f"a=1&{segment}"


def test_cle_repetee_toutes_masquees() -> None:
    assert masquer("PASSWORD=a&PASSWORD=b") == f"PASSWORD={MASQUE}&PASSWORD={MASQUE}"


@pytest.mark.parametrize(
    ("corps", "attendu"),
    [
        ('{"ID": "T", "Password": "s\\"cr"}', '{"ID":"T","Password":"***"}'),
        ('{"PASSWORD": 123456}', '{"PASSWORD":"***"}'),
        ('{"Key": ["abc"]}', '{"Key":"***"}'),
        ('{"\\u0070assword": "abc"}', '{"password":"***"}'),
        ('[{"a": {"passkey": {"x": 1}}}]', '[{"a":{"passkey":"***"}}]'),
        ('{"n": "x&key=abc"}', '{"n":"x&key=abc"}'),
    ],
)
def test_corps_json_masque(corps: str, attendu: str) -> None:
    assert masquer_corps(corps) == attendu


def test_corps_formulaire_non_reencode() -> None:
    assert masquer_corps("a=%7B&KEY=abc&b=1+2") == f"a=%7B&KEY={MASQUE}&b=1+2"


segments = st.text(alphabet="abcdekyKYPASWORD%=+.0123456789", max_size=12)


@given(st.lists(segments, min_size=1, max_size=8))
def test_masquage_ne_touche_que_les_secrets(parts: list[str]) -> None:
    chaine = "&".join(parts)
    resultat = masquer(chaine).split("&")
    assert len(resultat) == len(parts)
    for avant, apres in zip(parts, resultat, strict=True):
        assert apres == avant or apres == f"{avant.split('=', 1)[0]}={MASQUE}"
    assert masquer(masquer(chaine)) == masquer(chaine)


def test_enregistrement_masque_et_sans_secret() -> None:
    e = enregistrer(
        station_id="maison",
        method="POST",
        path=PATH,
        query="ID=TEST01&PASSWORD=abc",
        body=b"PASSKEY=zz&tempf=1",
        recu_le=RECU,
        clock_synced=False,
        monotonic_ns=42,
        boot_id="b",
    )
    assert "abc" not in e.query
    assert "zz" not in e.body
    assert e.received_at == "2026-10-21T16:00:36.123456Z"
    assert e.hash_version == 1


def test_trois_envois_meme_id() -> None:
    """Les 3 envois d'une mesure, reçus à 6 s d'intervalle, donnent un seul identifiant."""
    ids = {_enr(recu=RECU + timedelta(seconds=6 * i)) for i in range(3)}
    assert len(ids) == 1


def test_mot_de_passe_hors_hash() -> None:
    """Le hash porte sur la query masquée : changer de mot de passe ne change pas l'id."""
    assert _enr() == _enr(query=QUERY.replace("s%3Dcr+t", "autre"))


@pytest.mark.parametrize("dateutc", [None, "", "now", "NOW", "+now+"])
def test_dateutc_inexploitable_ajoute_received_at(dateutc: str | None) -> None:
    query = "ID=TEST01&tempf=71.9" + ("" if dateutc is None else f"&dateutc={dateutc}")
    assert _enr(query=query) != _enr(query=query, recu=RECU + timedelta(seconds=6))


def test_dateutc_non_controle() -> None:
    """`17:0:36` ou une heure en avance restent des `dateutc` valides (pas de contrôle)."""
    plus_tard = RECU + timedelta(seconds=6)
    assert _enr(query="dateutc=17%3A0%3A36") == _enr(query="dateutc=17%3A0%3A36", recu=plus_tard)


def test_vecteur_de_reference() -> None:
    """Valeur figée : le VPS (#45) doit retrouver exactement ce hash (hash_version 1)."""
    query = masquer(QUERY)
    assert identifiant("maison", "GET", PATH, query, "", "2026-10-21T16:00:36.123456Z") == (VECTEUR)


VECTEUR = "15093de95c3b6bd0c95d57a817c824f1028319a20bd19d65ae73b413a742eac3"


def test_heure_non_utc_refusee() -> None:
    with pytest.raises(ValueError, match="UTC"):
        horodatage(datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=-5))))
    with pytest.raises(ValueError, match="UTC"):
        horodatage(datetime(2026, 1, 1))  # noqa: DTZ001


def test_horodatage_microsecondes_et_z() -> None:
    assert horodatage(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)) == "2026-01-02T03:04:05.000000Z"


def test_masquage_defaillant_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("wsb.station.enregistrement.masquer", lambda s: s)
    with pytest.raises(MasquageError):
        _enr()
