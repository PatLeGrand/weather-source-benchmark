// Logique pure de `data.ts` pour les observations et le graphique (#188) ; le rendu des
// heures (fuseau) est dans `data.test.ts`.
import { describe, expect, it } from "vitest";
import {
  chartRows,
  completeness,
  discardedObservations,
  OBSERVATION_HOURS_MAX,
  observationHours,
  observationSeries,
  observationsMessage,
  withObservations,
  type ChartRow,
} from "./data";
import type { Observations, Previsions } from "./types";

const H = 3_600_000;
const T0 = Date.parse("2026-12-01T00:00:00Z");
const iso = (ms: number) => new Date(ms).toISOString();

function observations(
  points: { h: number; v: number; valide?: boolean }[],
  raison: Observations["raison"] = null,
): Observations {
  return {
    lieu: "sta-01",
    variable: "temperature_2m",
    unite: "degC",
    station: "sta-01",
    mise_en_service: "2026-10-21",
    debut: iso(T0),
    fin: iso(T0 + 24 * H),
    points: points.map((p) => ({ t: iso(T0 + p.h * H), v: p.v, valide: p.valide ?? true })),
    raison,
  };
}

describe("observationSeries", () => {
  it("ne garde que les observations valides, triées", () => {
    const s = observationSeries(
      observations([
        { h: 1, v: 2 },
        { h: 0, v: 1 },
        { h: 2, v: 99, valide: false },
      ]),
    );
    expect(s).toEqual([
      { t: T0, observation: 1 },
      { t: T0 + H, observation: 2 },
    ]);
  });

  it("insère un point null au milieu d'un trou de plus d'une heure", () => {
    const s = observationSeries(
      observations([
        { h: 0, v: 1 },
        { h: 3, v: 4 },
      ]),
    );
    expect(s).toEqual([
      { t: T0, observation: 1 },
      { t: T0 + 1.5 * H, observation: null },
      { t: T0 + 3 * H, observation: 4 },
    ]);
  });

  it("n'interrompt pas la courbe pour un écart d'exactement une heure", () => {
    const s = observationSeries(
      observations([
        { h: 0, v: 1 },
        { h: 1, v: 2 },
      ]),
    );
    expect(s.some((p) => p.observation === null)).toBe(false);
  });

  it("une observation invalide crée un trou, jamais une interpolation", () => {
    const s = observationSeries(
      observations([
        { h: 0, v: 1 },
        { h: 1, v: 50, valide: false },
        { h: 2, v: 3 },
      ]),
    );
    expect(s).toEqual([
      { t: T0, observation: 1 },
      { t: T0 + H, observation: null },
      { t: T0 + 2 * H, observation: 3 },
    ]);
  });

  it("renvoie une série vide sans données", () => {
    expect(observationSeries(undefined)).toEqual([]);
  });
});

describe("withObservations", () => {
  const rows: ChartRow[] = [
    { t: T0 + 2 * H, values: { a: 5 }, range: null, spread: null },
  ];

  it("rend les lignes telles quelles sans observation", () => {
    expect(withObservations(rows, [])).toBe(rows);
  });

  it("ajoute les heures observées sans toucher aux prévisions", () => {
    const merged = withObservations(rows, [
      { t: T0, observation: 1 },
      { t: T0 + 2 * H, observation: 3 },
    ]);
    expect(merged.map((r) => r.t)).toEqual([T0, T0 + 2 * H]);
    expect(merged[0]).toEqual({ t: T0, values: {}, range: null, spread: null, observation: 1 });
    expect(merged[1].values).toEqual({ a: 5 });
    expect(merged[1].observation).toBe(3);
    expect(rows[0].observation).toBeUndefined(); // entrée non modifiée
  });
});

describe("observations écartées et messages", () => {
  it("compte les observations non valides", () => {
    const o = observations([
      { h: 0, v: 1 },
      { h: 1, v: 2, valide: false },
      { h: 2, v: 3, valide: false },
    ]);
    expect(discardedObservations(o)).toBe(2);
    expect(discardedObservations(undefined)).toBe(0);
  });

  it("explique chaque raison connue", () => {
    expect(observationsMessage(observations([]))).toBeNull();
    expect(observationsMessage(observations([], "aucune station pour ce lieu"))).toContain(
      "aucune station",
    );
    expect(
      observationsMessage(observations([], "station pas encore en service")),
    ).toBe(
      "Pas encore d’observations : station pas encore en service (mise en service prévue le 2026-10-21).",
    );
  });
});

describe("chartRows", () => {
  it("garde l'émission la plus récente et calcule l'écart max–min", () => {
    const previsions: Previsions = {
      lieu: "sta-01",
      variable: "temperature_2m",
      unite: "degC",
      series: [
        {
          source: "a",
          modele: "m",
          emis_le: iso(T0 - 6 * H),
          points: [{ t: iso(T0), v: 0 }],
        },
        {
          source: "a",
          modele: "m",
          emis_le: iso(T0 - H),
          points: [{ t: iso(T0), v: 2 }],
        },
        {
          source: "b",
          modele: "m",
          emis_le: iso(T0 - H),
          points: [{ t: iso(T0), v: 5 }],
        },
      ],
    };
    const [row] = chartRows(previsions);
    expect(row.values).toEqual({ a: 2, b: 5 });
    expect(row.range).toEqual([2, 5]);
    expect(row.spread).toBe(3);
  });
});

describe("utilitaires", () => {
  it("borne la complétude entre 0 et 100", () => {
    expect(completeness(120)).toBe(100);
    expect(completeness(-3)).toBe(0);
    expect(completeness(null)).toBeNull();
    expect(completeness(Number.NaN)).toBeNull();
  });

  it("fenêtre d'observations = horizon, bornée à [1, 240] h", () => {
    expect(observationHours(48)).toBe(48);
    expect(observationHours(120)).toBe(120);
    expect(observationHours(500)).toBe(OBSERVATION_HOURS_MAX);
    expect(OBSERVATION_HOURS_MAX).toBe(240);
    expect(observationHours(0)).toBe(1);
  });
});
