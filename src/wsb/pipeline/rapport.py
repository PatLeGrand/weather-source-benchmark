"""Rapport texte des métriques MVP (#62).

Les fournisseurs ne sont comparés que sur l'intersection exacte des échantillons : dans chaque
tranche d'échéance, une paire n'est retenue que si chaque source présente dans la tranche
dispose d'au moins une paire QC-valide à la même `(location, valid_time)`. Les métriques sont
celles du moteur #61 (`calculer_metriques`). Sans intervalle de confiance en Phase 1 : le
rapport porte un bandeau interdisant toute conclusion de classement.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, or_, select

from wsb.pipeline import appariement
from wsb.pipeline.metriques import Metriques, calculer_metriques, erreur_circulaire
from wsb.schema import (
    LEAD_BINS,
    forecast_runs,
    forecasts,
    pairs,
    provider_models,
    providers,
    variables,
)

BANDEAU = "Sans intervalle de confiance : aucune conclusion de classement"


@dataclass(frozen=True)
class Ligne:
    """Paire QC-valide : `source` = `fournisseur/modèle`, `error` = prévision - observation."""

    source: str
    lead_bin: str
    location_id: int
    valid_time: datetime
    error: float


@dataclass(frozen=True)
class LigneRapport:
    source: str
    lead_bin: str
    debut: datetime
    fin: datetime
    metriques: Metriques


def parser_duree(texte: str) -> timedelta:
    """`30d` → 30 jours, `12h` → 12 heures."""
    m = re.fullmatch(r"(\d+)([dh])", texte.strip())
    if m is None or int(m.group(1)) == 0:
        raise ValueError(f"durée invalide : {texte!r} (attendu par exemple 30d ou 12h)")
    n = int(m.group(1))
    return timedelta(days=n) if m.group(2) == "d" else timedelta(hours=n)


def resoudre_variable(conn: Connection, nom: str) -> tuple[int, str, bool]:
    """Résout un code exact, sinon un préfixe unique (`temperature` → `temperature_2m`)."""
    rows = conn.execute(
        select(variables.c.id, variables.c.code, variables.c.circular).where(
            or_(variables.c.code == nom, variables.c.code.startswith(nom + "_", autoescape=True))
        )
    ).all()
    exact = [r for r in rows if r.code == nom]
    retenues = exact or rows
    if len(retenues) != 1:
        codes = ", ".join(sorted(r.code for r in rows)) or "aucune"
        raise ValueError(f"variable {nom!r} introuvable ou ambiguë (candidates : {codes})")
    r = retenues[0]
    return int(r.id), str(r.code), bool(r.circular)


def charger_lignes(
    conn: Connection, variable_id: int, debut: datetime, fin: datetime, *, circulaire: bool
) -> list[Ligne]:
    """Paires QC-valides de la variable avec `debut <= valid_time <= fin` (bornes UTC)."""
    if debut.tzinfo is None or fin.tzinfo is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    rows = conn.execute(
        select(
            providers.c.code.label("provider"),
            provider_models.c.code.label("provider_model"),
            pairs.c.lead_bin,
            forecast_runs.c.location_id,
            pairs.c.valid_time,
            pairs.c.error,
        )
        .select_from(pairs)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(provider_models, provider_models.c.id == forecast_runs.c.provider_model_id)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .where(
            pairs.c.algorithm_version == appariement.ALGORITHME,
            pairs.c.qc_ok.is_(True),
            pairs.c.lead_bin.is_not(None),
            pairs.c.variable_id == variable_id,
            pairs.c.valid_time >= debut,
            pairs.c.valid_time <= fin,
        )
        .order_by(pairs.c.valid_time, pairs.c.forecast_id, pairs.c.observation_id)
    ).all()
    lignes = []
    for r in rows:
        source = f"{r.provider}/{r.provider_model}"
        e = float(r.error)
        if circulaire:  # normalisation défensive dans [-180°, 180°[
            e = erreur_circulaire(e, 0.0)
        lignes.append(Ligne(source, str(r.lead_bin), int(r.location_id), r.valid_time, e))
    return lignes


def intersection(lignes: Sequence[Ligne]) -> list[Ligne]:
    """Garde, par tranche, les `(location, valid_time)` couverts par toutes ses sources."""
    sources: dict[str, set[str]] = {}
    couverture: dict[tuple[str, int, datetime], set[str]] = {}
    for li in lignes:
        sources.setdefault(li.lead_bin, set()).add(li.source)
        couverture.setdefault((li.lead_bin, li.location_id, li.valid_time), set()).add(li.source)
    return [
        li
        for li in lignes
        if couverture[(li.lead_bin, li.location_id, li.valid_time)] == sources[li.lead_bin]
    ]


def construire_rapport(lignes: Sequence[Ligne]) -> list[LigneRapport]:
    """Métriques par `(source, lead_bin)` sur l'intersection des échantillons."""
    groupes: dict[tuple[str, str], list[Ligne]] = {}
    for li in intersection(lignes):
        groupes.setdefault((li.source, li.lead_bin), []).append(li)
    ordre = {b: i for i, b in enumerate(LEAD_BINS)}
    cles = sorted(groupes, key=lambda k: (ordre.get(k[1], len(ordre)), k[0]))
    return [
        LigneRapport(
            source=src,
            lead_bin=lbin,
            debut=min(li.valid_time for li in groupes[(src, lbin)]),
            fin=max(li.valid_time for li in groupes[(src, lbin)]),
            metriques=calculer_metriques([li.error for li in groupes[(src, lbin)]]),
        )
        for src, lbin in cles
    ]


def formater(lignes: Sequence[LigneRapport], variable: str, debut: datetime, fin: datetime) -> str:
    """Tableau texte précédé du bandeau obligatoire."""
    fmt = "%Y-%m-%d %H:%MZ"
    tete = [
        BANDEAU,
        f"Variable {variable} — fenêtre {debut:{fmt}} → {fin:{fmt}} (UTC), "
        "intersection des valid_time par tranche",
    ]
    if not lignes:
        return "\n".join([*tete, "Aucune paire QC-valide commune sur la période."])
    entetes = ("fournisseur/modèle", "lead_bin", "N", "MAE", "ME", "RMSE", "période (UTC)")
    corps = [
        (
            li.source,
            li.lead_bin,
            str(li.metriques.n),
            f"{li.metriques.mae:.3f}",
            f"{li.metriques.me:+.3f}",
            f"{li.metriques.rmse:.3f}",
            f"{li.debut:{fmt}} → {li.fin:{fmt}}",
        )
        for li in lignes
    ]
    largeurs = [max(len(r[i]) for r in (entetes, *corps)) for i in range(len(entetes))]
    droite = {2, 3, 4, 5}

    def ligne(cols: Sequence[str]) -> str:
        return "  ".join(
            c.rjust(w) if i in droite else c.ljust(w)
            for i, (c, w) in enumerate(zip(cols, largeurs, strict=True))
        ).rstrip()

    return "\n".join(
        [*tete, "", ligne(entetes), ligne(["-" * w for w in largeurs])] + [ligne(r) for r in corps]
    )
