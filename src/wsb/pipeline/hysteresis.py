"""Hystérésis des sélections (#201, §12.3) : pas de bascule sur un écart fragile.

La règle (#199) décide chaque période sans mémoire. L'hystérésis compare sa décision « brute »
à la dernière décision journalisée de la même cellule (variable, tranche, fenêtre) :

- la source en place est celle de la décision précédente si elle était `selected` ;
- si la règle retient une autre source (le challenger) alors que la source en place est
  encore comparable dans la cellule, la source en place est maintenue et le challenger noté
  (`challenger_id`) ;
- la bascule a lieu quand le même challenger est retenu deux périodes consécutives ;
- une décision précédente expirée (`valide_jusqu_au` dépassé) est ignorée : sans décision
  valide entre les deux, les périodes ne sont pas consécutives.

`tied` et `insufficient_data` passent tels quels : maintenir une source comme `selected` quand
la règle la dit indiscernable ou les données insuffisantes serait une conclusion de classement
que l'IC ne soutient pas. La source en place est alors perdue.

Les fenêtres (`90j`, `cumul`) sont des cellules distinctes : chacune a sa propre histoire.
Fonctions pures, sauf `appliquer_et_journaliser`. Aucun LLM.
"""

from dataclasses import replace

from sqlalchemy import Connection

from wsb.pipeline.selections import Decision, derniere_decision, journaliser

# À composer avec la version de la règle dans `algorithm_version` (le job #202 journalise
# `selection-2+hysteresis-1`) : l'historique lu doit venir du même algorithme complet.
VERSION = "hysteresis-1"
PERIODES_POUR_BASCULER = 2


def _meme_cellule(a: Decision, b: Decision) -> bool:
    return (a.variable_id, a.lead_bin, a.fenetre) == (b.variable_id, b.lead_bin, b.fenetre)


def appliquer(brute: Decision, precedente: Decision | None) -> Decision:
    """Décision à journaliser, d'après la décision brute de la règle et la précédente."""
    if brute.challenger_id is not None:
        raise ValueError("la décision brute ne porte pas de challenger")
    if precedente is None:
        return brute
    if not _meme_cellule(brute, precedente):
        raise ValueError("décision précédente d'une autre cellule")
    # Une période rejouée ne compte pas comme une seconde période : la précédente doit porter
    # sur une période antérieure (fin strictement plus tôt), pas seulement être plus ancienne.
    if precedente.period_end >= brute.period_end or precedente.decide_le >= brute.decide_le:
        raise ValueError("la décision précédente doit porter sur une période antérieure")
    # « Consécutives » au sens du calendrier : une décision expirée (job arrêté, panne) ne
    # maintient plus de source et ne confirme plus de challenger.
    if precedente.valide_jusqu_au < brute.decide_le:
        return replace(brute, motif=f"décision précédente expirée, sans hystérésis — {brute.motif}")

    en_place = precedente.provider_model_id if precedente.status == "selected" else None
    challenger = brute.provider_model_id if brute.status == "selected" else None
    if en_place is None or challenger is None or challenger == en_place:
        return brute

    candidat = next((c for c in brute.candidats if c.provider_model_id == en_place), None)
    if candidat is None or not candidat.comparable:
        return replace(
            brute,
            motif=f"source précédente {en_place} absente ou non comparable, "
            f"bascule immédiate — {brute.motif}",
        )
    if precedente.challenger_id == challenger:
        return replace(
            brute,
            motif=f"bascule de {en_place} vers {challenger} : retenue "
            f"{PERIODES_POUR_BASCULER} périodes consécutives (hystérésis) — {brute.motif}",
        )
    return replace(
        brute,
        provider_model_id=en_place,
        p_meilleur=candidat.p_meilleur,
        challenger_id=challenger,
        motif=f"hystérésis : {en_place} maintenue ; la règle retient {challenger} sur cette "
        f"période (1/{PERIODES_POUR_BASCULER}) — {brute.motif}",
    )


def appliquer_et_journaliser(conn: Connection, brute: Decision) -> int:
    """Applique l'hystérésis contre la dernière décision de la cellule, puis journalise.

    La précédente est lue avec la même `algorithm_version` : un changement d'algorithme
    repart sans historique. Une période déjà décidée est refusée (ValueError) : l'appelant
    saute la cellule plutôt que de la rejouer.
    """
    precedente = derniere_decision(
        conn,
        brute.variable_id,
        brute.lead_bin,
        brute.fenetre,
        algorithm_version=brute.algorithm_version,
    )
    return journaliser(conn, appliquer(brute, precedente))
