/**
 * Lecture des décisions de sélection (/api/selections), commune au tableau de bord et à
 * l'appli météo. Aucun calcul de score ici : on lit ce que le serveur a décidé.
 * Rien de « meilleur » sans `statut == "selected"` et son IC 95 % ; un ex æquo (`tied`) peut
 * nommer sa source **en tête** (P(meilleur) ≥ 50 %, IC présent), jamais « retenue ».
 */
import type { CandidatSelection, Decision } from "./types";

const NOMS: Record<string, string> = {
  ecmwf_ifs025: "ECMWF IFS",
  gem_hrdps_continental: "GEM HRDPS",
  gfs_global: "GFS",
  icon_global: "ICON",
  gem_regional: "GEM RDPS",
  gem_global: "GEM GDPS",
};

/** Nom court d'un modèle (« ECMWF IFS ») ; à défaut, le code complet. */
export function nomLisible(source: string): string {
  const segment = source.split("/").pop() ?? source;
  return NOMS[segment] ?? source;
}

export type CandidatMae = CandidatSelection & {
  mae: number;
  mae_ic_bas: number;
  mae_ic_haut: number;
};

/** Nombre utilisable : ni nul, ni NaN, ni infini. */
export const fini = (x: number | null | undefined): x is number =>
  x != null && Number.isFinite(x);

export function avecIcMae(c: CandidatSelection | undefined): c is CandidatMae {
  return c != null && fini(c.mae) && fini(c.mae_ic_bas) && fini(c.mae_ic_haut);
}

const icEts = (c: CandidatSelection) =>
  fini(c.d_ets) && fini(c.d_ets_ic_bas) && fini(c.d_ets_ic_haut);

/**
 * Conclusion sur `c` appuyée par un IC 95 %. MAE : l'IC du MAE de `c`. Pluie (ETS) : les écarts
 * sont mesurés au premier (`premier − autre`), donc le premier n'a pas d'écart à lui-même
 * (`d_ets` nul, comme le journalise le serveur) : sa conclusion repose sur l'IC de l'écart de
 * chacune des autres sources. Une autre source s'appuie sur l'IC de son propre écart.
 */
export function avecIc(
  d: Decision,
  c: CandidatSelection | undefined,
  score: "mae" | "ets",
): boolean {
  if (c == null) return false;
  if (score === "mae") return avecIcMae(c);
  if (!fini(c.ets)) return false;
  if (c.d_ets != null) return icEts(c);
  const autres = d.candidats.filter((x) => x.source !== c.source);
  return autres.length > 0 && autres.every(icEts);
}

/** P(meilleur) minimale pour nommer la source en tête d'un ex æquo (plus probable que non). */
export const P_TETE_MIN = 0.5;

/** Plancher de la station tel que journalisé dans le motif (« plancher station 1.6 »). */
export function plancherDuMotif(motif: string | null | undefined): number | undefined {
  // Écrit en `{:.2g}` côté serveur : « 1.6 », « 22 », mais aussi « 1.2e+02 ».
  const m = /plancher station (\d+(?:\.\d+)?(?:e[+-]?\d+)?)/.exec(motif ?? "");
  return m ? Number.parseFloat(m[1]) : undefined;
}

/** Source en tête d'un ex æquo : plus grande P(meilleur), unique, ≥ `P_TETE_MIN`, avec IC. */
export function teteEgalite(
  d: Decision,
  score: "mae" | "ets",
): { source: string; p: number } | undefined {
  const notees = d.candidats.filter(
    (c) => c.p_meilleur != null && Number.isFinite(c.p_meilleur),
  ) as (CandidatSelection & { p_meilleur: number })[];
  if (!notees.length) return undefined;
  const pMax = Math.max(...notees.map((c) => c.p_meilleur));
  const tetes = notees.filter((c) => c.p_meilleur === pMax);
  if (tetes.length !== 1 || pMax < P_TETE_MIN || !avecIc(d, tetes[0], score)) return undefined;
  return { source: tetes[0].source, p: pMax };
}
