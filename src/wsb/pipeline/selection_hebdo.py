"""Calcul hebdomadaire des sélections (#202) : règle (#199), hystérésis (#201), journal (#200).

Pour chaque cellule (variable, tranche, fenêtre `90j` ou `cumul`) dont la P(meilleur) a été
calculée par le job quotidien (`reliability_scores`, même fin de période) :

1. les paires de la période sont rechargées comme pour `wsb report` (intersection des
   `valid_time`), avec MAE et IC 95 % bootstrap par blocs et verdicts DM HAC + BH ;
2. `selection.decider` rend `selected` / `tied` / `insufficient_data` ;
3. chaque candidat reçoit sa P(meilleur) ; s'il en manque une, la cellule passe en
   `insufficient_data` (aucun classement sans IC ni P(meilleur)) ;
4. l'hystérésis compare à la décision précédente de la cellule, puis la décision est
   journalisée (ajout seul).

Les changements de source retenue sont signalés sur Discord **avant** l'écriture : si l'envoi
échoue, rien n'est journalisé et le prochain lancement recommence (un envoi interrompu entre
deux messages peut donc être répété). Sans webhook configuré, les décisions sont journalisées
et le bilan le dit. Si la P(meilleur) de la veille manque ou est incomplète (une fenêtre
absente), la dernière période complète d'au plus `RETARD_MAX` est utilisée ; sinon le job
échoue.
Le plancher de la station est ajouté à chaque motif. Tout en UTC, aucun LLM.

La pluie (#257), exclue des P(meilleur) au MAE, est décidée sur les mêmes périodes par l'ETS
au seuil de pluie (`selection_pluie`, stations regroupées, sans hystérésis) et journalisée sous
l'algorithme `selection_pluie.ALGORITHME`, score `ets`. Son échec est isolé : les décisions au
MAE sont journalisées quand même, l'échec est signalé dans le bilan et sur Discord.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, select

from wsb import schema as s
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import (
    fiabilite,
    hysteresis,
    precipitations,
    rapport,
    selection,
    selection_pluie,
)
from wsb.pipeline.selections import Candidat, Decision, derniere_decision, journaliser

ALGORITHME = f"{selection.ALGORITHME}+{hysteresis.VERSION}"
FENETRES = s.FENETRES_FIABILITE  # 90 jours glissants et cumul, journalisés séparément
VALIDITE = timedelta(days=8)  # une semaine et une marge pour un lancement en retard
RETARD_MAX = timedelta(days=3)  # âge maximal de la dernière P(meilleur) complète utilisée

Envoi = Callable[[list[str]], None]


@dataclass(frozen=True)
class Cellule:
    variable_id: int
    lead_bin: str
    fenetre: str
    period_start: datetime
    period_end: datetime
    p_meilleur: dict[int, float | None]  # par provider_model_id, None hors statut `ok`


@dataclass(frozen=True)
class Changement:
    cellule: str
    avant: str
    apres: str


@dataclass(frozen=True)
class Bilan:
    decisions: list[Decision]
    changements: list[Changement]
    fin: datetime | None = None  # période réellement décidée (peut précéder celle demandée)
    fenetres_manquantes: tuple[str, ...] = ()
    erreur_pluie: str | None = None  # échec isolé de la sélection de la pluie (#257)


def _utc(t: datetime) -> datetime:
    return t.astimezone(UTC)


def cellules_a_decider(conn: Connection, fin: datetime) -> list[Cellule]:
    """Cellules dont la P(meilleur) existe pour la fin de période `fin`."""
    r = s.reliability_scores
    lignes = conn.execute(
        select(
            r.c.variable_id,
            r.c.lead_bin,
            r.c.fenetre,
            r.c.period_start,
            r.c.provider_model_id,
            r.c.p_meilleur,
        )
        .where(
            r.c.algorithm_version == fiabilite.ALGORITHME,
            r.c.period_end == fin,
            r.c.fenetre.in_(FENETRES),
        )
        .order_by(r.c.variable_id, r.c.lead_bin, r.c.fenetre, r.c.provider_model_id)
    ).all()
    groupes: dict[tuple[int, str, str], tuple[datetime, dict[int, float | None]]] = {}
    for li in lignes:
        _, probas = groupes.setdefault(
            (li.variable_id, li.lead_bin, li.fenetre), (_utc(li.period_start), {})
        )
        probas[li.provider_model_id] = li.p_meilleur
    return [
        Cellule(v, lb, f, debut, fin, probas) for (v, lb, f), (debut, probas) in groupes.items()
    ]


def fin_disponible(conn: Connection, fin: datetime) -> tuple[datetime, list[str]]:
    """Dernière fin de période `<= fin` (au plus `RETARD_MAX` avant) ayant une P(meilleur).

    Le job hebdomadaire peut passer avant le job quotidien (redémarrage, timers rattrapés) :
    plutôt qu'échouer et attendre une semaine, il décide sur la dernière période disponible.
    Renvoie aussi les `FENETRES` absentes de cette période, pour que le bilan les signale au
    lieu de laisser expirer leurs décisions sans bruit.
    """
    r = s.reliability_scores
    lignes = conn.execute(
        select(r.c.period_end, r.c.fenetre)
        .where(
            r.c.algorithm_version == fiabilite.ALGORITHME,
            r.c.period_end <= fin,
            r.c.period_end >= fin - RETARD_MAX,
            r.c.fenetre.in_(FENETRES),
        )
        .distinct()
    ).all()
    fenetres: dict[datetime, set[str]] = {}
    for li in lignes:
        fenetres.setdefault(_utc(li.period_end), set()).add(li.fenetre)
    if not fenetres:
        # Job quotidien en échec : échouer pour que `job_runs` et les alertes le montrent,
        # plutôt que de laisser expirer les décisions sans bruit.
        raise RuntimeError(
            f"aucune P(meilleur) entre {(fin - RETARD_MAX).isoformat()} et {fin.isoformat()} "
            "(job quotidien en échec ?)"
        )
    derniere = max(fenetres)
    return derniere, [f for f in FENETRES if f not in fenetres[derniere]]


def ids_sources(conn: Connection) -> dict[str, int]:
    """`fournisseur/modèle` (code utilisé par le rapport) → provider_models.id."""
    pm, p = s.provider_models, s.providers
    lignes = conn.execute(
        select(p.c.code.label("fournisseur"), pm.c.code.label("modele"), pm.c.id).join(
            p, p.c.id == pm.c.provider_id
        )
    ).all()
    return {f"{li.fournisseur}/{li.modele}": li.id for li in lignes}


def convertir(
    regle: selection.Decision,
    candidats: Sequence[selection.Candidat],
    cellule: Cellule,
    ids: dict[str, int],
    decide_le: datetime,
) -> Decision:
    """Décision de la règle → décision journalisable (ids, IC et P(meilleur) par candidat)."""
    convertis = []
    for c in sorted(candidats, key=lambda c: c.source):
        pm = ids[c.source]
        convertis.append(
            Candidat(
                provider_model_id=pm,
                n=c.n,
                mae=c.mae,
                mae_ci_low=c.ic_mae.bas if c.ic_mae is not None else None,
                mae_ci_high=c.ic_mae.haut if c.ic_mae is not None else None,
                p_meilleur=cellule.p_meilleur.get(pm),
            )
        )
    statut, motif = regle.statut, regle.motif
    retenue = ids[regle.retenue] if regle.retenue is not None else None
    sans_p = sorted(c.source for c in candidats if cellule.p_meilleur.get(ids[c.source]) is None)
    if statut != "insufficient_data" and sans_p:
        statut, retenue = "insufficient_data", None
        motif = f"P(meilleur) indisponible : {', '.join(sans_p)} — règle : {motif}"
    p_retenue = next((c.p_meilleur for c in convertis if c.provider_model_id == retenue), None)
    return Decision(
        variable_id=cellule.variable_id,
        lead_bin=cellule.lead_bin,
        fenetre=cellule.fenetre,
        period_start=cellule.period_start,
        period_end=cellule.period_end,
        status=statut,
        provider_model_id=retenue,
        p_meilleur=p_retenue,
        candidats=tuple(convertis),
        motif=motif,
        algorithm_version=ALGORITHME,
        decide_le=decide_le,
        valide_jusqu_au=decide_le + VALIDITE,
    )


def decisions_brutes(
    conn: Connection,
    fin: datetime,
    maintenant: datetime,
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
) -> list[Decision]:
    """Décision de la règle pour chaque cellule, avant hystérésis."""
    ids = ids_sources(conn)
    modeles = rapport.modeles_sources(conn)
    variables = {
        v.id: v.circular for v in conn.execute(select(s.variables.c.id, s.variables.c.circular))
    }
    cellules_fin = cellules_a_decider(conn, fin)
    if not cellules_fin:
        raise RuntimeError(f"aucune P(meilleur) pour la période finissant le {fin.isoformat()}")
    par_periode: dict[tuple[int, datetime], list[Cellule]] = {}
    for c in cellules_fin:
        par_periode.setdefault((c.variable_id, c.period_start), []).append(c)

    decisions = []
    for (variable_id, debut), cellules in sorted(par_periode.items()):
        en_service, exclues = rapport.exclure_arretees(
            rapport.charger_lignes(
                conn, variable_id, debut, fin, circulaire=bool(variables[variable_id])
            )
        )
        lignes = rapport.intersection(en_service)
        plancher = rapport.plancher_applicable(
            conn, variable_id, {li.location_id for li in lignes}, debut, fin
        )
        lignes_rapport = rapport.construire_rapport(lignes)
        incertitude = rapport.construire_incertitude(
            lignes, replicats=replicats, graine=graine, plancher=plancher or 0.0
        )
        for cellule in cellules:
            candidats, verdicts = selection.entrees_tranche(
                lignes_rapport, incertitude, cellule.lead_bin, modeles
            )
            regle = selection.decider(candidats, verdicts, plancher)
            # Plancher station toujours visible dans le motif journalisé (§12.2).
            note = (
                f"plancher station {plancher:.2g}"
                if plancher is not None
                else "plancher station absent"
            )
            arretees = rapport.note_arretees(exclues.get(cellule.lead_bin, {}))
            if arretees is not None:
                note += f" · {arretees}"
            regle = replace(regle, motif=f"{regle.motif} · {note}")
            decisions.append(convertir(regle, candidats, cellule, ids, maintenant))
    return decisions


def convertir_pluie(
    d: selection_pluie.DecisionPluie,
    variable_id: int,
    fenetre: str,
    debut: datetime,
    fin: datetime,
    ids: dict[str, int],
    decide_le: datetime,
) -> Decision:
    """Décision ETS de la pluie → décision journalisable (score `ets`, sans hystérésis)."""
    comparaisons = {x.autre: x for x in d.comparaisons}
    convertis = []
    for c in sorted(d.candidats, key=lambda c: c.source):
        x = comparaisons.get(c.source)
        ic = x.difference.ic if x is not None else None
        convertis.append(
            Candidat(
                provider_model_id=ids[c.source],
                n=c.n,
                mae=None,
                mae_ci_low=None,
                mae_ci_high=None,
                p_meilleur=c.p_meilleur,
                ets=c.ets,
                d_ets=x.difference.d_ets if x is not None else None,
                d_ets_ci_low=ic.bas if ic is not None else None,
                d_ets_ci_high=ic.haut if ic is not None else None,
                p_bh=x.p_bh if x is not None else None,
            )
        )
    retenue = ids[d.retenue] if d.retenue is not None else None
    p_retenue = next((c.p_meilleur for c in convertis if c.provider_model_id == retenue), None)
    return Decision(
        variable_id=variable_id,
        lead_bin=d.lead_bin,
        fenetre=fenetre,
        period_start=debut,
        period_end=fin,
        status=d.statut,
        provider_model_id=retenue,
        p_meilleur=p_retenue,
        candidats=tuple(convertis),
        motif=d.motif,
        algorithm_version=selection_pluie.ALGORITHME,
        decide_le=decide_le,
        valide_jusqu_au=decide_le + VALIDITE,
        score="ets",
        seuil=selection_pluie.SEUIL_DECISION,
    )


def decisions_pluie(
    conn: Connection,
    fin: datetime,
    maintenant: datetime,
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
) -> list[Decision]:
    """Décisions ETS de la pluie (#257) sur les mêmes périodes que les décisions au MAE.

    Une période par fenêtre, reprise des P(meilleur) de la fin `fin` (90 jours : identique pour
    toutes les variables ; cumul : la plus longue). Stations regroupées ; Benjamini-Hochberg sur
    les comparaisons d'une même fenêtre. Rien si la variable n'existe pas en base.
    """
    v = s.variables
    variable_id = conn.execute(
        select(v.c.id).where(v.c.code == precipitations.VARIABLE)
    ).scalar_one_or_none()
    if variable_id is None:
        return []
    debuts: dict[str, datetime] = {}
    for c in cellules_a_decider(conn, fin):
        debuts[c.fenetre] = min(debuts.get(c.fenetre, c.period_start), c.period_start)
    ids = ids_sources(conn)
    modeles = rapport.modeles_sources(conn)
    decisions = []
    for fenetre in FENETRES:
        if fenetre not in debuts:
            continue
        debut = debuts[fenetre]
        en_service, exclues = rapport.exclure_arretees(
            precipitations.charger_lignes(conn, debut, fin)
        )
        lignes = selection_pluie.regrouper_stations(en_service)
        for d in selection_pluie.selectionner(lignes, modeles, replicats=replicats, graine=graine):
            arretees = rapport.note_arretees(exclues.get(d.lead_bin, {}))
            if arretees is not None:
                d = replace(d, motif=f"{d.motif} · {arretees}")
            decisions.append(
                convertir_pluie(d, int(variable_id), fenetre, debut, fin, ids, maintenant)
            )
    return decisions


def _noms(conn: Connection) -> tuple[dict[int, str], dict[int, str]]:
    ids = ids_sources(conn)
    variables = {v.id: v.code for v in conn.execute(select(s.variables.c.id, s.variables.c.code))}
    return variables, {v: k for k, v in ids.items()}


def _retenue(d: Decision | None, sources: dict[int, str]) -> str:
    if d is None:
        return "aucune décision"
    if d.provider_model_id is None:
        return d.status
    return sources[d.provider_model_id]


def calculer(conn: Connection, fin: datetime, maintenant: datetime, **bootstrap: int) -> Bilan:
    """Décisions après hystérésis et changements de source retenue, sans rien écrire.

    Une cellule déjà décidée pour cette fin de période est sautée : relancer le job la même
    semaine ne fait pas avancer l'hystérésis.
    """
    variables, sources = _noms(conn)
    fin, manquantes = fin_disponible(conn, fin)
    finales, changements = [], []
    for brute in decisions_brutes(conn, fin, maintenant, **bootstrap):
        precedente = derniere_decision(
            conn, brute.variable_id, brute.lead_bin, brute.fenetre, algorithm_version=ALGORITHME
        )
        if precedente is not None and precedente.period_end >= brute.period_end:
            continue
        finale = hysteresis.appliquer(brute, precedente)
        finales.append(finale)
        if precedente is not None and precedente.provider_model_id != finale.provider_model_id:
            changements.append(
                Changement(
                    f"{variables[finale.variable_id]} {finale.lead_bin} h ({finale.fenetre})",
                    _retenue(precedente, sources),
                    _retenue(finale, sources),
                )
            )
    # Pluie (#257) : décision ETS, sans hystérésis, journalisée sous son propre algorithme.
    # Algorithme indépendant : son échec n'empêche pas de journaliser les décisions au MAE
    # (point de sauvegarde : une erreur SQL n'annule pas la transaction du job).
    try:
        with conn.begin_nested():
            pluies = decisions_pluie(conn, fin, maintenant, **bootstrap)
    except Exception as e:  # isolé, signalé dans le bilan et l'alerte
        # Message tronqué : il part sur Discord et dans `job_runs`.
        erreur = f"{type(e).__name__} : {e}".splitlines()[0][:200]
        return Bilan(finales, changements, fin, tuple(manquantes), erreur)
    for pluie in pluies:
        precedente = derniere_decision(
            conn,
            pluie.variable_id,
            pluie.lead_bin,
            pluie.fenetre,
            algorithm_version=selection_pluie.ALGORITHME,
        )
        if precedente is not None and precedente.period_end >= pluie.period_end:
            continue
        finales.append(pluie)
        if precedente is not None and precedente.provider_model_id != pluie.provider_model_id:
            changements.append(
                Changement(
                    f"{variables[pluie.variable_id]} {pluie.lead_bin} h ({pluie.fenetre}, ETS)",
                    _retenue(precedente, sources),
                    _retenue(pluie, sources),
                )
            )
    return Bilan(finales, changements, fin, tuple(manquantes))


def executer(
    conn: Connection,
    fin: datetime,
    maintenant: datetime,
    envoi: Envoi | None,
    **bootstrap: int,
) -> str:
    """Calcule, signale les changements, puis journalise. Renvoie le bilan pour `job_runs`."""
    if maintenant.utcoffset() != timedelta(0) or fin.utcoffset() != timedelta(0):
        raise ValueError("fin et maintenant doivent être en UTC")
    bilan = calculer(conn, fin, maintenant, **bootstrap)
    note = ""
    lignes = [f"🔁 Sélection {c.cellule} : {c.avant} → {c.apres}" for c in bilan.changements]
    if bilan.erreur_pluie is not None:
        lignes.append(f"⚠️ Sélection de la pluie en échec : {bilan.erreur_pluie}")
    if lignes:
        if envoi is None:
            note = " ; alerte non envoyée (webhook absent)"
        else:
            envoi(lignes)
    for d in bilan.decisions:
        journaliser(conn, d)
    fin_decidee = bilan.fin or fin
    if fin_decidee != fin:
        note += f" ; P(meilleur) du {fin.isoformat()} absente, période du {fin_decidee.isoformat()}"
    if bilan.fenetres_manquantes:
        note += f" ; fenêtres sans P(meilleur) : {', '.join(bilan.fenetres_manquantes)}"
    if bilan.erreur_pluie is not None:
        note += f" ; pluie en échec : {bilan.erreur_pluie}"
    if not bilan.decisions:
        return (
            f"aucune décision nouvelle pour la période finissant le {fin_decidee.isoformat()}"
            + note
        )
    statuts = {st: sum(d.status == st for d in bilan.decisions) for st in s.STATUTS_SELECTION}
    return (
        f"{len(bilan.decisions)} décisions ("
        + ", ".join(f"{k} {v}" for k, v in statuts.items())
        + f") ; {len(bilan.changements)} changements de source{note}"
    )


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:.0f} %"


def _ic_ets(c: Candidat) -> str:
    if c.ets is None:
        return "ETS indisponible"
    ligne = f"ETS = {c.ets:.3f}  P(meilleur) = {_pct(c.p_meilleur)}  N = {c.n}"
    if c.d_ets is not None and c.d_ets_ci_low is not None and c.d_ets_ci_high is not None:
        p_bh = "—" if c.p_bh is None else f"{c.p_bh:.3g}"
        ligne += (
            f"  ΔETS au premier {c.d_ets:+.3f} "
            f"IC95 % [{c.d_ets_ci_low:+.3f} ; {c.d_ets_ci_high:+.3f}]  p BH = {p_bh}"
        )
    return ligne


def _ic(c: Candidat) -> str:
    if c.ets is not None or c.d_ets is not None:
        return _ic_ets(c)
    if c.mae is None:
        return "MAE indisponible"
    ic = (
        f"IC95 % [{c.mae_ci_low:.2f} ; {c.mae_ci_high:.2f}]"
        if c.mae_ci_low is not None
        else "sans IC"
    )
    return f"MAE = {c.mae:.2f}  {ic}  P(meilleur) = {_pct(c.p_meilleur)}  N = {c.n}"


def formater_decisions(
    decisions: Sequence[Decision],
    variable: str,
    sources: dict[int, str],
    maintenant: datetime | None = None,
) -> str:
    """Bloc texte des décisions courantes (format §12.2), une par tranche et fenêtre."""
    instant = maintenant or datetime.now(UTC)
    if not decisions:
        return f"\nDécisions de sélection — {variable} : aucune décision journalisée."
    blocs = [f"\nDécisions de sélection — {variable}"]
    for d in decisions:
        tete = f"  {d.lead_bin} h, fenêtre {d.fenetre} : "
        if d.status == "selected":
            assert d.provider_model_id is not None
            tete += f"retenue {sources[d.provider_model_id]}"
        elif d.status == "tied":
            tete += "ex æquo, aucune source ne se distingue"
        else:
            tete += "données insuffisantes"
        if d.score == "ets":
            tete += f" (ETS, pluie >= {d.seuil:g} mm)"
            ordre = sorted(d.candidats, key=lambda c: (c.ets is None, -(c.ets or 0.0)))
        else:
            ordre = sorted(d.candidats, key=lambda c: (c.mae is None, c.mae or 0.0))
        lignes = [tete]
        for c in ordre:
            marque = "*" if c.provider_model_id == d.provider_model_id else "-"
            lignes.append(f"    {marque} {sources[c.provider_model_id]} : {_ic(c)}")
        lignes.append(
            f"    Période {d.period_start:%Y-%m-%d} → {d.period_end:%Y-%m-%d} UTC · "
            f"décidé le {d.decide_le:%Y-%m-%d %H:%M} UTC"
            + (" · EXPIRÉE" if d.valide_jusqu_au < instant else "")
        )
        if d.challenger_id is not None:
            lignes.append(f"    Hystérésis : challenger {sources[d.challenger_id]} (1 période)")
        lignes.append(f"    Motif : {d.motif}")
        blocs.append("\n".join(lignes))
    if all(d.score == "ets" for d in decisions):
        blocs.append(
            f"  P(meilleur) et ΔETS : bootstrap par blocs, {bs.REPLICATS} tirages ; "
            "ETS plus grand = meilleur, stations regroupées."
        )
    else:
        blocs.append(
            f"  P(meilleur) : bootstrap par blocs, {bs.REPLICATS} tirages. "
            "Les écarts sous le plancher d'incertitude de la station ne sont pas concluants."
        )
    return "\n".join(blocs)


def journal_noms(conn: Connection) -> dict[int, str]:
    """provider_models.id → `fournisseur/modèle`, pour l'affichage."""
    return _noms(conn)[1]
