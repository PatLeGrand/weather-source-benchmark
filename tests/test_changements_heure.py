"""Changements d'heure à Toronto (#214) : bornes de jour, fenêtres et strates restent en UTC.

Les tests propres à un module (appariement, normalisation, complétude WU) vivent à côté de
ses helpers ; ce fichier couvre les fonctions pures communes.
"""

from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from wsb.completude import bilan_journalier
from wsb.ordonnancement import jour_utc
from wsb.pipeline.metriques import bornes_fenetre, strate_heure
from wsb.station.wu_pws import jours_rattrapage

TORONTO = ZoneInfo("America/Toronto")
# Jours de changement d'heure : printemps 2026, automne 2026, printemps 2027.
JOURS = [date(2026, 3, 8), date(2026, 11, 1), date(2027, 3, 14)]
US = timedelta(microseconds=1)


def _minuit(jour: date) -> datetime:
    return datetime.combine(jour, time(), UTC)


def test_les_dates_sont_bien_des_changements_d_heure() -> None:
    for jour in JOURS:
        veille = datetime.combine(jour, time(12), TORONTO) - timedelta(days=1)
        lendemain = datetime.combine(jour, time(12), TORONTO)
        assert veille.utcoffset() != lendemain.utcoffset()


@pytest.mark.parametrize("jour", JOURS)
def test_strates_heure_du_jour_utc(jour: date) -> None:
    # Le jour UTC compte toujours 24 h : huit tranches de 3 h, sans trou ni doublon, même si
    # le jour local en compte 23 ou 25. L'instant exprimé à Toronto donne la même strate.
    heures = [_minuit(jour) + timedelta(hours=k) for k in range(24)]
    obtenues = [strate_heure(h.astimezone(TORONTO)) for h in heures]
    assert obtenues == [strate_heure(h) for h in heures]
    assert Counter(obtenues) == {f"{d:02d}-{d + 3:02d}": 3 for d in range(0, 24, 3)}


def test_heure_locale_repetee_reste_dans_deux_strates() -> None:
    # 01:30 existe deux fois à Toronto le 2026-11-01 (EDT puis EST) : deux instants UTC.
    a = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    b = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    assert a.astimezone(TORONTO).time() == b.astimezone(TORONTO).time() == time(1, 30)
    assert (strate_heure(a), strate_heure(b)) == ("03-06", "06-09")


@pytest.mark.parametrize("jour", JOURS)
def test_bornes_fenetre(jour: date) -> None:
    fin = _minuit(jour) + timedelta(days=1) - US
    for fenetre, jours in [("30j", 30), ("90j", 90)]:
        debut, borne = bornes_fenetre(fenetre, fin)
        assert borne == fin
        assert debut is not None
        assert debut.utcoffset() == timedelta(0) and debut.time() == time()
        assert fin - debut == timedelta(days=jours) - US


@pytest.mark.parametrize("jour", JOURS)
def test_jour_utc(jour: date) -> None:
    # Job quotidien du lendemain à 04:20 UTC ; même instant exprimé à Toronto.
    instant = datetime.combine(jour + timedelta(days=1), time(4, 20), UTC)
    attendu = (_minuit(jour), _minuit(jour) + timedelta(days=1) - US)
    assert jour_utc(instant) == attendu
    assert jour_utc(instant.astimezone(TORONTO)) == attendu


@pytest.mark.parametrize("jour", JOURS)
def test_completude_bornes_du_jour_utc(jour: date) -> None:
    conn = MagicMock()
    conn.execute.return_value.mappings.return_value = []
    conn.execute.return_value.scalars.return_value.all.return_value = []
    bilan_journalier(conn, jour)
    params = conn.execute.call_args.args[1]
    assert params["debut"] == _minuit(jour)
    assert params["fin"] - params["debut"] == timedelta(days=1)


@pytest.mark.parametrize(
    ("jour", "minuit_suivant"),
    [
        # Minuit local suivant : 04:00 UTC en heure d'été, 05:00 UTC en heure normale.
        (date(2026, 3, 8), datetime(2026, 3, 9, 4, tzinfo=UTC)),
        (date(2026, 11, 1), datetime(2026, 11, 2, 5, tzinfo=UTC)),
        (date(2027, 3, 14), datetime(2027, 3, 15, 4, tzinfo=UTC)),
    ],
)
def test_rattrapage_wu_jour_local_clos_a_minuit_local(jour: date, minuit_suivant: datetime) -> None:
    tz = "America/Toronto"
    veille = jour - timedelta(days=1)
    premier = datetime.combine(veille, time(23), TORONTO)
    assert jours_rattrapage(premier, set(), minuit_suivant, tz) == [veille, jour]
    # Une seconde avant minuit local, le jour du changement n'est pas encore clos.
    assert jours_rattrapage(premier, set(), minuit_suivant - timedelta(seconds=1), tz) == [veille]
