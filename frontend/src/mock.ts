import type {
  CandidatSelection,
  CelluleScores,
  Decision,
  Endpoints,
  Lieu,
  Observations,
  ScoreSource,
  Variable,
} from "./types";

const HOUR = 3_600_000;
export const lieux: Lieu[] = [
  { code: "montreal", nom: "Montréal", lat: 45.5, lon: -73.57 },
  { code: "quebec", nom: "Québec", lat: 46.81, lon: -71.21 },
  { code: "sherbrooke", nom: "Sherbrooke", lat: 45.4, lon: -71.89 },
];
export const variables: Variable[] = [
  { code: "temperature_2m", nom: "Température de l’air", unite: "degC" },
  { code: "wind_speed_10m", nom: "Vitesse moyenne du vent", unite: "m/s" },
  { code: "precipitation_1h", nom: "Précipitations", unite: "mm" },
  { code: "relative_humidity_2m", nom: "Humidité relative", unite: "percent" },
  { code: "pressure_msl", nom: "Pression au niveau de la mer", unite: "hPa" },
];
const providers = [
  {
    id: "open-meteo/gem_regional",
    nom: "Open-Meteo - GEM régional",
    modele: "gem_regional",
  },
  {
    id: "environnement-canada/rdps",
    nom: "Environnement Canada - RDPS",
    modele: "rdps",
  },
  {
    id: "openweathermap/forecast5",
    nom: "OpenWeatherMap - Prévision 5 jours",
    modele: "forecast5",
  },
  {
    id: "weatherapi/forecast",
    nom: "WeatherAPI.com - Forecast",
    modele: "forecast",
  },
];
export function hash(value: string): number {
  let seed = 2166136261;
  for (const char of value)
    seed = Math.imul(seed ^ char.charCodeAt(0), 16777619);
  return seed >>> 0;
}
function noise(key: string): number {
  return hash(key) / 0xffffffff - 0.5;
}

const metrique = (valeur: number, marge: number) => ({
  valeur,
  ic_bas: Math.round((valeur - marge) * 100) / 100,
  ic_haut: Math.round((valeur + marge) * 100) / 100,
});
const sansIc = (valeur: number) => ({ valeur, ic_bas: null, ic_haut: null });
const GEM = "open-meteo/gem_regional";
const RDPS = "environnement-canada/rdps";
const OWM = "openweathermap/forecast5";
const WAPI = "weatherapi/forecast";
const PERIODE = {
  periode_debut: "2026-09-01T00:00:00Z",
  periode_fin: "2026-11-29T00:00:00Z",
};
function score(
  source: string,
  n: number,
  mae: number,
  p: number | null,
): ScoreSource {
  const ok = p !== null;
  return {
    source,
    n,
    statut: ok ? "ok" : "sans_ic",
    classee: ok,
    mae: ok ? metrique(mae, 0.08) : sansIc(mae),
    rmse: ok ? metrique(mae * 1.25, 0.1) : sansIc(mae * 1.25),
    biais: ok ? metrique(-0.1, 0.12) : sansIc(-0.1),
    p_meilleur: p,
  };
}
const insuffisant = (source: string, n: number): ScoreSource => ({
  source,
  n,
  statut: "insufficient_data",
  classee: false,
  mae: sansIc(0),
  rmse: sansIc(0),
  biais: sansIc(0),
  p_meilleur: null,
});
/** Exemples de démonstration (température) : un selected, un tied, un insufficient_data. */
function demoScores(): Endpoints["scores"] {
  const cellule = (
    lead_bin: string,
    fenetre: CelluleScores["fenetre"],
    sources: ScoreSource[],
    n_instants: number,
  ): CelluleScores => ({
    variable: "temperature_2m",
    unite: "degC",
    lead_bin,
    fenetre,
    ...PERIODE,
    n_instants,
    sources,
  });
  const cellules = [
    cellule(
      "24-48",
      "90j",
      [GEM, RDPS, OWM, WAPI].map((s) => insuffisant(s, 12)),
      12,
    ),
    cellule(
      "48-72",
      "90j",
      [
        score(GEM, 1980, 0.9, 0.82),
        score(RDPS, 1975, 1.3, 0.14),
        score(OWM, 1960, 1.6, 0.03),
        score(WAPI, 1950, 1.9, 0.01),
      ],
      1980,
    ),
    cellule(
      "48-72",
      "cumul",
      [
        score(GEM, 5210, 1.02, 0.48),
        score(RDPS, 5190, 1.07, 0.44),
        score(OWM, 5150, 1.7, 0.08),
        score(WAPI, 5100, 1.9, null),
      ],
      5210,
    ),
  ];
  return {
    disponible: true,
    raison: null,
    paires: cellules.reduce((total, c) => total + (c.n_instants ?? 0), 0),
    cellules,
  };
}
function demoSelections(): Endpoints["selections"] {
  const base = {
    variable: "temperature_2m",
    ...PERIODE,
    decide_le: "2026-11-29T06:00:00Z",
    valide_jusqu_au: "2026-12-06T06:00:00Z",
    algorithm_version: "v1",
    expiree: false,
  };
  const candidat = (
    source: string,
    n: number,
    mae: number,
    p: number,
  ): CandidatSelection => ({
    source,
    n,
    mae,
    mae_ic_bas: Math.round((mae - 0.08) * 100) / 100,
    mae_ic_haut: Math.round((mae + 0.08) * 100) / 100,
    p_meilleur: p,
  });
  const decisions: Decision[] = [
    {
      ...base,
      lead_bin: "24-48",
      fenetre: "90j",
      statut: "insufficient_data",
      source: null,
      p_meilleur: null,
      candidats: [],
      motif: "moins de 200 paires : environnement-canada/rdps, open-meteo/gem_regional",
    },
    {
      ...base,
      lead_bin: "48-72",
      fenetre: "90j",
      statut: "selected",
      source: GEM,
      p_meilleur: 0.82,
      candidats: [candidat(GEM, 1980, 0.9, 0.82), candidat(RDPS, 1975, 1.3, 0.14)],
      motif: "P(meilleur) au-dessus du seuil et IC du MAE disjoint des autres",
    },
    {
      ...base,
      lead_bin: "48-72",
      fenetre: "cumul",
      statut: "tied",
      source: null,
      p_meilleur: null,
      candidats: [
        candidat(GEM, 5210, 1.02, 0.48),
        candidat(RDPS, 5190, 1.07, 0.44),
      ],
      motif: "IC du MAE qui se chevauchent et aucune source au-dessus du seuil",
    },
  ];
  return { disponible: true, raison: null, decisions };
}
/** Filtre les exemples selon `variable` et `lead_bin` ; raison explicite si rien ne correspond. */
function filtrerDemo<T extends { variable: string; lead_bin: string }>(
  items: T[],
  params: URLSearchParams,
): T[] {
  const variable = params.get("variable");
  const leadBin = params.get("lead_bin");
  return items.filter(
    (item) =>
      (!variable || item.variable === variable) &&
      (!leadBin || item.lead_bin === leadBin),
  );
}

export function mock<K extends keyof Endpoints>(
  endpoint: K,
  params: URLSearchParams,
): Endpoints[K] {
  const now = Date.now();
  const start = Math.floor(now / HOUR) * HOUR;
  const iso = (offset: number) => new Date(start + offset * HOUR).toISOString();
  const variable =
    variables.find((v) => v.code === params.get("variable")) ?? variables[0];
  const lieu = lieux.find((l) => l.code === params.get("lieu")) ?? lieux[0];
  const requestedHours = Number(params.get("heures") ?? 48);
  const heures =
    Number.isInteger(requestedHours) &&
    requestedHours >= 1 &&
    requestedHours <= 240
      ? requestedHours
      : 48;
  const rain = variable.code === "precipitation_1h";
  // Valeur plausible à h heures de l'heure courante (négatif = passé), partagée avec les observations.
  const valueAt = (h: number, t: string, bias: number, n: number) => {
    // Québec en novembre : UTC−5. La phase reste indépendante du navigateur.
    const localHour = (new Date(t).getUTCHours() + 19) % 24;
    const cycle = Math.cos(((localHour - 14) * Math.PI) / 12);
    const episode =
      Math.max(0, Math.sin((h - 6) / 3)) * (h > 7 && h < 19 ? 1.8 : 0) +
      (h > 33 && h < 39 ? 0.7 : 0);
    const values: Record<string, number> = {
      temperature_2m:
        2 + 3.3 * cycle + bias + n * 0.8 - (lieu.code === "montreal" ? 0 : 2),
      wind_speed_10m: Math.max(
        0,
        4 + 1.4 * Math.sin(h / 7) + bias * 0.6 + n * 0.8,
      ),
      precipitation_1h:
        lieu.code === "quebec"
          ? 0
          : Math.max(
              0,
              episode * (1 + bias * 0.18) + (episode > 0 ? n * 0.25 : 0),
            ),
      relative_humidity_2m: Math.min(
        100,
        Math.max(0, 74 - 9 * cycle + bias * 3 + n * 3),
      ),
      pressure_msl: 1015 + 4 * Math.cos(h / 15) + bias + n * 0.5,
    };
    return Math.round(values[variable.code] * 10) / 10;
  };
  // Observations : horaires jusqu'à l'heure courante, avec un trou et deux points écartés.
  const observationReason: Observations["raison"] =
    lieu.code === "quebec"
      ? "aucune station pour ce lieu"
      : lieu.code === "sherbrooke"
        ? "station pas encore en service"
        : variable.code === "relative_humidity_2m"
          ? "variable non mesurée par la station"
          : null;
  const hasStation = lieu.code !== "quebec";
  const observationHoles = (h: number) => h >= -14 && h <= -11;
  const observationFlagged = (h: number) => h === -20 || h === -5;
  const observations: Observations = {
    lieu: lieu.code,
    variable: variable.code,
    unite: variable.unite,
    station: hasStation ? `sta-${lieu.code}` : null,
    mise_en_service: !hasStation
      ? null
      : lieu.code === "sherbrooke"
        ? iso(24 * 8).slice(0, 10)
        : iso(-24 * 40).slice(0, 10),
    debut: new Date(now - heures * HOUR).toISOString(),
    fin: new Date(now).toISOString(),
    points: observationReason
      ? []
      : Array.from({ length: heures }, (_, k) => -(heures - 1 - k))
          .filter((h) => !observationHoles(h))
          .map((h) => {
            const t = iso(h);
            const n = noise(`${lieu.code}:${variable.code}:${t}:obs`);
            const v = valueAt(h, t, 0, n);
            // Un point écarté par le QC est volontairement aberrant.
            return observationFlagged(h)
              ? { t, v: Math.round((v + 6) * 10) / 10, valide: false }
              : { t, v, valide: true };
          }),
    raison: observationReason,
  };
  const data: Endpoints = {
    observations,
    sante: {
      statut: "ok",
      base: true,
      derniere_collecte: iso(0),
      derniere_normalisation: iso(0),
      genere_le: new Date(now).toISOString(),
    },
    sources: providers.map((p, i) => ({
      id: p.id,
      nom: p.nom,
      statut: i === 3 ? "retard" : "ok",
      derniere_collecte: iso(i === 3 ? -2 : 0),
      appels_24h: i === 3 ? 23 : 24,
      incidents_24h: i === 3 ? 1 : 0,
      completude_24h: [100, 97.9, 100, 91.7][i],
    })),
    stations: [
      {
        code: "sta-01",
        nom: "Station locale (démo)",
        source: "wu-pws/DEMO01",
        mise_en_service: "2026-11-26",
        statut: "ok",
        derniere_collecte: iso(0),
        derniere_observation: iso(-1),
        completude_24h: 95.8,
      },
    ],
    lieux,
    variables,
    scores: (() => {
      const cellules = filtrerDemo(demoScores().cellules, params);
      return cellules.length
        ? {
            disponible: true,
            raison: null,
            paires: cellules.reduce((t, c) => t + (c.n_instants ?? 0), 0),
            cellules,
          }
        : {
            disponible: false,
            raison: "observations station non disponibles",
            paires: 0,
            cellules: [],
          };
    })(),
    selections: (() => {
      const decisions = filtrerDemo(demoSelections().decisions, params);
      return decisions.length
        ? { disponible: true, raison: null, decisions }
        : {
            disponible: false,
            raison: "aucune décision journalisée",
            decisions: [],
          };
    })(),
    previsions: {
      lieu: lieu.code,
      variable: variable.code,
      unite: variable.unite,
      exclues: rain
        ? [{ source: "weatherapi/forecast", raison: "sémantique non tranchée" }]
        : [],
      series: providers
        .filter((p) => !rain || p.id !== "weatherapi/forecast")
        .map((p, i) => ({
          source: p.id,
          modele: p.modele,
          emis_le: iso(0),
          points: Array.from({ length: heures + 1 }, (_, h) => {
            const t = iso(h);
            const n = noise(`${lieu.code}:${variable.code}:${t}:${p.id}`);
            const bias = [-0.65, 0.45, 0.85, -0.15][i];
            return { t, v: valueAt(h, t, bias, n) };
          }),
        })),
    },
  };
  return data[endpoint];
}
