"""QC SENSOR_DRIFT (#170) : dérive du capteur face aux stations officielles voisines."""

import math
import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, func, insert, select

from wsb import schema as s
from wsb.alertes import _derives
from wsb.pipeline.qc import (
    ALGORITHME,
    FLAGS_EXCLUS,
    FLAGS_INFORMATIFS,
    H_CUSUM,
    MIN_HEURES_JOUR,
    EcartJour,
    EvenementQC,
    ObservationQC,
    PeriodeDerive,
    controler,
    dernier_jour_consolide,
    detecter_derive,
    ecarts_journaliers,
    evaluer_derive,
    flags_observation,
    observation_valide,
    recentrer_voisines,
    valeurs_derive,
)
from wsb.referentiel import load_referentiel
from wsb.seed import seed

J0 = date(2027, 3, 1)
JOUR = timedelta(days=1)
HEURE = timedelta(hours=1)
PLANCHER_T = math.hypot(1.5, 0.5)  # plancher de temperature_2m (config/planchers.yaml)
PLANCHERS = [(datetime(2026, 12, 1, tzinfo=UTC), PLANCHER_T)]
SIGMA_MIN = 0.1


def serie(
    n: int,
    *,
    decalage: float = 0.4,
    bruit: float = 0.3,
    graine: int = 170,
    saut: Sequence[tuple[int, int, float]] = (),
    pente: tuple[int, float] | None = None,
) -> list[EcartJour]:
    """Écarts journaliers synthétiques : décalage normal + bruit gaussien + dérives injectées.

    `saut` : (jour de début, jour de fin exclu, amplitude) ; `pente` : (jour de début, °C/jour).
    """
    rng = random.Random(graine)
    out = []
    for i in range(n):
        x = decalage + rng.gauss(0.0, bruit)
        for debut, fin, amplitude in saut:
            if debut <= i < fin:
                x += amplitude
        if pente is not None and i >= pente[0]:
            x += pente[1] * (i - pente[0])
        out.append(EcartJour(J0 + i * JOUR, x, 24))
    return out


def detecter(ecarts: Sequence[EcartJour]) -> list[PeriodeDerive]:
    return detecter_derive(ecarts, PLANCHERS, sigma_min=SIGMA_MIN)


def jours_flagges(periodes: Sequence[PeriodeDerive]) -> set[date]:
    return {p.debut + i * JOUR for p in periodes for i in range((p.fin - p.debut).days)}


# --- Cas de référence --------------------------------------------------------------------


def test_derive_franche_detectee_des_son_debut() -> None:
    # +3 °C à partir du jour 60 (capteur décalé), série jusqu'au jour 90.
    (p,) = detecter(serie(90, saut=[(60, 90, 3.0)]))
    assert p.sens == 1
    assert p.debut == J0 + 60 * JOUR  # point de rupture CUSUM = premier jour décalé
    assert p.detection <= J0 + 62 * JOUR  # alarme en moins de 3 jours
    assert p.fin == J0 + 90 * JOUR  # encore ouverte : jusqu'au dernier jour évalué
    assert p.reference == pytest.approx(0.4, abs=0.15)
    assert p.ecart_detection == pytest.approx(3.0, abs=0.4)
    assert p.seuil_h == pytest.approx(max(H_CUSUM * p.sigma, PLANCHER_T))
    assert p.plancher == PLANCHER_T


def test_jour_isole_ne_declenche_ni_ne_clot() -> None:
    # Série sans bruit (sigma = sigma_min, 5 sigma = 0,5 °C < k) : h vaut alors le plancher.
    calme = serie(60, bruit=0.0)
    pic = [e if e.jour != J0 + 40 * JOUR else EcartJour(e.jour, e.ecart + 1.5, 24) for e in calme]
    assert detecter(pic) == []
    # Dérive de +3 °C avec un seul jour normal au milieu : une seule période, non fragmentée.
    derive = serie(90, bruit=0.0, saut=[(40, 60, 3.0), (61, 90, 3.0)])
    (p,) = detecter(derive)
    assert (p.debut, p.fin) == (J0 + 40 * JOUR, J0 + 90 * JOUR)


def test_derive_froide_detectee_avec_sens_negatif() -> None:
    (p,) = detecter(serie(80, saut=[(50, 80, -2.5)]))
    assert (p.sens, p.debut) == (-1, J0 + 50 * JOUR)


def test_derive_lente_detectee() -> None:
    # 0,1 °C/jour : sous le seuil au début, détectée avant d'atteindre 2 °C.
    (p,) = detecter(serie(120, pente=(40, 0.1)))
    assert p.sens == 1
    assert p.detection < J0 + 60 * JOUR
    assert p.debut >= J0 + 40 * JOUR


def test_bruit_sous_le_plancher_aucune_derive() -> None:
    # Un an de bruit réaliste (écart-type 0,5 °C) autour d'un décalage constant de site.
    assert detecter(serie(365, bruit=0.5, decalage=1.2)) == []


def test_decalage_sous_la_moitie_du_plancher_ignore() -> None:
    # +0,6 °C < k = plancher / 2 ≈ 0,79 °C : indiscernable de l'incertitude acceptée.
    assert PLANCHER_T / 2 > 0.6
    assert detecter(serie(200, saut=[(60, 200, 0.6)])) == []


def test_retour_a_la_normale_ferme_la_periode() -> None:
    periodes = detecter(serie(130, saut=[(60, 80, 3.0)]))
    (p,) = periodes
    assert p.debut == J0 + 60 * JOUR
    assert p.fin == J0 + 80 * JOUR  # premier jour revenu à la référence, exclu
    # Surveillance reprise ensuite, la référence excluant les jours en dérive : rien d'autre.
    assert jours_flagges(periodes) == {J0 + i * JOUR for i in range(60, 80)}


def test_deux_derives_successives() -> None:
    periodes = detecter(serie(200, saut=[(60, 75, 3.0), (150, 200, -3.0)]))
    assert [(p.debut, p.sens) for p in periodes] == [(J0 + 60 * JOUR, 1), (J0 + 150 * JOUR, -1)]


def test_reference_insuffisante_aucune_detection() -> None:
    # Moins de 20 jours valides dans les 30 précédents : aucun jour n'est évalué.
    assert detecter(serie(20, saut=[(10, 20, 4.0)])) == []
    clairsemee = [e for i, e in enumerate(serie(90, saut=[(60, 90, 4.0)])) if i % 2 == 0]
    assert detecter(clairsemee) == []  # 15 jours sur 30 : référence insuffisante


def test_jours_manquants_ne_comblent_rien() -> None:
    # Voisines absentes 25 jours au milieu de la dérive : la période les couvre (même capteur
    # avant et après), mais ne s'étend pas au-delà du dernier jour évalué.
    ecarts = [e for i, e in enumerate(serie(120, saut=[(60, 120, 3.0)])) if not 70 <= i < 95]
    ecarts = [e for e in ecarts if e.jour < J0 + 110 * JOUR]
    (p,) = detecter(ecarts)
    assert p.debut == J0 + 60 * JOUR
    assert p.fin == J0 + 110 * JOUR


def test_sans_plancher_aucune_detection() -> None:
    assert detecter_derive(serie(90, saut=[(60, 90, 3.0)]), [], sigma_min=SIGMA_MIN) == []


def test_version_de_plancher_en_vigueur() -> None:
    # Un plancher énorme à partir du jour 55 rend le saut de +3 °C indiscernable.
    planchers = [*PLANCHERS, (datetime.combine(J0 + 55 * JOUR, datetime.min.time(), UTC), 10.0)]
    assert detecter_derive(serie(90, saut=[(60, 90, 3.0)]), planchers, sigma_min=SIGMA_MIN) == []


@pytest.mark.parametrize("graine", [7, 170, 2027])
def test_flags_jamais_contredits_quand_la_serie_s_allonge(graine: int) -> None:
    # Ajout seul : un jour flaggé avec une série plus courte reste flaggé avec la série entière.
    complete = serie(150, saut=[(60, 80, 3.0), (110, 150, 2.5)], bruit=0.5, graine=graine)
    final = jours_flagges(detecter(complete))
    assert final
    for n in range(20, len(complete)):
        assert jours_flagges(detecter(complete[:n])) <= final, n


def test_surveillance_reprend_apres_vingt_jours_normaux() -> None:
    # Dérive jours 60-79 ; seconde dérive au jour 95 : seuls 15 jours normaux depuis, invisible
    # tant que la référence n'a pas 20 jours hors dérive (jour 100).
    periodes = detecter(serie(140, saut=[(60, 80, 3.0), (95, 140, 3.0)]))
    assert [p.debut for p in periodes] == [J0 + 60 * JOUR, J0 + 100 * JOUR]


def test_radiation_error_garde_l_heure_mais_un_saut_l_ecarte() -> None:
    debut = datetime(2027, 6, 1, tzinfo=UTC)
    obs = [ObservationQC(i, "temperature_2m", debut + i * HEURE, 20.0) for i in range(3)]
    obs.append(ObservationQC(9, "temperature_2m", debut + 120 * HEURE, 20.0))  # « maintenant »
    deja = [
        EvenementQC("temperature_2m", 0, debut, debut, "RADIATION_ERROR"),
        EvenementQC("temperature_2m", 1, debut + HEURE, debut + HEURE, "SAUT"),
    ]
    assert sorted(valeurs_derive(obs, deja)) == [debut, debut + 2 * HEURE]


# --- Écarts journaliers : voisines manquantes ----------------------------------------------


def heures(jour: date, n: int = 24) -> list[datetime]:
    debut = datetime.combine(jour, datetime.min.time(), UTC)
    return [debut + i * HEURE for i in range(n)]


def test_ecart_station_moins_mediane_des_voisines() -> None:
    hs = heures(J0)
    station = {h: 10.0 for h in hs}
    voisines = [{h: 8.0 for h in hs}, {h: 9.0 for h in hs}, {h: 30.0 for h in hs}]
    (e,) = ecarts_journaliers(station, voisines)
    assert (e.jour, e.ecart, e.heures) == (J0, 1.0, 24)  # médiane 9 : la voisine aberrante pèse 0


def test_une_seule_voisine_aucun_ecart() -> None:
    hs = heures(J0)
    assert ecarts_journaliers({h: 10.0 for h in hs}, [{h: 9.0 for h in hs}, {}]) == []


def test_jour_incomplet_aucun_ecart() -> None:
    hs = heures(J0)
    station = {h: 10.0 for h in hs}
    # Seconde voisine présente 17 h sur 24 : sous MIN_HEURES_JOUR.
    voisines = [{h: 9.0 for h in hs}, {h: 9.0 for h in hs[: MIN_HEURES_JOUR - 1]}]
    assert ecarts_journaliers(station, voisines) == []
    # 18 heures réparties sur la journée (une heure sur quatre manque) : jour évalué.
    voisines[1] = {h: 9.0 for i, h in enumerate(hs) if i % 4 != 3}
    (e,) = ecarts_journaliers(station, voisines)
    assert e.heures == MIN_HEURES_JOUR


def test_heures_manquantes_regroupees_aucun_ecart() -> None:
    # 18 heures mais le dernier quart (18-24 h UTC) vide : biais diurne possible, jour écarté.
    hs = heures(J0)
    station = {h: 10.0 for h in hs}
    voisines = [{h: 9.0 for h in hs}, {h: 9.0 for h in hs[:MIN_HEURES_JOUR]}]
    assert ecarts_journaliers(station, voisines) == []


def test_voisine_absente_ne_fait_pas_sauter_la_reference() -> None:
    # Décalages de site 10 / 11 / 12 °C ; la station lit 10 °C. Valeurs calculées à la main :
    # médiane brute = 11 (écart -1) ; sans la voisine à 12 °C, médiane brute = 10,5 (écart -0,5).
    # Recentrées sur leur décalage habituel (-1, 0, +1), les voisines donnent 11 dans les deux cas.
    # Sept jours avec les trois voisines (168 h communes par paire), le huitième sans la 3e.
    avant = [h for i in range(7) for h in heures(J0 + i * JOUR)]
    apres = heures(J0 + 7 * JOUR)
    station = {h: 10.0 for h in avant + apres}
    voisines = [
        {h: 10.0 for h in avant + apres},
        {h: 11.0 for h in avant + apres},
        {h: 12.0 for h in avant},  # en panne le huitième jour
    ]
    ecarts = {e.jour: e.ecart for e in ecarts_journaliers(station, voisines)}
    assert ecarts[J0] == -1.0
    assert ecarts[J0 + 7 * JOUR] == -1.0  # sans recentrage : -0,5


def test_recentrer_voisines_cas_limites() -> None:
    hs = [h for i in range(7) for h in heures(J0 + i * JOUR)]
    # Deux voisines (10 et 12 °C) : décalages -1 et +1, toutes deux ramenées à 11.
    a, b = recentrer_voisines([{h: 10.0 for h in hs}, {h: 12.0 for h in hs}])
    assert set(a.values()) == set(b.values()) == {11.0}
    # Moins d'une semaine en commun : paire ignorée, aucune voisine n'est recentrée.
    a, b = recentrer_voisines([{h: 10.0 for h in hs[:100]}, {h: 12.0 for h in hs[:100]}])
    assert (set(a.values()), set(b.values())) == ({10.0}, {12.0})
    assert recentrer_voisines([]) == []


def test_cusum_trajectoire_calculee_a_la_main() -> None:
    # Référence : 20 jours à 0 → mu = 0, MAD = 0, sigma = sigma_min = 0,1.
    # Plancher 1,6 → k = 0,8 ; h = max(5 * 0,1, 2k) = 1,6.
    # Jours 20-24 à 1,5 : S+ = 0,7 ; 1,4 ; 2,1 > 1,6 → alarme au jour 22, rupture au jour 20.
    # En dérive (mu = 0, sens +1) : R = max(0, R + 0,8 - 1,5) = 0 aux jours 22-24.
    # Jours 25-27 à 0 : R = 0,8 ; 1,6 (pas > h) ; 2,4 > h → fin = dernier R nul (24) + 1 = 25.
    valeurs = [0.0] * 20 + [1.5] * 5 + [0.0] * 3
    ecarts = [EcartJour(J0 + i * JOUR, x, 24) for i, x in enumerate(valeurs)]
    (p,) = detecter_derive(ecarts, [(datetime(2026, 12, 1, tzinfo=UTC), 1.6)], sigma_min=SIGMA_MIN)
    assert (p.debut, p.detection, p.fin, p.sens) == (
        J0 + 20 * JOUR,
        J0 + 22 * JOUR,
        J0 + 25 * JOUR,
        1,
    )
    assert (p.reference, p.sigma, p.seuil_h) == (0.0, SIGMA_MIN, 1.6)
    assert p.ecart_detection == pytest.approx(1.5)
    # Un jour de moins à 1,5 : S+ plafonne à 1,4 ≤ h, aucune alarme.
    ecarts_courts = [EcartJour(J0 + i * JOUR, x, 24) for i, x in enumerate([0.0] * 20 + [1.5] * 2)]
    assert (
        detecter_derive(
            ecarts_courts, [(datetime(2026, 12, 1, tzinfo=UTC), 1.6)], sigma_min=SIGMA_MIN
        )
        == []
    )


def test_jour_utc_meme_avec_horodatage_local() -> None:
    from zoneinfo import ZoneInfo

    est = ZoneInfo("America/Toronto")
    hs = [h.astimezone(est) for h in heures(J0)]  # 19:00 la veille, heure locale
    voisines = [{h: 9.0 for h in heures(J0)}, {h: 9.0 for h in heures(J0)}]
    (e,) = ecarts_journaliers({h: 10.0 for h in hs}, voisines)
    assert e.jour == J0


def test_consolidation_attend_la_fenetre_de_collecte() -> None:
    # Fenêtre ECCC de 48 h : le 3 n'est complet qu'à partir du 6 00:00 UTC.
    assert dernier_jour_consolide(datetime(2027, 3, 5, 23, tzinfo=UTC)) == date(2027, 3, 2)
    assert dernier_jour_consolide(datetime(2027, 3, 6, 0, tzinfo=UTC)) == date(2027, 3, 3)


# --- Événements -----------------------------------------------------------------------------


def test_evenement_par_observation_du_jour_en_derive() -> None:
    p = PeriodeDerive(J0, J0 + JOUR, J0, 1, 0.4, 0.3, 1.5, PLANCHER_T, 3.0)
    veille = datetime.combine(J0, datetime.min.time(), UTC) - HEURE
    obs = [
        ObservationQC(1, "temperature_2m", veille, 5.0),
        *(ObservationQC(10 + i, "temperature_2m", h, 5.0) for i, h in enumerate(heures(J0))),
        ObservationQC(2, "temperature_2m", veille + 25 * HEURE, 5.0),
        ObservationQC(3, "dew_point_2m", veille + 2 * HEURE, 1.0),
    ]
    evs = evaluer_derive(obs, "temperature_2m", [p])
    assert [e.observation_id for e in evs] == list(range(10, 34))
    assert {e.flag for e in evs} == {"SENSOR_DRIFT"}
    assert evs[0].details["debut_derive"] == J0.isoformat()
    assert evs[0].details["k"] == PLANCHER_T / 2
    assert obs[1].value == 5.0  # jamais modifiée


def test_flag_exclut_des_scores() -> None:
    assert "SENSOR_DRIFT" in FLAGS_EXCLUS
    assert "SENSOR_DRIFT" not in FLAGS_INFORMATIFS
    assert not observation_valide({"SENSOR_DRIFT"})


# --- En base : controler, idempotence, alerte Discord -----------------------------------------


def _preparer(conn: Connection, config_dir: Path) -> dict[str, int]:
    seed(conn, load_referentiel(config_dir))
    payload = conn.execute(
        insert(s.raw_payloads)
        .values(
            sha256="a" * 64,
            body_sha256="b" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=datetime(2027, 3, 1, tzinfo=UTC),
            url="/",
            http_status=200,
            body_bytes=0,
            blob_path="test/derive",
        )
        .returning(s.raw_payloads.c.id)
    ).scalar_one()
    station = conn.execute(select(s.stations.c.id)).scalar_one()
    temperature = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    conn.execute(
        insert(s.uncertainty_floors).values(
            station_id=station,
            variable_id=temperature,
            valid_from=datetime(2026, 12, 1, tzinfo=UTC),
            floor=PLANCHER_T,
            sensor_component=1.5,
            sensor_source="defaut",
            representativeness=0.5,
            justification="test",
        )
    )
    voisines = []
    for i in range(3):
        ext = conn.execute(
            insert(s.external_stations)
            .values(
                code=f"eccc-test-{i}",
                name=f"Voisine {i}",
                network="eccc",
                network_station_id=f"70000{i}",
                lat=45.5,
                lon=-73.5,
                elevation_m=30.0,
            )
            .returning(s.external_stations.c.id)
        ).scalar_one()
        conn.execute(
            insert(s.station_neighbours).values(
                station_id=station, external_station_id=ext, distance_km=30.0 + i
            )
        )
        voisines.append(ext)
    return {
        "payload": payload,
        "station": station,
        "temperature": temperature,
        "v0": voisines[0],
        "v1": voisines[1],
        "v2": voisines[2],
    }


@pytest.mark.db
def test_en_base_derive_flaggee_idempotente_et_alertee(conn: Connection, config_dir: Path) -> None:
    ids = _preparer(conn, config_dir)
    rng = random.Random(170)
    n_jours, debut_derive = 70, 50
    obs_ids: dict[datetime, int] = {}

    def inserer(jours: range) -> None:
        voisines_rows = []
        for d in jours:
            for h in heures(J0 + d * JOUR):
                base = 5.0 + 6.0 * math.sin(2 * math.pi * (h.hour - 9) / 24)
                derive = 3.0 if d >= debut_derive else 0.0
                obs_ids[h] = conn.execute(
                    insert(s.observations)
                    .values(
                        station_id=ids["station"],
                        variable_id=ids["temperature"],
                        valid_time=h,
                        value=base + 0.4 + derive + rng.gauss(0.0, 0.3),
                        payload_id=ids["payload"],
                    )
                    .returning(s.observations.c.id)
                ).scalar_one()
                for k in ("v0", "v1", "v2"):
                    voisines_rows.append(
                        {
                            "external_station_id": ids[k],
                            "variable_id": ids["temperature"],
                            "valid_time": h,
                            "value": base + rng.gauss(0.0, 0.3),
                            "qc_flags": [],
                            "payload_id": ids["payload"],
                        }
                    )
        conn.execute(insert(s.observations_external), voisines_rows)

    def evenements() -> list[Any]:
        return list(
            conn.execute(
                select(s.qc_events).where(
                    s.qc_events.c.flag == "SENSOR_DRIFT",
                    s.qc_events.c.algorithm_version == ALGORITHME,
                )
            ).all()
        )

    def attendus(jusqu_a: int) -> set[int]:
        return {obs_ids[h] for d in range(debut_derive, jusqu_a) for h in heures(J0 + d * JOUR)}

    # Premier passage avec 60 jours : dernier jour consolidé = J0 + 56 j.
    inserer(range(60))
    controler(conn)
    assert {e.observation_id for e in evenements()} == attendus(57)

    # Dix jours de plus : les flags s'ajoutent, sans doublon ni contradiction.
    inserer(range(60, n_jours))
    avant = conn.execute(select(s.observations).order_by(s.observations.c.id)).all()
    controler(conn)
    evs = evenements()
    # Dernière heure : J0 + 69 j 23 h ; - 48 h → J0 + 67 j 23 h : dernier jour complet J0 + 66 j.
    assert sorted(e.observation_id for e in evs) == sorted(attendus(n_jours - 3))
    assert {e.details["debut_derive"] for e in evs} == {(J0 + debut_derive * JOUR).isoformat()}
    une = obs_ids[heures(J0 + 55 * JOUR)[12]]
    assert not observation_valide(flags_observation(conn, une))
    assert observation_valide(flags_observation(conn, obs_ids[heures(J0 + 40 * JOUR)[12]]))

    # Idempotent ; les observations ne sont jamais modifiées.
    assert controler(conn).evenements == 0
    assert conn.execute(select(s.observations).order_by(s.observations.c.id)).all() == avant

    # Alerte : épisode récent → une condition ; 7 jours plus tard → plus rien.
    fin = datetime.combine(J0 + (n_jours - 3) * JOUR, datetime.min.time(), UTC)
    alertes = _derives(conn, fin + 2 * HEURE)
    assert list(alertes) == [f"derive:sta-test:temperature_2m:{J0 + debut_derive * JOUR}"]
    assert "écart +3" in next(iter(alertes.values()))
    assert _derives(conn, fin + timedelta(days=8)) == {}


@pytest.mark.db
def test_en_base_voisines_manquantes_aucun_flag(conn: Connection, config_dir: Path) -> None:
    ids = _preparer(conn, config_dir)
    lignes: list[tuple[int, datetime, float, list[str]]] = []
    for d in range(60):
        for h in heures(J0 + d * JOUR):
            conn.execute(
                insert(s.observations).values(
                    station_id=ids["station"],
                    variable_id=ids["temperature"],
                    valid_time=h,
                    value=10.0 + (4.0 if d >= 40 else 0.0),
                    payload_id=ids["payload"],
                )
            )
            # Une seule voisine sans flag ; la seconde porte un flag ECCC (estimée).
            lignes.append((ids["v0"], h, 9.0, []))
            lignes.append((ids["v1"], h, 9.0, ["ECCC_E"]))
    conn.execute(
        insert(s.observations_external),
        [
            {
                "external_station_id": ext,
                "variable_id": ids["temperature"],
                "valid_time": h,
                "value": v,
                "qc_flags": f,
                "payload_id": ids["payload"],
            }
            for ext, h, v, f in lignes
        ],
    )
    controler(conn)
    n = conn.execute(
        select(func.count()).select_from(s.qc_events).where(s.qc_events.c.flag == "SENSOR_DRIFT")
    ).scalar_one()
    assert n == 0
