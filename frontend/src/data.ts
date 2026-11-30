import type { Previsions } from "./types";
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
  "environnement-canada": "#b06916",
  "environnement-canada/gdps": "#b06916",
  "environnement-canada/rdps": "#d08a2c",
  "environnement-canada/hrdps": "#8a4f0e",
  openweathermap: "#9370db",
  weatherapi: "#13857e",
};
const fallback = ["#c25372", "#5f8f2f", "#7a6a58", "#2f8fa0"];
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
