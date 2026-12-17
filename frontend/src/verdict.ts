/**
 * Verdict du tableau de bord : pour une tranche d'échéance, la décision de sélection de chaque
 * variable (fenêtre 90 jours), prête à dessiner. Lecture seule des décisions du serveur :
 * aucun score n'est recalculé ici, et rien n'est déclaré « meilleur » sans son IC 95 %.
 */
import { LEAD_BINS } from "./data";
import { variableLabel } from "./meteo/labels";
import { avecIc, fini, nomLisible, plancherDuMotif, teteEgalite } from "./selection";
import type { Decision, Selections, Variable } from "./types";

/** Fenêtre du verdict : celle de l'appli météo et de la sélection affichée. */
export const FENETRE_VERDICT = "90j";

/** Un intervalle à dessiner : MAE de la source (pluie : écart d'ETS au premier). */
export interface Barre {
  source: string;
  nom: string;
  /** MAE, ou écart d'ETS « premier − source » pour la pluie. */
  centre: number;
  /** Bornes de l'IC 95 % ; `null` : pas d'IC, aucune conclusion possible. */
  bas: number | null;
  haut: number | null;
  /** ETS de la source (pluie seulement), pour le libellé. */
  ets?: number;
  /** Pluie : la source de tête, référence des écarts (écart 0, sans IC propre). */
  reference?: boolean;
  /** Source retenue (`selected`) ou en tête d'un ex æquo. */
  enAvant: boolean;
}

export interface Echelle {
  min: number;
  max: number;
}

interface VerdictBase {
  variable: string;
  libelle: string;
  unite: string;
  score: "mae" | "ets";
  seuil: number | null;
  motif: string;
  expiree: boolean;
  valideJusquAu: string;
  barres: Barre[];
  echelle: Echelle;
}

export type Verdict =
  | (VerdictBase & { statut: "selected"; source: string; p: number })
  | (VerdictBase & {
      statut: "tied";
      /** Source en tête (P ≥ 50 %, IC présent), jamais « retenue ». */
      tete?: { source: string; p: number };
      plancher?: number;
    });

export interface NonEvalue {
  variable: string;
  libelle: string;
  /** Motif du serveur, ou raison côté affichage. */
  motif: string;
}

export interface VerdictTranche {
  leadBin: string;
  verdicts: Verdict[];
  nonEvalues: NonEvalue[];
}

/** Tranches pour lesquelles au moins une décision 90 jours existe, dans l'ordre des échéances. */
export function tranchesDisponibles(selections: Selections | undefined): string[] {
  const presentes = new Set(
    (selections?.decisions ?? [])
      .filter((d) => d.fenetre === FENETRE_VERDICT)
      .map((d) => d.lead_bin),
  );
  return LEAD_BINS.filter((b) => presentes.has(b));
}

type Nommer = (source: string) => string;

function barres(
  d: Decision,
  score: "mae" | "ets",
  enAvant: string | undefined,
  nom: Nommer,
): Barre[] {
  if (score === "ets") {
    // Écart « premier − source » ; la source de tête (`d_ets` nul) est la référence, à 0.
    return d.candidats
      // Un écart non fini (NaN) ne peut être placé : la source est omise des barres.
      .filter((c) => fini(c.ets) && (c.d_ets == null || fini(c.d_ets)))
      .map((c) => {
        const reference = c.d_ets == null;
        const ic = !reference && fini(c.d_ets_ic_bas) && fini(c.d_ets_ic_haut);
        return {
          source: c.source,
          nom: nom(c.source),
          centre: reference ? 0 : (c.d_ets as number),
          bas: ic ? (c.d_ets_ic_bas as number) : null,
          haut: ic ? (c.d_ets_ic_haut as number) : null,
          ets: c.ets as number,
          enAvant: c.source === enAvant,
          ...(reference ? { reference } : {}),
        };
      })
      .sort((a, b) => a.centre - b.centre);
  }
  return d.candidats
    .filter((c) => fini(c.mae))
    .map((c) => {
      const ic = fini(c.mae_ic_bas) && fini(c.mae_ic_haut);
      return {
        source: c.source,
        nom: nom(c.source),
        centre: c.mae as number,
        bas: ic ? (c.mae_ic_bas as number) : null,
        haut: ic ? (c.mae_ic_haut as number) : null,
        enAvant: c.source === enAvant,
      };
    })
    .sort((a, b) => a.centre - b.centre);
}

/**
 * Échelle commune aux barres d'une variable, ajustée aux intervalles (comme un « forest plot ») :
 * ce qui compte est le chevauchement des IC, et les bornes sont affichées sous le graphique.
 * MAE : jamais sous 0 (une erreur est positive). Pluie : englobe 0, la ligne « aucun écart ».
 */
export function echelle(b: Barre[], score: "mae" | "ets"): Echelle {
  const bords = b.flatMap((x) => [x.bas ?? x.centre, x.haut ?? x.centre, x.centre]).filter(fini);
  if (!bords.length) return { min: 0, max: 1 };
  const lo = score === "ets" ? Math.min(0, ...bords) : Math.min(...bords);
  const hi = score === "ets" ? Math.max(0, ...bords) : Math.max(...bords);
  const marge = (hi - lo || Math.abs(hi) || 1) * 0.08;
  const min = score === "ets" ? lo - marge : Math.max(0, lo - marge);
  // MAE négative (donnée aberrante) : l'échelle reste d'étendue positive.
  return { min, max: hi + marge > min ? hi + marge : min + 1 };
}

function verdict(d: Decision, libelle: string, unite: string, nom: Nommer): Verdict | NonEvalue {
  const score = d.score === "ets" ? "ets" : "mae";
  const base = {
    variable: d.variable,
    libelle,
    unite,
    score,
    seuil: d.seuil ?? null,
    motif: d.motif,
    expiree: d.expiree,
    valideJusquAu: d.valide_jusqu_au,
  } as const;
  if (d.statut === "selected") {
    const retenu = d.candidats.find((c) => c.source === d.source);
    const p = d.p_meilleur;
    // Retenue sans IC ou sans P(meilleur) : pas de conclusion affichée.
    if (!d.source || p == null || !Number.isFinite(p) || !avecIc(d, retenu, score))
      return { variable: d.variable, libelle, motif: "source retenue sans IC 95 %" };
    const b = barres(d, score, d.source, nom);
    return { ...base, statut: "selected", source: d.source, p, barres: b, echelle: echelle(b, score) };
  }
  if (d.statut === "tied") {
    const tete = teteEgalite(d, score);
    const b = barres(d, score, tete?.source, nom);
    return {
      ...base,
      statut: "tied",
      tete,
      plancher: plancherDuMotif(d.motif),
      barres: b,
      echelle: echelle(b, score),
    };
  }
  return { variable: d.variable, libelle, motif: d.motif };
}

/**
 * Verdict d'une tranche : une entrée par variable évaluée (au moins une décision 90 jours,
 * toutes tranches confondues ; une variable jamais évaluée, comme la pression non mesurée par
 * la station, n'apparaît pas). Sans décision ou en données insuffisantes pour cette tranche →
 * `nonEvalues`, regroupées plutôt qu'une carte vide chacune. Ordre : celui de /api/variables.
 */
export function verdictTranche(
  selections: Selections | undefined,
  variables: Variable[] | undefined,
  leadBin: string,
  /** Nom affiché d'une source ; par défaut le nom court du modèle. */
  nom: Nommer = nomLisible,
): VerdictTranche {
  const toutes = (selections?.decisions ?? []).filter((d) => d.fenetre === FENETRE_VERDICT);
  const decisions = toutes.filter((d) => d.lead_bin === leadBin);
  const evaluees = new Set(toutes.map((d) => d.variable));
  const connues = variables ?? [];
  const codes = [
    ...connues.map((v) => v.code).filter((c) => evaluees.has(c)),
    ...[...evaluees].filter((c) => !connues.some((v) => v.code === c)),
  ];
  const verdicts: Verdict[] = [];
  const nonEvalues: NonEvalue[] = [];
  for (const code of new Set(codes)) {
    const v = connues.find((x) => x.code === code);
    const libelle = v?.nom ?? variableLabel(code);
    const d = decisions.find((x) => x.variable === code);
    if (!d) {
      nonEvalues.push({ variable: code, libelle, motif: "aucune décision pour cette tranche" });
      continue;
    }
    const r = verdict(d, libelle, v?.unite ?? "", nom);
    if ("statut" in r) verdicts.push(r);
    else nonEvalues.push(r);
  }
  return { leadBin, verdicts, nonEvalues };
}

/** Position 0–100 % d'une valeur sur l'échelle, bornée. */
export function position(x: number, e: Echelle): number {
  if (!fini(x) || !fini(e.min) || !fini(e.max)) return 0;
  const t = (x - e.min) / (e.max - e.min || 1);
  return Math.min(100, Math.max(0, t * 100));
}
