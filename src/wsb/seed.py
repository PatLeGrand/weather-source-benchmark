"""`wsb seed` : synchronise le référentiel en base avec `config/` (#38).

Idempotent : un second passage ne modifie rien (ni ligne, ni séquence d'identité). On compare
l'état voulu à l'état en base et on n'écrit que la différence :
- ligne absente → INSERT ;
- ligne différente → UPDATE (le référentiel n'est pas append-only ; son historique est celui
  de config/ dans git) ;
- ligne en base absente de la config → `active = false`, jamais de DELETE (des mesures
  peuvent la référencer). Elle redevient active si elle revient dans la config.
- planchers d'incertitude (#168) : exception, table en ajout seul ; un changement ajoute une
  version datée au lieu de modifier la ligne.

Garde-fou : l'unité, l'agrégation, la fenêtre, l'appariement et le caractère circulaire d'une
variable déjà en base ne changent pas, car cela réinterpréterait en silence toutes les valeurs
stockées. Il faut une migration. La plage valide, elle, peut évoluer (le QC se recalcule).

Tout se fait dans la transaction de l'appelant, sous verrou consultatif : deux seeds
concurrents s'exécutent l'un après l'autre.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Table, func, insert, select, update

from wsb import schema
from wsb.referentiel import Referentiel

# Clé du verrou consultatif (pg_advisory_xact_lock), propre au seed.
LOCK_KEY = 38_000_001

# Colonnes dont la modification est refusée une fois la ligne en base.
IMMUABLES: dict[str, tuple[str, ...]] = {
    "variables": ("unit", "aggregation_type", "window_minutes", "pairing", "circular"),
    # Les observations externes sont rattachées à la station par id : changer son identité
    # réseau les réattribuerait en silence à une autre station.
    "external_stations": ("network", "network_station_id"),
}


class SeedError(RuntimeError):
    """Config incompatible avec l'état en base."""


@dataclass(frozen=True)
class Bilan:
    inserees: int = 0
    modifiees: int = 0
    desactivees: int = 0

    @property
    def vide(self) -> bool:
        return not (self.inserees or self.modifiees or self.desactivees)


Cle = tuple[Any, ...]


def _sync(
    conn: Connection,
    table: Table,
    cles: Sequence[str],
    lignes: Sequence[Mapping[str, Any]],
) -> tuple[Bilan, dict[Cle, int]]:
    """Aligne `table` sur `lignes` ; renvoie le bilan et l'id de chaque clé voulue."""
    existantes = {
        tuple(r[c] for c in cles): r for r in conn.execute(select(table)).mappings().all()
    }
    immuables = IMMUABLES.get(table.name, ())
    ids: dict[Cle, int] = {}
    inserees = modifiees = 0

    for ligne in lignes:
        voulue = {**ligne, "active": True}
        cle = tuple(voulue[c] for c in cles)
        if cle in ids:
            raise SeedError(f"{table.name} : clé en double {cle}")
        en_base = existantes.get(cle)
        if en_base is None:
            ids[cle] = conn.execute(insert(table).values(voulue).returning(table.c.id)).scalar_one()
            inserees += 1
            continue
        ids[cle] = en_base["id"]
        diff = {c: v for c, v in voulue.items() if en_base[c] != v}
        for c in immuables:
            if c in diff:
                raise SeedError(
                    f"{table.name} {cle} : {c} {en_base[c]!r} → {diff[c]!r} refusé "
                    "(réinterpréterait les valeurs stockées ; passer par une migration)"
                )
        if diff:
            conn.execute(update(table).where(table.c.id == en_base["id"]).values(diff))
            modifiees += 1

    a_desactiver = [r["id"] for k, r in existantes.items() if k not in ids and r["active"]]
    if a_desactiver:
        conn.execute(update(table).where(table.c.id.in_(a_desactiver)).values(active=False))
    return Bilan(inserees, modifiees, len(a_desactiver)), ids


def _altitude(code: str, altitude_m: float | None) -> float:
    if altitude_m is None:
        raise SeedError(f"voisine {code} : altitude_m obligatoire")
    return altitude_m


def composer_plancher(capteur: float, representativite: float) -> float:
    """Plancher d'incertitude : erreurs capteur et représentativité supposées indépendantes."""
    return math.hypot(capteur, representativite)


def _planchers(
    conn: Connection, ref: Referentiel, sta_ids: dict[Cle, int], var_ids: dict[Cle, int]
) -> Bilan:
    """Ajoute une version de plancher par `(station, variable)` dont la valeur voulue a changé.

    Table en ajout seul : jamais de mise à jour ni de suppression. La précision constructeur
    du capteur (`capteurs.<variable>.precision`) remplace la composante capteur par défaut.
    Une variable retirée de `planchers.yaml` garde sa dernière version.
    """
    t = schema.uncertainty_floors
    # Dernière version de chaque couple : la plus récente écrase les précédentes.
    en_base = {
        (r.station_id, r.variable_id): r
        for r in conn.execute(select(t).order_by(t.c.valid_from, t.c.id))
    }
    nouvelles = []
    for s in ref.stations:
        for var, p in sorted(ref.planchers.items()):
            capteur = s.capteurs.get(var)
            precision = capteur.precision if capteur is not None else None
            composante = p.capteur if precision is None else precision
            voulue: dict[str, Any] = {
                "station_id": sta_ids[(s.id,)],
                "variable_id": var_ids[(var,)],
                "sensor_component": composante,
                "sensor_source": "defaut" if precision is None else "constructeur",
                "representativeness": p.representativite,
                "justification": p.justification,
            }
            actuelle = en_base.get((voulue["station_id"], voulue["variable_id"]))
            if actuelle is not None and all(actuelle._mapping[k] == v for k, v in voulue.items()):
                continue
            floor = composer_plancher(composante, p.representativite)
            # Heure réelle d'insertion (pas celle du début de transaction) : deux seeds dans
            # une même transaction donnent deux versions distinctes et ordonnées.
            nouvelles.append({**voulue, "floor": floor, "valid_from": func.clock_timestamp()})
    for ligne in nouvelles:
        conn.execute(insert(t).values(ligne))
    return Bilan(inserees=len(nouvelles))


def seed(conn: Connection, ref: Referentiel) -> dict[str, Bilan]:
    """Synchronise les tables du référentiel ; l'appelant valide ou annule la transaction."""
    conn.execute(select(func.pg_advisory_xact_lock(LOCK_KEY)))
    bilans: dict[str, Bilan] = {}

    bilans["variables"], var_ids = _sync(
        conn,
        schema.variables,
        ["code"],
        [
            {
                "code": v.code,
                "name": v.nom,
                "unit": v.unite,
                "aggregation_type": v.aggregation_type,
                "window_minutes": v.fenetre_min,
                "pairing": v.appariement,
                "circular": v.circulaire,
                "valid_min": v.plage_valide.min,
                "valid_max": v.plage_valide.max,
            }
            for v in ref.variables
        ],
    )

    bilans["zones"], zone_ids = _sync(
        conn,
        schema.zones,
        ["code"],
        [
            {"code": code, "name": z.nom, "kind": z.type, "perimeter": z.perimetre}
            for code, z in ref.zones.items()
        ],
    )

    bilans["locations"], loc_ids = _sync(
        conn,
        schema.locations,
        ["code"],
        [
            {
                "code": s.id,
                "name": s.nom,
                "lat": s.emplacement.lat,
                "lon": s.emplacement.lon,
                "elevation_m": s.emplacement.altitude_m,
                "zone_id": zone_ids[(s.zone,)],
            }
            for s in ref.stations
        ],
    )

    bilans["stations"], sta_ids = _sync(
        conn,
        schema.stations,
        ["code"],
        [
            {
                "code": s.id,
                "location_id": loc_ids[(s.id,)],
                "brand": s.marque,
                "model": s.modele,
                "wmo_site_class": s.classe_omm,
                "commissioned_on": s.mise_en_service,
                "console_timezone": s.fuseau_console,
                "ntp_server": s.serveur_ntp,
                "siting_notes": s.notes_site,
            }
            for s in ref.stations
        ],
    )

    bilans["sensors"], _ = _sync(
        conn,
        schema.sensors,
        ["station_id", "variable_id"],
        [
            {
                "station_id": sta_ids[(s.id,)],
                "variable_id": var_ids[(var,)],
                "accuracy": c.precision,
                "height_m": c.hauteur_m,
                "shelter": c.abri,
                "note": c.note,
            }
            for s in ref.stations
            for var, c in s.capteurs.items()
        ],
    )

    bilans["uncertainty_floors"] = _planchers(conn, ref, sta_ids, var_ids)

    bilans["external_stations"], ext_ids = _sync(
        conn,
        schema.external_stations,
        ["code"],
        [
            {
                "code": v.id,
                "name": v.nom,
                "network": v.reseau,
                "network_station_id": v.identifiant,
                "lat": v.emplacement.lat,
                "lon": v.emplacement.lon,
                # NOT NULL en base : le fichier doit donner l'altitude.
                "elevation_m": _altitude(v.id, v.emplacement.altitude_m),
            }
            for v in ref.voisines
        ],
    )

    bilans["station_neighbours"], _ = _sync(
        conn,
        schema.station_neighbours,
        ["station_id", "external_station_id"],
        [
            {
                "station_id": sta_ids[(code,)],
                "external_station_id": ext_ids[(v.id,)],
                "distance_km": distance,
            }
            for v in ref.voisines
            for code, distance in v.voisine_de.items()
        ],
    )

    fournisseurs = ref.registre.fournisseurs
    bilans["providers"], prov_ids = _sync(
        conn,
        schema.providers,
        ["code"],
        [
            {
                "code": code,
                "name": f.nom,
                "base_url": str(f.url_base),
                "api_key_env": f.cle.variable_env if f.cle else None,
                "api_key_param": f.cle.parametre if f.cle else None,
                "licence_name": f.licence.nom,
                "licence_url": str(f.licence.url),
                "attribution": f.licence.attribution,
                "storage_right": f.licence.stockage,
                "redistribution_right": f.licence.redistribution,
                "run_time_source": f.source_heure_run,
                "quota": f.quota.model_dump(exclude_none=True),
                "fiche": f.fiche,
            }
            for code, f in fournisseurs.items()
        ],
    )

    sous_jacents = sorted(
        {m.modele_sous_jacent for f in fournisseurs.values() for m in f.modeles.values()} - {None},
        key=str,
    )
    bilans["models"], model_ids = _sync(
        conn, schema.models, ["code"], [{"code": c} for c in sous_jacents]
    )

    bilans["provider_models"], _ = _sync(
        conn,
        schema.provider_models,
        ["provider_id", "code"],
        [
            {
                "provider_id": prov_ids[(s.fournisseur_id,)],
                "code": s.modele_id,
                "name": s.modele.nom,
                "model_id": (
                    model_ids[(s.modele.modele_sous_jacent,)]
                    if s.modele.modele_sous_jacent
                    else None
                ),
                "runs_utc": s.modele.runs_utc,
                "max_lead_h": s.modele.echeance_max_h,
                "snapshot_every_h": s.modele.cadence_snapshot_h,
            }
            for s in ref.registre.sources()
        ],
    )
    return bilans
