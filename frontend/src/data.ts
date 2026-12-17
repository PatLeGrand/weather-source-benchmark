import type { Observations, Previsions } from "./types";
import { hash } from "./mock";

// Couleur stable par source « fournisseur/modèle » ; à défaut, couleur du fournisseur.
const colors: Record<string, string> = {
  "open-meteo": "#2074c7",
  "open-meteo/gfs_global": "#2074c7",
  "open-meteo/icon_global": "#4f9ce8",
  "open-meteo/gem_global": "#1d4f91",
  "open-meteo/gem_regional": "#3b82c4",
  "open-meteo/gem_hrdps_continental": "#6aa7d8",
  "open-meteo/ecmwf_ifs025": "#155e9c",
  "open-meteo/ecmwf_ifs": "#5b8fd0",
  "environnement-canada": "#b84a6c",
  "environnement-canada/gdps": "#b84a6c",
  "environnement-canada/rdps": "#d06a8a",
  "environnement-canada/hrdps": "#8c2f4b",
  openweathermap: "#9370db",
  weatherapi: "#13857e",
};
const fallback = ["#6b8e23", "#5f8f2f", "#7a6a58", "#2f8fa0"];
export function sourceColor(id: string): string {
  return (
    colors[id] ??
    colors[id.split("/")[0]] ??
    fallback[hash(id) % fallback.length]
  );
}
const units: Record<string, string> = { degC: "°C", percent: "%", deg: "°" };
export const unitLabel = (unite: string) => units[unite] ?? unite;
export const isAccumulation = (variable: string) =>
  variable.startsWith("precipitation");
export const number = (value: number) =>
  new Intl.NumberFormat("fr-CA", { maximumFractionDigits: 1 }).format(value);
/** Tranches d'horizon de l'API des scores (heures d'échéance). */
export const LEAD_BINS = ["0-6", "6-24", "24-48", "48-72", "72+"] as const;
/**
 * Tranche qui contient l'horizon choisi dans l'appli. Intervalles semi-ouverts comme
 * côté serveur : [0,6) [6,24) [24,48) [48,72) [72,∞).
 */
export function leadBinForHorizon(heures: number): string {
  if (heures < 6) return LEAD_BINS[0];
  if (heures < 24) return LEAD_BINS[1];
  if (heures < 48) return LEAD_BINS[2];
  if (heures < 72) return LEAD_BINS[3];
  return LEAD_BINS[4];
}
/** Probabilité 0–1 de l'API présentée en pourcentage entier. */
export const percent = (p: number) => `${Math.round(p * 100)} %`;
/** P(meilleur) : bornée aux extrêmes, le bootstrap n'établit jamais une certitude. */
export const probabilite = (p: number) =>
  p > 0.99 ? "> 99 %" : p < 0.01 ? "< 1 %" : percent(p);
/** « valeur [bas ; haut] unité » ; sans IC, l'absence d'intervalle est dite. */
export function intervalle(
  metrique: { valeur: number; ic_bas: number | null; ic_haut: number | null },
  unite: string,
): string {
  const suffixe = unite ? ` ${unite}` : "";
  const f = (value: number) =>
    new Intl.NumberFormat("fr-CA", { maximumFractionDigits: 2 }).format(value);
  return metrique.ic_bas === null || metrique.ic_haut === null
    ? `${f(metrique.valeur)}${suffixe} (IC non disponible)`
    : `${f(metrique.valeur)} [${f(metrique.ic_bas)} ; ${f(metrique.ic_haut)}]${suffixe}`;
}
export function utc(date: string | number): string {
  return `${new Date(date).toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
export function local(date: string | number, full = false): string {
  return new Intl.DateTimeFormat("fr-CA", {
    ...(full ? ({ day: "numeric", month: "short" } as const) : {}),
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(date));
}
export function relative(date: string | null, now: number): string {
  if (!date) return "Non disponible";
  const minutes = Math.max(
    0,
    Math.floor((now - new Date(date).getTime()) / 60_000),
  );
  return minutes === 0
    ? "à l’instant"
    : minutes < 60
      ? `il y a ${minutes} min`
      : `il y a ${Math.floor(minutes / 60)} h`;
}
export function completeness(value: number | null): number | null {
  return value === null || !Number.isFinite(value)
    ? null
    : Math.min(100, Math.max(0, value));
}
export interface ChartRow {
  t: number;
  values: Record<string, number | null>;
  range: [number, number] | null;
  spread: number | null;
  /** Observation de la station ; null = trou à afficher, absent = pas d'observation. */
  observation?: number | null;
}
/** Plafond de la fenêtre passée accepté par `/api/observations` (heures). */
export const OBSERVATION_HOURS_MAX = 240;
/** Fenêtre passée des observations : même durée que l'horizon des prévisions, plafonnée. */
export function observationHours(horizon: number): number {
  return Math.min(Math.max(1, Math.round(horizon)), OBSERVATION_HOURS_MAX);
}
const HOUR_MS = 3_600_000;
export interface ObservationPoint {
  t: number;
  observation: number | null;
}
/**
 * Série des observations valides pour la courbe, triée. Aucune interpolation :
 * quand deux observations valides sont distantes de plus d'une heure, un point
 * `null` est inséré entre elles pour que la courbe soit interrompue.
 */
export function observationSeries(
  observations: Observations | undefined,
): ObservationPoint[] {
  const valid = (observations?.points ?? [])
    .filter((point) => point.valide && Number.isFinite(point.v))
    .map((point) => ({ t: Date.parse(point.t), v: point.v }))
    .filter((point) => Number.isFinite(point.t))
    .sort((a, b) => a.t - b.t);
  return valid.flatMap((point, i): ObservationPoint[] => {
    const previous = valid[i - 1];
    const gap: ObservationPoint[] =
      previous && point.t - previous.t > HOUR_MS
        ? [{ t: previous.t + (point.t - previous.t) / 2, observation: null }]
        : [];
    return [...gap, { t: point.t, observation: point.v }];
  });
}
/**
 * Lignes de prévision + heures observées, triées. Les prévisions ne sont jamais
 * modifiées : les lignes ajoutées n'ont aucune valeur de prévision et ne servent
 * qu'à l'axe, au tooltip et au tableau (les séries du graphique portent leurs
 * propres données).
 */
export function withObservations(
  rows: ChartRow[],
  series: ObservationPoint[],
): ChartRow[] {
  if (!series.length) return rows;
  const merged = new Map<number, ChartRow>(
    rows.map((row) => [row.t, { ...row }]),
  );
  for (const point of series) {
    const row = merged.get(point.t) ?? {
      t: point.t,
      values: {},
      range: null,
      spread: null,
    };
    row.observation = point.observation;
    merged.set(point.t, row);
  }
  return [...merged.values()].sort((a, b) => a.t - b.t);
}
/** Nombre d'observations écartées (contrôle qualité ou avant la mise en service). */
export const discardedObservations = (observations?: Observations): number =>
  observations?.points.filter((point) => !point.valide).length ?? 0;
/** Explication lisible quand il n'y a pas d'observation exploitable. */
export function observationsMessage(observations: Observations): string | null {
  switch (observations.raison) {
    case null:
      return null;
    case "aucune station pour ce lieu":
      return "Pas d’observations : aucune station n’est associée à ce lieu.";
    case "variable non mesurée par la station":
      return "Pas d’observations : cette variable n’est pas mesurée par la station.";
    case "station pas encore en service":
      return `Pas encore d’observations : station pas encore en service${
        observations.mise_en_service
          ? ` (mise en service prévue le ${observations.mise_en_service})`
          : ""
      }.`;
    case "aucune observation valide sur la période":
      return "Pas d’observations valides sur les dernières heures : elles ont toutes été écartées par le contrôle qualité ou sont absentes.";
    default:
      return `Pas d’observations : ${String(observations.raison)}.`;
  }
}
export function chartRows(previsions: Previsions): ChartRow[] {
  // Un seul point par source et heure ; en cas de plusieurs modèles, l'émission la plus récente gagne.
  const rows = new Map<number, ChartRow>();
  const seen = new Map<string, number>();
  for (const serie of [...previsions.series].sort(
    (a, b) => Date.parse(b.emis_le) - Date.parse(a.emis_le),
  )) {
    for (const point of serie.points) {
      const t = Date.parse(point.t);
      if (
        !Number.isFinite(t) ||
        (point.v !== null && !Number.isFinite(point.v))
      )
        continue;
      const key = `${serie.source}:${t}`;
      if (seen.has(key)) continue;
      seen.set(key, t);
      const row = rows.get(t) ?? { t, values: {}, range: null, spread: null };
      row.values[serie.source] = point.v;
      rows.set(t, row);
    }
  }
  return [...rows.values()]
    .sort((a, b) => a.t - b.t)
    .map((row) => {
      const values = Object.values(row.values).filter(
        (v): v is number => v !== null,
      );
      const range: [number, number] | null =
        values.length >= 2 ? [Math.min(...values), Math.max(...values)] : null;
      return { ...row, range, spread: range ? range[1] - range[0] : null };
    });
}
