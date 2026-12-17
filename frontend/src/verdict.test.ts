import { describe, expect, it } from "vitest";
import type { CandidatSelection, Decision, Selections, Variable } from "./types";
import { echelle, position, tranchesDisponibles, verdictTranche } from "./verdict";

const GEM = "open-meteo/gem_regional";
const ECMWF = "open-meteo/ecmwf_ifs025";
const RDPS = "environnement-canada/rdps";

const variables: Variable[] = [
  { code: "temperature_2m", nom: "Température", unite: "degC" },
  { code: "wind_speed_10m", nom: "Vent", unite: "m/s" },
  { code: "precipitation_1h", nom: "Pluie", unite: "mm" },
  { code: "pressure_msl", nom: "Pression", unite: "hPa" },
];

const cand = (
  source: string,
  mae: number | null,
  bas: number | null,
  haut: number | null,
  p: number | null,
): CandidatSelection => ({ source, n: 500, mae, mae_ic_bas: bas, mae_ic_haut: haut, p_meilleur: p });

const decision = (d: Partial<Decision> & Pick<Decision, "variable" | "statut">): Decision => ({
  lead_bin: "0-6",
  fenetre: "90j",
  source: null,
  p_meilleur: null,
  candidats: [],
  motif: "",
  periode_debut: "2026-09-01T00:00:00Z",
  periode_fin: "2026-11-29T00:00:00Z",
  decide_le: "2026-12-10T06:00:00Z",
  valide_jusqu_au: "2026-12-20T06:00:00Z",
  algorithm_version: "selection-3",
  expiree: false,
  ...d,
});

const sel = (decisions: Decision[]): Selections => ({ disponible: true, raison: null, decisions });

describe("verdict", () => {
  it("selected avec IC : source, P(meilleur), barres triées par MAE et échelle depuis 0", () => {
    const v = verdictTranche(
      sel([
        decision({
          variable: "temperature_2m",
          statut: "selected",
          source: ECMWF,
          p_meilleur: 0.84,
          candidats: [cand(GEM, 1.3, 1.2, 1.4, 0.16), cand(ECMWF, 0.9, 0.8, 1.0, 0.84)],
        }),
      ]),
      variables,
      "0-6",
    );
    expect(v.verdicts).toHaveLength(1);
    const t = v.verdicts[0];
    expect(t.statut).toBe("selected");
    if (t.statut !== "selected") return;
    expect(t.source).toBe(ECMWF);
    expect(t.p).toBe(0.84);
    expect(t.barres.map((b) => [b.nom, b.centre, b.bas, b.haut, b.enAvant])).toEqual([
      ["ECMWF IFS", 0.9, 0.8, 1.0, true],
      ["GEM RDPS", 1.3, 1.2, 1.4, false],
    ]);
    // Bords 0,8 → 1,4 ; marge 8 % de 0,6 = 0,048.
    expect(t.echelle.min).toBeCloseTo(0.752, 10);
    expect(t.echelle.max).toBeCloseTo(1.448, 10);
  });

  it("selected sans IC : aucune conclusion, regroupée avec les non évaluées", () => {
    const v = verdictTranche(
      sel([
        decision({
          variable: "temperature_2m",
          statut: "selected",
          source: ECMWF,
          p_meilleur: 0.9,
          candidats: [cand(ECMWF, 0.9, null, null, 0.9)],
        }),
      ]),
      variables,
      "0-6",
    );
    expect(v.verdicts).toEqual([]);
    expect(v.nonEvalues).toEqual([
      { variable: "temperature_2m", libelle: "Température", motif: "source retenue sans IC 95 %" },
    ]);
  });

  it("tied : source en tête seulement si P ≥ 50 % avec IC ; plancher lu dans le motif", () => {
    const tied = (p1: number, p2: number) =>
      decision({
        variable: "wind_speed_10m",
        statut: "tied",
        motif: "IC du MAE qui se chevauchent ; plancher station 0.3",
        candidats: [cand(RDPS, 1.1, 0.9, 1.3, p1), cand(GEM, 1.15, 0.95, 1.35, p2)],
      });
    const avec = verdictTranche(sel([tied(0.51, 0.49)]), variables, "0-6").verdicts[0];
    expect(avec.statut === "tied" && avec.tete).toEqual({ source: RDPS, p: 0.51 });
    expect(avec.statut === "tied" && avec.plancher).toBe(0.3);
    expect(avec.barres.find((b) => b.source === RDPS)?.enAvant).toBe(true);
    const sans = verdictTranche(sel([tied(0.48, 0.44)]), variables, "0-6").verdicts[0];
    expect(sans.statut === "tied" && sans.tete).toBeUndefined();
    expect(sans.barres.every((b) => !b.enAvant)).toBe(true);
  });

  it("pluie (ETS) : barres = écart au premier avec IC, échelle qui englobe 0", () => {
    const v = verdictTranche(
      sel([
        decision({
          variable: "precipitation_1h",
          statut: "selected",
          score: "ets",
          seuil: 0.2,
          source: RDPS,
          p_meilleur: 0.78,
          // Forme réelle : le premier n'a pas d'écart à lui-même (d_ets nul).
          candidats: [
            { ...cand(RDPS, null, null, null, 0.78), ets: 0.41, d_ets: null, d_ets_ic_bas: null, d_ets_ic_haut: null },
            { ...cand(GEM, null, null, null, 0.2), ets: 0.3, d_ets: 0.11, d_ets_ic_bas: 0.07, d_ets_ic_haut: 0.15 },
            { ...cand(ECMWF, null, null, null, 0.02), ets: 0.35, d_ets: 0.06, d_ets_ic_bas: -0.02, d_ets_ic_haut: 0.14 },
          ],
        }),
      ]),
      variables,
      "0-6",
    );
    const t = v.verdicts[0];
    expect(t.score).toBe("ets");
    expect(t.statut).toBe("selected");
    expect(t.barres.map((b) => [b.source, b.centre, b.bas, b.haut, b.ets, !!b.reference])).toEqual([
      [RDPS, 0, null, null, 0.41, true],
      [ECMWF, 0.06, -0.02, 0.14, 0.35, false],
      [GEM, 0.11, 0.07, 0.15, 0.3, false],
    ]);
    // Bornes -0,02 → 0,15 ; marge 8 % de 0,17.
    expect(t.echelle.min).toBeCloseTo(-0.0336, 10);
    expect(t.echelle.max).toBeCloseTo(0.1636, 10);
  });

  it("variables : jamais évaluée → absente ; évaluée ailleurs → non évaluée ici", () => {
    const s = sel([
      decision({ variable: "temperature_2m", statut: "insufficient_data", motif: "moins de 50 paires" }),
      decision({ variable: "wind_speed_10m", statut: "tied", lead_bin: "6-24" }),
    ]);
    const v = verdictTranche(s, variables, "0-6");
    expect(v.verdicts).toEqual([]);
    expect(v.nonEvalues.map((n) => [n.libelle, n.motif])).toEqual([
      ["Température", "moins de 50 paires"],
      ["Vent", "aucune décision pour cette tranche"],
    ]);
  });

  it("fenêtres autres que 90 jours ignorées ; tranches dans l'ordre des échéances", () => {
    const s = sel([
      decision({ variable: "temperature_2m", statut: "tied", lead_bin: "24-48" }),
      decision({ variable: "temperature_2m", statut: "tied", lead_bin: "0-6" }),
      decision({ variable: "temperature_2m", statut: "tied", lead_bin: "6-24", fenetre: "cumul" }),
    ]);
    expect(tranchesDisponibles(s)).toEqual(["0-6", "24-48"]);
    expect(tranchesDisponibles(undefined)).toEqual([]);
  });

  it("position bornée à l'échelle ; échelle par défaut sans barre", () => {
    const e = { min: 0, max: 2 };
    expect(position(0.5, e)).toBe(25);
    expect(position(-1, e)).toBe(0);
    expect(position(3, e)).toBe(100);
    expect(echelle([], "mae")).toEqual({ min: 0, max: 1 });
    // MAE jamais sous 0 ; une seule valeur sans IC : marge relative à la valeur.
    const b = (centre: number, bas: number | null, haut: number | null) => ({
      source: "s",
      nom: "s",
      centre,
      bas,
      haut,
      enAvant: false,
    });
    expect(echelle([b(0.05, 0.01, 0.3)], "mae").min).toBe(0);
    // Bornes non finies ignorées ; MAE négative aberrante : étendue toujours positive.
    expect(echelle([b(1, Number.NaN, 1.2)], "mae")).toEqual({ min: 0.984, max: 1.216 });
    expect(echelle([b(-2, null, null)], "mae")).toEqual({ min: 0, max: 1 });
    expect(position(Number.NaN, { min: 0, max: 1 })).toBe(0);
    expect(echelle([b(2, null, null)], "mae")).toEqual({ min: 1.84, max: 2.16 });
  });
});
