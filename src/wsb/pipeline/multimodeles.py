"""Probabilité de pluie multi-modèles, dérivée des prévisions déterministes (#223).

Aucune source ne fournit encore de probabilité de pluie stockée (#218). On en dérive une des
modèles déterministes déjà appariés, pour appliquer le Brier et le diagramme de fiabilité de
#208 aux données archivées :
- **membre = modèle numérique** (`models`, via `provider_models.model_id`) : deux fournisseurs
  qui servent le même modèle ne comptent qu'une fois. Les sources sans modèle identifié
  (mélanges propriétaires) ne sont pas des membres ;
- par `(station, lead_bin, valid_time)` et par modèle, le **run le plus récent**, toutes
  sources de ce modèle confondues (à `issued_at` égal : la source de plus petit code) ;
- `p = part des modèles dont le cumul prévu >= seuil` (seuil inclusif, comme #125) ;
- un modèle n'est membre que s'il couvre au moins `COUVERTURE_MIN` des heures de la
  `(station, lead_bin)` : un modèle ajouté en fin de fenêtre n'écarte pas les autres heures ;
- seulement les heures où **tous** les membres de la `(station, lead_bin)` sont présents :
  même système de prévision à chaque heure ; les heures écartées sont comptées ;
- sous `MODELES_MIN` membres, aucune probabilité : la `(station, lead_bin)` est signalée.

Limite : un modèle à pas de 3 h (GEM global, ECMWF, GFS au-delà de 120 h) a son cumul réparti
uniformément sur chaque heure à l'appariement. Il vote donc moins souvent « pluie » aux petits
seuils horaires qu'un modèle à pas de 1 h : `p` est biaisée vers le bas pour ces seuils.

C'est une source dérivée par nous, pas une probabilité de fournisseur : `p` va par paliers
de `1 / m`. Un seul système probabiliste : aucun classement. Calcul déterministe, sans LLM,
tout en UTC, sans migration ni nouvelle collecte.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection

from wsb.pipeline import bootstrap as bs
from wsb.pipeline import precipitations as pr
from wsb.schema import LEAD_BINS, forecast_runs, models, provider_models

SOURCE = "multi-modeles"
MODELES_MIN = 3
COUVERTURE_MIN = 0.5  # part des heures de la (station, lead_bin) qu'un membre doit couvrir


@dataclass(frozen=True)
class LigneModele:
    """Paire de cumul horaire d'une source dont le modèle numérique est identifié."""

    station: str
    source: str
    modele: str
    lead_bin: str
    valid_time: datetime
    issued_at: datetime
    prevision: float
    observation: float


@dataclass(frozen=True)
class Ensemble:
    """Membres d'une `(station, lead_bin)` ; `retenu = False` sous `MODELES_MIN` modèles."""

    station: str
    lead_bin: str
    modeles: tuple[str, ...]
    heures_retenues: int
    heures_ecartees: int
    couverture_insuffisante: tuple[str, ...] = ()  # modèles sous COUVERTURE_MIN, non membres

    @property
    def retenu(self) -> bool:
        return len(self.modeles) >= MODELES_MIN


def charger_lignes_modeles(conn: Connection, debut: datetime, fin: datetime) -> list[LigneModele]:
    """Paires QC-valides des sources à modèle numérique identifié et heure de run connue."""
    requete = (
        pr.requete_paires(debut, fin)
        .join(models, models.c.id == provider_models.c.model_id)
        .add_columns(models.c.code.label("modele"), forecast_runs.c.issued_at)
        .where(forecast_runs.c.issued_at.is_not(None))
    )
    return [
        LigneModele(
            str(r.station),
            f"{r.provider}/{r.provider_model}",
            str(r.modele),
            str(r.lead_bin),
            r.valid_time,
            r.issued_at,
            float(r.prevision),
            float(r.observation),
        )
        for r in conn.execute(requete).all()
    ]


def probabilites(
    lignes: Sequence[LigneModele], seuils: Sequence[float] = pr.SEUILS_MM
) -> tuple[list[pr.LigneProba], list[Ensemble]]:
    """Probabilités multi-modèles par `(station, lead_bin, valid_time, seuil)` et membres."""
    for li in lignes:
        if li.valid_time.tzinfo is None or li.issued_at.tzinfo is None:
            raise ValueError("valid_time et issued_at doivent être horodatés avec fuseau (UTC)")
        if not (math.isfinite(li.prevision) and math.isfinite(li.observation)):
            raise ValueError(f"valeur non finie : {li}")

    # Run le plus récent de chaque modèle à chaque heure (à égalité : plus petit code source).
    derniers: dict[tuple[str, str, datetime, str], LigneModele] = {}
    for li in lignes:
        cle = (li.station, li.lead_bin, li.valid_time, li.modele)
        actuel = derniers.get(cle)
        if (
            actuel is None
            or li.issued_at > actuel.issued_at
            or (li.issued_at == actuel.issued_at and li.source < actuel.source)
        ):
            derniers[cle] = li

    presence: dict[tuple[str, str], dict[str, int]] = {}
    heures: dict[tuple[str, str, datetime], list[LigneModele]] = {}
    for (sta, lbin, t, mod), li in derniers.items():
        compte = presence.setdefault((sta, lbin), {})
        compte[mod] = compte.get(mod, 0) + 1
        heures.setdefault((sta, lbin, t), []).append(li)

    # Membre = modèle présent sur au moins COUVERTURE_MIN des heures de la (station, lead_bin) :
    # un modèle ajouté en fin de fenêtre, ou souvent absent, n'écarte pas les autres heures.
    total: dict[tuple[str, str], int] = {}
    for sta, lbin, _ in heures:
        total[(sta, lbin)] = total.get((sta, lbin), 0) + 1
    modeles: dict[tuple[str, str], set[str]] = {
        g: {mod for mod, n in compte.items() if n >= COUVERTURE_MIN * total[g]}
        for g, compte in presence.items()
    }

    sortie: list[pr.LigneProba] = []
    retenues: dict[tuple[str, str], int] = {}
    ecartees: dict[tuple[str, str], int] = {}
    for (sta, lbin, t), presents in sorted(heures.items()):
        groupe = (sta, lbin)
        m = len(modeles[groupe])
        membres = [li for li in presents if li.modele in modeles[groupe]]
        if m < MODELES_MIN or len(membres) < m:
            ecartees[groupe] = ecartees.get(groupe, 0) + 1
            continue
        observees = {li.observation for li in membres}
        if len(observees) != 1:
            raise ValueError(f"observations différentes à {sta} {t.isoformat()} : {observees}")
        (obs,) = observees
        retenues[groupe] = retenues.get(groupe, 0) + 1
        for s in seuils:
            p = sum(li.prevision >= s for li in membres) / m
            sortie.append(pr.LigneProba(sta, SOURCE, lbin, t, s, p, obs))

    rang = {b: i for i, b in enumerate(LEAD_BINS)}
    ensembles = [
        Ensemble(
            sta,
            lbin,
            tuple(sorted(modeles[(sta, lbin)])),
            retenues.get((sta, lbin), 0),
            ecartees.get((sta, lbin), 0),
            tuple(sorted(set(presence[(sta, lbin)]) - modeles[(sta, lbin)])),
        )
        for sta, lbin in sorted(modeles, key=lambda k: (k[0], rang.get(k[1], len(rang)), k[1]))
    ]
    return sortie, ensembles


def _fmt_ic(i: bs.Intervalle, decimales: int = 4) -> str:
    return f"[{i.bas:.{decimales}f}, {i.haut:.{decimales}f}]"


def formater(
    cellules: Sequence[pr.CelluleBrier],
    exclusions: Sequence[pr.Exclusion],
    ensembles: Sequence[Ensemble],
    debut: datetime,
    fin: datetime,
    comparaisons: Sequence[pr.ComparaisonBrier] = (),
) -> str:
    """Rapport texte : Brier et BSS avec IC, membres, fiabilité, comparaisons appariées et
    sources exclues.

    Caractères cp1252 seulement : la sortie redirigée sous Windows ne doit pas échouer.
    """
    fmt = "%Y-%m-%d %H:%MZ"
    sortie = [
        f"Brier de la pluie — probabilité multi-modèles (part des modèles >= seuil), "
        f"fenêtre {debut:{fmt}} -> {fin:{fmt}} (UTC)",
        "Brier et BSS par source : aucun classement (voir les comparaisons appariées). "
        "BSS contre la fréquence observée de l'échantillon, masqué sans son IC.",
        "",
        "Membres (un modèle numérique = un membre, run le plus récent) :",
    ]
    if not ensembles:
        sortie.append("  aucune source à modèle identifié et run connu sur la période")
    for e in ensembles:
        etat = "" if e.retenu else f"  — non retenu (moins de {MODELES_MIN} modèles)"
        partiels = (
            f" ; non membres (couverture < {COUVERTURE_MIN:.0%}) : "
            f"{', '.join(e.couverture_insuffisante)}"
            if e.couverture_insuffisante
            else ""
        )
        sortie.append(
            f"  {e.station} {e.lead_bin} : {len(e.modeles)} modèles ({', '.join(e.modeles)}), "
            f"{e.heures_retenues} h retenues, {e.heures_ecartees} h écartées "
            f"(modèle manquant){partiels}{etat}"
        )

    sortie.append("")
    if not cellules:
        sortie.append("Aucune heure avec tous les modèles : aucun score.")
    else:
        entetes = ("station", "lead_bin", "seuil mm", "N", "fréq. obs.", "Brier", "IC 95 %", "BSS")
        corps = [
            (
                c.station,
                c.lead_bin,
                f"{c.seuil:g}",
                str(c.score.n),
                f"{c.score.frequence_observee:.3f}",
                f"{c.score.brier:.4f}",
                _fmt_ic(c.score.ic_brier) if c.score.ic_brier else "insufficient_data",
                # Pas de BSS sans son IC : biaisé et instable quand la pluie est rare (#233).
                "n/d"
                if c.score.bss is None or c.score.ic_bss is None
                else f"{c.score.bss:.3f} {_fmt_ic(c.score.ic_bss, 3)}",
            )
            for c in cellules
        ]
        largeurs = [max(len(r[i]) for r in (entetes, *corps)) for i in range(len(entetes))]

        def ligne(cols: Sequence[str]) -> str:
            return "  ".join(
                v.rjust(w) if i >= 2 else v.ljust(w)
                for i, (v, w) in enumerate(zip(cols, largeurs, strict=True))
            ).rstrip()

        sortie += [ligne(entetes), ligne(["-" * w for w in largeurs])]
        sortie += [ligne(r) for r in corps]
        sortie += [
            "",
            "Fiabilité (classe de p : p moyenne annoncée -> fréquence observée, effectif) :",
        ]
        for c in cellules:
            classes = [
                f"{k.centre:.1f}: {k.p_moyenne:.2f} -> {k.frequence_observee:.2f} (n {k.n})"
                for k in c.score.fiabilite
                if k.n and k.p_moyenne is not None and k.frequence_observee is not None
            ]
            sortie.append(f"  {c.station} {c.lead_bin} {c.seuil:g} mm : " + " ; ".join(classes))
        sortie.append(
            f"IC : bootstrap circulaire par blocs, {bs.REPLICATS} réplicats ; "
            f"insufficient_data sous {bs.N_MIN} heures."
        )

    sortie += ["", "Comparaisons appariées du Brier (BS A - BS B, négatif : A meilleur) :"]
    if not comparaisons:
        sortie.append("  aucune : moins de deux sources probabilistes par cellule")
    for k in comparaisons:
        d = k.difference
        if d.d_brier is None or d.ic is None or d.p_a_meilleur is None:
            resultat = f"insufficient_data (N {d.n_a} / {d.n_b})"
        else:
            resultat = (
                f"écart {d.d_brier:+.4f} {_fmt_ic(d.ic)}, P(A meilleur) {d.p_a_meilleur:.2f}, "
                f"{d.statut}"
            )
        sortie.append(
            f"  {k.station} {k.lead_bin} {k.seuil:g} mm : {k.source_a} vs {k.source_b} : {resultat}"
        )

    motifs: dict[str, set[str]] = {}
    for x in exclusions:
        motifs.setdefault(x.motif, set()).add(x.source)
    if motifs:
        sortie += [
            "",
            "Sources exclues du Brier, aucune comptée comme p = 0 "
            "(les membres ci-dessus sont des sources déterministes) :",
        ]
        sortie += [
            f"  {motif} : {', '.join(sorted(srcs))}" for motif, srcs in sorted(motifs.items())
        ]
    return "\n".join(sortie)
