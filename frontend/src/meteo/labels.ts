import type { CandidatSelection, Decision, PointMeteo } from "../types";

export const TIMEZONE_METEO = "America/Toronto";

export const MENTION_MEDIANE =
  "La médiane est un choix d'affichage, pas un score.";

export const BANDEAU_VENT =
  "La station sous-estime le vent (2 à 10 fois moins que les stations voisines) : les scores du vent sont à prendre avec prudence.";

export const MENTION_A_PART =
  "Sans heure d'émission, ces sources ne sont pas comparées.";

export const VARIABLES_AUTORISEES = new Set([
  "temperature_2m",
  "dew_point_2m",
  "relative_humidity_2m",
  "wind_speed_10m",
  "wind_gusts_10m",
  "precipitation_1h",
]);

const VARIABLES_VENT = new Set(["wind_speed_10m", "wind_gusts_10m"]);

const LABELS_VARIABLES: Record<string, string> = {
  temperature_2m: "Température",
  dew_point_2m: "Point de rosée",
  relative_humidity_2m: "Humidité relative",
  wind_speed_10m: "Vitesse du vent",
  wind_gusts_10m: "Rafales de vent",
  precipitation_1h: "Précipitations (1 h)",
};

const UNITES: Record<string, string> = {
  degC: "°C",
  percent: "%",
  "m/s": "m/s",
  "km/h": "km/h",
  mm: "mm",
};

export function isWindVariable(variable: string): boolean {
  return VARIABLES_VENT.has(variable);
}

export function variableLabel(variable: string): string {
  return LABELS_VARIABLES[variable] ?? variable;
}

export function formatUnit(unite: string): string {
  return UNITES[unite] ?? unite;
}

export function formatNumber(value: number, maxDecimals = 1): string {
  return new Intl.NumberFormat("fr-CA", {
    maximumFractionDigits: maxDecimals,
  }).format(value);
}

export function formatValue(value: number, unite: string): string {
  const u = formatUnit(unite);
  return u === "°C" || u === "%"
    ? `${formatNumber(value, 1)}\u00a0${u}`
    : `${formatNumber(value, 1)} ${u}`;
}

export function formatHeureToronto(iso: string): string {
  return new Intl.DateTimeFormat("fr-CA", {
    timeZone: TIMEZONE_METEO,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(iso));
}

export function formatJourToronto(iso: string): string {
  return new Intl.DateTimeFormat("fr-CA", {
    timeZone: TIMEZONE_METEO,
    weekday: "short",
    day: "numeric",
    month: "short",
  }).format(new Date(iso));
}

export function formatDateHeureToronto(iso: string): string {
  return new Intl.DateTimeFormat("fr-CA", {
    timeZone: TIMEZONE_METEO,
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(iso));
}

export function formatProbabilite(p: number | null | undefined): string | null {
  if (p == null || !Number.isFinite(p)) return null;
  return `${Math.round(p * 100)} %`;
}

/** Étiquette lisible d'un point selon son `mode` (calculé côté serveur). */
export function pointLabel(point: PointMeteo, decision?: Decision): string {
  if (point.mode === "source_retenue") {
    const source = point.sources[0] ?? decision?.source ?? "source inconnue";
    const p = formatProbabilite(decision?.p_meilleur);
    return p
      ? `Source la plus fiable : ${source} — P(meilleur) ${p}`
      : `Source la plus fiable : ${source} — P(meilleur) indisponible`;
  }
  if (point.mode === "mediane_indiscernables") {
    const n = point.sources.length;
    const sourcesTexte = point.sources.join(", ");
    return sourcesTexte
      ? `${n} sources à égalité : ${sourcesTexte}`
      : `${n} sources à égalité`;
  }
  const morceaux = ["Pas encore de verdict"];
  if (point.expiree) morceaux.push("décision expirée");
  if (point.repli) morceaux.push(point.repli);
  return morceaux.join(" — ");
}

export interface CandidatAffichage {
  source: string;
  n: number;
  scoreLabel: string;
  scoreValue: string;
  icText: string;
  hasIc: boolean;
  pMeilleurText: string;
}

/**
 * Met en forme un candidat d'une décision pour le panneau « pourquoi ».
 * Jamais de « meilleure source » / P(meilleur) sans IC : si l'IC est absent,
 * affiche « IC indisponible ».
 */
export function formatCandidat(
  candidat: CandidatSelection,
  decision: Decision,
  unite: string,
): CandidatAffichage {
  const isEts = decision.score === "ets";
  if (isEts) {
    const hasIc =
      candidat.d_ets_ic_bas != null && candidat.d_ets_ic_haut != null;
    const seuilTexte =
      decision.seuil != null ? ` (≥ ${formatNumber(decision.seuil, 2)} mm)` : "";
    const scoreValue =
      candidat.ets != null ? formatNumber(candidat.ets, 2) : "—";
    const icText = hasIc
      ? `ΔETS ${formatNumber(candidat.d_ets ?? 0, 2)} [IC 95 % ${formatNumber(candidat.d_ets_ic_bas!, 2)} – ${formatNumber(candidat.d_ets_ic_haut!, 2)}]`
      : "IC indisponible";
    const p = hasIc ? formatProbabilite(candidat.p_meilleur) : null;
    return {
      source: candidat.source,
      n: candidat.n,
      scoreLabel: `ETS${seuilTexte}`,
      scoreValue,
      icText,
      hasIc,
      pMeilleurText: p ?? "—",
    };
  }
  const u = formatUnit(unite);
  const suffixe = u ? ` ${u}` : "";
  const hasIc =
    candidat.mae_ic_bas != null && candidat.mae_ic_haut != null;
  const scoreValue =
    candidat.mae != null ? `${formatNumber(candidat.mae, 2)}${suffixe}` : "—";
  const icText = hasIc
    ? `[IC 95 % ${formatNumber(candidat.mae_ic_bas!, 2)} – ${formatNumber(candidat.mae_ic_haut!, 2)}]`
    : "IC indisponible";
  const p = hasIc ? formatProbabilite(candidat.p_meilleur) : null;
  return {
    source: candidat.source,
    n: candidat.n,
    scoreLabel: "MAE",
    scoreValue,
    icText,
    hasIc,
    pMeilleurText: p ?? "—",
  };
}
