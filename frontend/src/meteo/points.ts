/**
 * Logique pure de l'appli météo « Points » (portage des `*Mapping.kt` de l'app Android).
 * Données en UTC, affichage en `America/Toronto`. Aucune valeur inventée : absente → « – ».
 * Rien de « meilleur » ni de source retenue sans `statut == "selected"` et son IC 95 %.
 * Ex æquo (`tied`) : la source **en tête** et sa P(meilleur) sont montrées si elle a son IC 95 %
 * et P ≥ 50 %, avec le plancher de la station : en tête, jamais « retenue ».
 */
import type {
  CandidatSelection,
  Decision,
  Meteo,
  Observations,
  PointMeteo,
  Selections,
  VariableMeteo,
} from "../types";

export const ZONE = "America/Toronto";
export const TRANCHE = "0-6";
export const TIRET = "–";
/**
 * Les observations sont des valeurs horaires normalisées à hh:40 UTC : le dernier point a
 * normalement jusqu'à ~1 h 45 de retard. Au-delà de 2 h, la station est jugée hors ligne.
 */
const SEUIL_STATION_EN_LIGNE_MIN = 120;

const NOMS: Record<string, string> = {
  ecmwf_ifs025: "ECMWF IFS",
  gem_hrdps_continental: "GEM HRDPS",
  gfs_global: "GFS",
  icon_global: "ICON",
  gem_regional: "GEM RDPS",
  gem_global: "GEM GDPS",
};

export function nomLisible(source: string): string {
  const segment = source.split("/").pop() ?? source;
  return NOMS[segment] ?? source;
}

/** Disque SVG en un seul sous-chemin (motif des maquettes). */
export function dot(x: number, y: number, r: number): string {
  return `M${(x - r).toFixed(1)} ${y.toFixed(1)}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`;
}

/** Nombre à la française, signe « - » (présent dans Doto), sans « -0 ». */
export function fmtNombre(v: number, decimales = 1): string {
  const f = 10 ** decimales;
  const arrondi = Math.round(Math.abs(v) * f) / f;
  if (arrondi === 0) return "0";
  return (v < 0 ? "-" : "") + String(arrondi).replace(".", ",");
}

export function fmtEntier(v: number | null | undefined): string {
  return v == null || !Number.isFinite(v) ? TIRET : fmtNombre(v, 0);
}

export function fmtPourcent(p: number): string {
  return `${Math.round(p * 100)}`;
}

const fmtHeureNum = new Intl.DateTimeFormat("fr-CA", {
  timeZone: ZONE,
  hour: "numeric",
  hourCycle: "h23",
});
const fmtDate = new Intl.DateTimeFormat("fr-CA", {
  timeZone: ZONE,
  weekday: "short",
  day: "numeric",
  month: "short",
});
const fmtJourSemaine = new Intl.DateTimeFormat("fr-CA", {
  timeZone: ZONE,
  weekday: "short",
});
const fmtCle = new Intl.DateTimeFormat("en-CA", {
  timeZone: ZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const fmtMois = new Intl.DateTimeFormat("fr-CA", { timeZone: ZONE, month: "short" });

export function heureLocale(iso: string | Date): number {
  return Number.parseInt(fmtHeureNum.format(new Date(iso)), 10) % 24;
}
export function libelleHeure(iso: string): string {
  return `${heureLocale(iso)}\u00a0h`;
}
export function dateCourte(iso: string | Date): string {
  return fmtDate.format(new Date(iso));
}
/** Date locale AAAA-MM-JJ dans le fuseau d'affichage. */
export function cleJour(iso: string | Date): string {
  return fmtCle.format(new Date(iso));
}

export function serie(meteo: Meteo | undefined, variable: string): VariableMeteo | undefined {
  return meteo?.variables.find((v) => v.variable === variable);
}

/** Premier point dont `t` ≥ heure pleine courante. */
export function pointCourant(points: PointMeteo[], maintenant: Date): PointMeteo | undefined {
  const heurePleine = Math.floor(maintenant.getTime() / 3_600_000) * 3_600_000;
  return [...points]
    .sort((a, b) => Date.parse(a.t) - Date.parse(b.t))
    .find((p) => Date.parse(p.t) >= heurePleine);
}

export type Fiabilite = "pleine" | "demi" | "vide";
export function fiabilite(point: PointMeteo | undefined): Fiabilite {
  if (!point || point.statut == null || point.statut === "insufficient_data") return "vide";
  if (point.mode === "source_retenue") return "pleine";
  if (point.mode?.startsWith("mediane_")) return "demi";
  return "vide";
}
export const MOTS_FIABILITE: Record<Fiabilite, string> = {
  pleine: "source retenue",
  demi: "médiane des sources",
  vide: "pas encore évaluée",
};

export type Condition = "neige" | "pluie" | "soleil" | "nuit";
export function condition(precipMm: number, tempC: number, estJour: boolean): Condition {
  if (precipMm > 0.1 && tempC <= 0) return "neige";
  if (precipMm > 0.1) return "pluie";
  return estJour ? "soleil" : "nuit";
}
export const LIBELLE_CONDITION: Record<Condition, string> = {
  neige: "Neige",
  pluie: "Pluie",
  soleil: "Temps sec",
  nuit: "Nuit sèche",
};
export const HALO: Record<Condition, string | null> = {
  neige: "#5FB2FF",
  pluie: "#2FC1A8",
  soleil: "#E0315A",
  nuit: null,
};

export function fenetreJours(fenetre: string | undefined | null): number {
  const n = Number.parseInt(fenetre ?? "", 10);
  return Number.isFinite(n) && n > 0 ? n : 90;
}

export interface Explication {
  statut: "selected" | "tied" | "insufficient_data";
  source?: string;
  p?: number;
  mae?: number;
  icBas?: number;
  icHaut?: number;
  egalite: string[];
  jours: number;
}

function avecIcMae(c: CandidatSelection | undefined): c is CandidatSelection & {
  mae: number;
  mae_ic_bas: number;
  mae_ic_haut: number;
} {
  return c != null && c.mae != null && c.mae_ic_bas != null && c.mae_ic_haut != null;
}

/** Explication de la fiche « Pourquoi ? » (portage de `construireExplication`). */
export function explication(point: PointMeteo | undefined, decision: Decision | undefined): Explication {
  const jours = fenetreJours(decision?.fenetre);
  const insuffisant: Explication = { statut: "insufficient_data", egalite: [], jours };
  const uniques = (s: string[]) => [...new Set(s.filter((x) => x.trim() !== ""))];
  if (point?.mode === "mediane_toutes") return insuffisant;
  if (point?.mode === "mediane_indiscernables")
    return { statut: "tied", egalite: uniques(point.sources), jours };
  if (!decision) return insuffisant;
  if (decision.statut === "selected") {
    const source = decision.source || undefined;
    const p = decision.p_meilleur;
    const c = decision.candidats.find((x) => x.source === source);
    if (source && p != null && Number.isFinite(p) && avecIcMae(c))
      return {
        statut: "selected",
        source,
        p,
        mae: c.mae,
        icBas: c.mae_ic_bas,
        icHaut: c.mae_ic_haut,
        egalite: [],
        jours,
      };
    return insuffisant;
  }
  if (decision.statut === "tied")
    return { statut: "tied", egalite: uniques(point?.sources ?? []), jours };
  return insuffisant;
}

export interface EtatStation {
  enLigne: boolean;
  minutes: number | null;
  mesure: number | null;
  mesureLe: string | null;
}
export function etatStation(obs: Observations | undefined, maintenant: Date): EtatStation {
  const valides = (obs?.points ?? []).filter((p) => p.valide && p.v != null);
  const dernier = valides.sort((a, b) => Date.parse(a.t) - Date.parse(b.t)).at(-1);
  if (!dernier) return { enLigne: false, minutes: null, mesure: null, mesureLe: null };
  const minutes = Math.max(0, Math.floor((maintenant.getTime() - Date.parse(dernier.t)) / 60_000));
  return {
    enLigne: minutes <= SEUIL_STATION_EN_LIGNE_MIN,
    minutes,
    mesure: dernier.v,
    mesureLe: dernier.t,
  };
}
export function texteFraicheur(s: EtatStation): string {
  if (s.minutes == null) return "Station hors ligne, prévision seule";
  const m = s.minutes;
  const duree = m < 60 ? `${m}\u00a0min` : `${Math.floor(m / 60)}\u00a0h`;
  if (s.enLigne) return m < 1 ? "Station à l'instant" : `Station il y a ${duree}`;
  return `Station hors ligne depuis ${duree}, prévision seule`;
}

/** Créneau de l'arc des heures de l'écran Ici. */
export interface Creneau {
  t: string;
  estMaintenant: boolean;
  temp?: PointMeteo;
  precip?: PointMeteo;
  humidite?: PointMeteo;
  vent?: PointMeteo;
  condition: Condition | null;
  valeurs: number[];
  explication: Explication;
}
const DECALAGES_H = [0, 2, 4, 6, 8];

export function creneaux(meteo: Meteo | undefined, maintenant: Date): Creneau[] {
  const sTemp = serie(meteo, "temperature_2m");
  const parT = (variable: string) =>
    new Map((serie(meteo, variable)?.points ?? []).map((p) => [Date.parse(p.t), p]));
  const temp = parT("temperature_2m");
  const precip = parT("precipitation_1h");
  const hum = parT("relative_humidity_2m");
  const vent = parT("wind_speed_10m");
  const heurePleine = Math.floor(maintenant.getTime() / 3_600_000) * 3_600_000;
  const base =
    pointCourant(sTemp?.points ?? [], maintenant) ??
    pointCourant(serie(meteo, "wind_speed_10m")?.points ?? [], maintenant);
  const t0 = base ? Date.parse(base.t) : heurePleine;
  const liste = DECALAGES_H.map((d) => t0 + d * 3_600_000).filter((t, i) => i === 0 || temp.has(t));
  return liste.map((t) => {
    const pt = temp.get(t);
    const pp = precip.get(t);
    const iso = new Date(t).toISOString();
    const h = heureLocale(iso);
    return {
      t: iso,
      estMaintenant: Math.floor(t / 3_600_000) * 3_600_000 === heurePleine,
      temp: pt,
      precip: pp,
      humidite: hum.get(t),
      vent: vent.get(t),
      condition: pt && pp ? condition(pp.v, pt.v, h >= 6 && h <= 19) : null,
      valeurs: (pt?.valeurs ?? []).map((x) => x.v).filter((v) => Number.isFinite(v)),
      explication: explication(pt, pt ? sTemp?.decisions[pt.lead_bin] : undefined),
    };
  });
}

export interface Jour {
  cle: string;
  jourSemaine: string;
  numero: number;
  estAujourdhui: boolean;
  min: number;
  max: number;
  minSources: number;
  maxSources: number;
  /** Cumul en mm (équivalent en eau) ; `null` si la série manque ce jour. */
  precipMm: number | null;
  neige: boolean;
}

/** 7 jours locaux à partir d'aujourd'hui (portage de `semaineEtat`). */
export function semaine(meteo: Meteo | undefined, maintenant: Date): Jour[] {
  const aujourdhui = cleJour(maintenant);
  const grouper = (points: PointMeteo[]) => {
    const m = new Map<string, PointMeteo[]>();
    for (const p of points) {
      const k = cleJour(p.t);
      if (k < aujourdhui) continue;
      m.set(k, [...(m.get(k) ?? []), p]);
    }
    return m;
  };
  const temps = grouper(serie(meteo, "temperature_2m")?.points ?? []);
  const precs = grouper(serie(meteo, "precipitation_1h")?.points ?? []);
  return [...temps.keys()]
    .sort()
    .slice(0, 7)
    .map((k) => {
      const pts = temps.get(k)!;
      const vs = pts.map((p) => p.v);
      const sources = pts
        .flatMap((p) => (p.valeurs ?? []).map((x) => x.v))
        .filter((v) => Number.isFinite(v));
      const min = Math.min(...vs);
      const max = Math.max(...vs);
      const pr = precs.get(k);
      const total = pr ? pr.reduce((s, p) => s + p.v, 0) : null;
      const midi = `${k}T17:00:00Z`;
      return {
        cle: k,
        jourSemaine: fmtJourSemaine.format(new Date(midi)),
        numero: Number.parseInt(k.slice(8), 10),
        estAujourdhui: k === aujourdhui,
        min,
        max,
        minSources: sources.length ? Math.min(min, ...sources) : min,
        maxSources: sources.length ? Math.max(max, ...sources) : max,
        precipMm: total,
        neige: total != null && total > 0 && max <= 0,
      };
    });
}

export function plageDates(jours: Jour[]): string {
  if (!jours.length) return "";
  const mois = (k: string) => fmtMois.format(new Date(`${k}T17:00:00Z`));
  const a = jours[0];
  const b = jours[jours.length - 1];
  if (a.cle === b.cle) return `${a.numero} ${mois(a.cle)}`;
  return a.cle.slice(5, 7) === b.cle.slice(5, 7)
    ? `${a.numero} → ${b.numero} ${mois(b.cle)}`
    : `${a.numero} ${mois(a.cle)} → ${b.numero} ${mois(b.cle)}`;
}

export const VARIABLES_SOURCES: { variable: string; libelle: string }[] = [
  { variable: "temperature_2m", libelle: "Température" },
  { variable: "dew_point_2m", libelle: "Point de rosée" },
  { variable: "relative_humidity_2m", libelle: "Humidité" },
  { variable: "wind_speed_10m", libelle: "Vent" },
  { variable: "wind_gusts_10m", libelle: "Rafales" },
  { variable: "precipitation_1h", libelle: "Pluie" },
];

export interface LigneSource {
  variable: string;
  libelle: string;
  unite: string;
  statut: "selected" | "tied" | "insufficient_data";
  source?: string;
  p?: number;
  retenu?: CandidatSelection;
  score: "mae" | "ets";
  seuil?: number | null;
  egalite: string[];
  /** `tied` : source en tête (P(meilleur) ≥ `P_TETE_MIN`, IC 95 % présent), sinon absente. */
  tete?: { source: string; p: number };
  /** Plancher d'incertitude de la station, lu dans le motif de la décision. */
  plancher?: number;
}

/** P(meilleur) minimale pour nommer la source en tête d'un ex æquo (plus probable que non). */
export const P_TETE_MIN = 0.5;

/** Plancher de la station tel que journalisé dans le motif (« plancher station 1.6 »). */
export function plancherDuMotif(motif: string | null | undefined): number | undefined {
  // Écrit en `{:.2g}` côté serveur : « 1.6 », « 22 », mais aussi « 1.2e+02 ».
  const m = /plancher station (\d+(?:\.\d+)?(?:e[+-]?\d+)?)/.exec(motif ?? "");
  return m ? Number.parseFloat(m[1]) : undefined;
}

function avecIc(c: CandidatSelection, score: "mae" | "ets"): boolean {
  return score === "ets"
    ? c.ets != null && c.d_ets_ic_bas != null && c.d_ets_ic_haut != null // comme `selected`
    : avecIcMae(c);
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
  if (tetes.length !== 1 || pMax < P_TETE_MIN || !avecIc(tetes[0], score)) return undefined;
  return { source: tetes[0].source, p: pMax };
}

/** Décision `0-6` : celle de /api/selections, à défaut celle portée par /api/meteo. */
export function decisionTranche(
  meteo: Meteo | undefined,
  selections: Selections | undefined,
  variable: string,
): Decision | undefined {
  return (
    selections?.decisions.find((d) => d.variable === variable && d.lead_bin === TRANCHE) ??
    serie(meteo, variable)?.decisions[TRANCHE]
  );
}

export function ligneSource(
  variable: string,
  libelle: string,
  meteo: Meteo | undefined,
  selections: Selections | undefined,
): LigneSource {
  const s = serie(meteo, variable);
  const d = decisionTranche(meteo, selections, variable);
  const score = d?.score === "ets" ? "ets" : "mae";
  const base = { variable, libelle, unite: s?.unite ?? "", score, seuil: d?.seuil, egalite: [] } as const;
  if (!d) return { ...base, statut: "insufficient_data", egalite: [] };
  if (d.statut === "selected") {
    const source = d.source || undefined;
    const retenu = d.candidats.find((c) => c.source === source);
    const ic =
      score === "ets"
        ? retenu?.ets != null && retenu.d_ets_ic_bas != null && retenu.d_ets_ic_haut != null
        : avecIcMae(retenu);
    if (source && d.p_meilleur != null && Number.isFinite(d.p_meilleur) && ic)
      return { ...base, statut: "selected", source, p: d.p_meilleur, retenu, egalite: [] };
    return { ...base, statut: "insufficient_data", egalite: [] };
  }
  if (d.statut === "tied") {
    const indisc = [
      ...new Set(
        (s?.points ?? [])
          .filter((p) => p.lead_bin === TRANCHE && p.mode === "mediane_indiscernables")
          .flatMap((p) => p.sources)
          .filter((x) => x.trim() !== ""),
      ),
    ];
    return {
      ...base,
      statut: "tied",
      egalite: indisc.length >= 2 ? indisc : [],
      tete: teteEgalite(d, score),
      plancher: plancherDuMotif(d.motif),
    };
  }
  return { ...base, statut: "insufficient_data", egalite: [] };
}

/** Niveau de chaque point de la matrice 10×10 : 0 éteint, 1 pâle, 2 moyen, 3 allumé. */
export function matrice(l: LigneSource): number[] {
  if (l.statut === "selected" && l.p != null) {
    const n = Math.round(l.p * 100);
    return Array.from({ length: 100 }, (_, i) => (i < n ? 3 : 0));
  }
  if (l.statut === "tied" && l.tete) {
    // En tête sans être retenue : points « moyens », jamais « allumés » comme une sélection.
    const n = Math.round(l.tete.p * 100);
    return Array.from({ length: 100 }, (_, i) => (i < n ? 2 : 1));
  }
  if (l.statut === "tied") {
    const g = l.egalite.length >= 2 ? Math.min(3, l.egalite.length) : null;
    if (g == null) return Array(100).fill(1);
    if (g === 2) return Array.from({ length: 100 }, (_, i) => (i < 50 ? 3 : 1));
    return Array.from({ length: 100 }, (_, i) => (i < 34 ? 3 : i < 67 ? 2 : 1));
  }
  return Array(100).fill(0);
}
