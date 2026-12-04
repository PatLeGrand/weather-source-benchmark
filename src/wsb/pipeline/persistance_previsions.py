"""Persistance des prévisions : `raw_payloads` fournisseur → `forecast_runs` + `forecasts`.

Chaque payload HTTP 200 non encore traité est re-parsé hors réseau par son adaptateur,
normalisé (`previsions.normaliser`) puis inséré, run par run, en `ON CONFLICT DO NOTHING` :
rejouer ne duplique rien. L'archive brute n'est que lue.

Chaque traitement hors replay ajoute une ligne à `payload_normalisations` (succès ou échec, pour
`VERSION_NORMALISEUR`) : un payload déjà traité n'est plus re-parsé, même s'il n'a produit
aucune ligne nouvelle. `retraiter=True` ou une nouvelle version re-parse tout.

Un payload est traité dans son propre savepoint : s'il échoue (payload non conforme, blob
absent, lieu ou source hors référentiel, contrainte violée), rien de lui n'est écrit sauf
l'échec et son motif ; les autres payloads sont quand même normalisés. Un payload en échec
n'est retenté que par un retraitement. En replay (`depuis`), tout échec annule l'ensemble.
"""

import logging
import zlib
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Connection, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

import wsb.providers  # noqa: F401  # enregistre les adaptateurs
from wsb.archive import lire_blob
from wsb.pipeline import previsions
from wsb.providers.base import ProviderAdapter, RawPayload, adapter_for, missing_adapters
from wsb.registry import Registre, Source
from wsb.schema import (
    forecast_runs,
    forecasts,
    locations,
    payload_normalisations,
    provider_models,
    providers,
    raw_payloads,
)
from wsb.schema import variables as t_variables

log = logging.getLogger(__name__)

# Lignes par INSERT : reste loin de la limite de 65 535 paramètres par requête.
LIGNES_PAR_INSERT = 2000

# Erreurs d'un payload isolé ; toute autre erreur (droits, connexion) arrête le traitement.
ERREURS_PAYLOAD = (ValueError, KeyError, OSError, EOFError, zlib.error, IntegrityError)

# À changer quand un adaptateur ou `previsions.normaliser` change ce qu'un payload produit :
# tous les payloads seront re-parsés au passage suivant.
VERSION_NORMALISEUR = "previsions-1"

# Longueur maximale du motif d'échec journalisé (l'archive est sans clé, mais un message peut
# reprendre un long extrait du payload).
MOTIF_MAX = 300

# Archivée dans raw_payloads, mais pas une source de prévision.
CLIMATOLOGIE = "eccc/normales-1991-2020"
OBSERVATIONS_VOISINES = "eccc/climat-horaire"  # observations (#169), pas une prévision


@dataclass
class Bilan:
    payloads: int = 0
    runs: int = 0
    previsions: int = 0
    echecs: Counter[str] = field(default_factory=Counter)  # "source : TypeErreur" → nombre
    dernier_id: int | None = None  # dernier payload examiné, pour reprendre par lots


@dataclass(frozen=True)
class _Referentiel:
    unites: dict[str, str]
    variables: dict[str, int]
    lieux: dict[str, int]
    sources: dict[str, int]


def _referentiel(conn: Connection) -> _Referentiel:
    return _Referentiel(
        unites=dict(conn.execute(select(t_variables.c.code, t_variables.c.unit)).all()),
        variables=dict(conn.execute(select(t_variables.c.code, t_variables.c.id)).all()),
        lieux=dict(conn.execute(select(locations.c.code, locations.c.id)).all()),
        sources={
            f"{p}/{m}": ident
            for p, m, ident in conn.execute(
                select(providers.c.code, provider_models.c.code, provider_models.c.id).join(
                    provider_models, provider_models.c.provider_id == providers.c.id
                )
            )
        },
    )


def _par_paquets(lignes: Sequence[dict[str, Any]]) -> Iterator[Sequence[dict[str, Any]]]:
    for i in range(0, len(lignes), LIGNES_PAR_INSERT):
        yield lignes[i : i + LIGNES_PAR_INSERT]


def _persister(
    conn: Connection,
    row: Any,
    source: Source,
    adaptateur: ProviderAdapter,
    ref: _Referentiel,
    depuis: datetime | None,
    racine: Path | None,
) -> tuple[int, int]:
    """Insère les runs et prévisions d'un payload ; renvoie (runs, prévisions) nouveaux."""
    payload = RawPayload(
        source_id=row.source,
        location_id=row.location,
        fetched_at=row.fetched_at,
        url=row.url,
        http_status=row.http_status,
        body=lire_blob(row.blob_path, racine),
        hash_version=row.hash_version,
    )
    resultat = previsions.normaliser(adaptateur.parse(payload), source, ref.unites)
    groupes: dict[tuple[str, datetime | None], list[previsions.PrevisionNormalisee]] = {}
    for n in resultat.previsions:
        if depuis is None or n.valid_time >= depuis:
            groupes.setdefault((n.location_id, n.issued_at), []).append(n)

    pm = ref.sources[source.id]
    runs = nouvelles = 0
    for (lieu, issued_at), lot in groupes.items():
        loc = ref.lieux[lieu]
        cree = conn.execute(
            insert(forecast_runs)
            .values(
                provider_model_id=pm,
                location_id=loc,
                issued_at=issued_at,
                fetched_at=payload.fetched_at,
                payload_id=row.id,
            )
            .on_conflict_do_nothing()
            .returning(forecast_runs.c.id)
        ).scalar_one_or_none()
        if cree is None:
            cle = [
                forecast_runs.c.provider_model_id == pm,
                forecast_runs.c.location_id == loc,
                forecast_runs.c.issued_at == issued_at,  # IS NULL si inconnu
            ]
            if issued_at is None:
                cle.append(forecast_runs.c.fetched_at == payload.fetched_at)
            run_id = conn.execute(select(forecast_runs.c.id).where(*cle)).scalar_one()
        else:
            run_id = cree
            runs += 1
        lignes = [
            previsions.ligne_forecast(
                n, run_id=run_id, variable_id=ref.variables[n.variable], payload_id=row.id
            )
            for n in lot
        ]
        for paquet in _par_paquets(lignes):
            nouvelles += len(
                conn.execute(
                    insert(forecasts)
                    .values(list(paquet))
                    .on_conflict_do_nothing()
                    .returning(forecasts.c.id)
                ).all()
            )
    return runs, nouvelles


def _journaliser(
    conn: Connection,
    payload_id: int,
    *,
    runs: int = 0,
    previsions: int = 0,
    motif: str | None = None,
) -> None:
    conn.execute(
        insert(payload_normalisations).values(
            payload_id=payload_id,
            version_normaliseur=VERSION_NORMALISEUR,
            resultat="succes" if motif is None else "echec",
            nb_runs=runs,
            nb_previsions=previsions,
            motif=motif,
        )
    )


def normaliser_previsions(
    conn: Connection,
    registre: Registre,
    *,
    depuis: datetime | None = None,
    racine: Path | None = None,
    apres_id: int = 0,
    lot: int | None = None,
    retraiter: bool = False,
) -> Bilan:
    """Normalise les payloads fournisseur d'id > `apres_id`, au plus `lot`, par id croissant.

    Par défaut : seulement ceux sans ligne `payload_normalisations` pour la version courante.
    `retraiter` : aussi ceux déjà traités (après correction d'un adaptateur ou du référentiel).
    Avec `depuis` (replay, après purge par l'appelant) : tous, en ne gardant que valid_time >=
    `depuis`. L'appelant ouvre la transaction et committe.
    """
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("wsb-normalize"))))
    ref = _referentiel(conn)
    sans_adaptateur = set(missing_adapters(registre))
    sources = {s.id: s for s in registre.sources() if s.fournisseur_id not in sans_adaptateur}
    requete = select(
        raw_payloads.c.id,
        raw_payloads.c.source,
        raw_payloads.c.location,
        raw_payloads.c.fetched_at,
        raw_payloads.c.url,
        raw_payloads.c.http_status,
        raw_payloads.c.blob_path,
        raw_payloads.c.hash_version,
    ).where(
        raw_payloads.c.quarantine_reason.is_(None),
        raw_payloads.c.http_status == 200,
        raw_payloads.c.id > apres_id,
    )
    if depuis is None:
        requete = requete.where(raw_payloads.c.source.in_(sorted(sources)))
        if not retraiter:
            requete = requete.where(
                ~exists().where(
                    payload_normalisations.c.payload_id == raw_payloads.c.id,
                    payload_normalisations.c.version_normaliseur == VERSION_NORMALISEUR,
                )
            )
    else:
        # Replay : toute source de prévision archivée, pour qu'une source sortie du registre
        # ou sans adaptateur fasse échouer (KeyError) au lieu de perdre ses lignes purgées.
        requete = requete.where(
            ~raw_payloads.c.source.startswith("station:"),
            raw_payloads.c.source != CLIMATOLOGIE,
            raw_payloads.c.source != OBSERVATIONS_VOISINES,
        )
    requete = requete.order_by(raw_payloads.c.id)
    if lot is not None:
        requete = requete.limit(lot)

    bilan = Bilan()

    # Interdit toute requête accidentelle d'un adaptateur pendant le parse.
    def sans_reseau(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("La normalisation des prévisions ne doit pas accéder au réseau")

    with httpx.Client(transport=httpx.MockTransport(sans_reseau)) as client:
        adaptateurs = {sid: adapter_for(s, client) for sid, s in sources.items()}
        for row in conn.execute(requete).all():
            bilan.dernier_id = row.id
            try:
                with conn.begin_nested():
                    runs, nouvelles = _persister(
                        conn, row, sources[row.source], adaptateurs[row.source], ref, depuis, racine
                    )
                    # Replay : seules les validités >= depuis sont écrites ; ne pas marquer le
                    # payload traité, sinon un passage ordinaire n'écrirait jamais le reste.
                    if depuis is None:
                        _journaliser(conn, row.id, runs=runs, previsions=nouvelles)
            except ERREURS_PAYLOAD as e:
                if depuis is not None:
                    raise  # replay après purge : un échec perdrait des lignes, tout est annulé
                bilan.echecs[f"{row.source} : {type(e).__name__}"] += 1
                motif = f"{type(e).__name__}: {e}"[:MOTIF_MAX]
                log.warning("payload %s (%s) non normalisé : %s", row.id, row.source, motif)
                _journaliser(conn, row.id, motif=motif)
                continue
            bilan.payloads += 1
            bilan.runs += runs
            bilan.previsions += nouvelles
    return bilan
