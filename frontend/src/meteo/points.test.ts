import { describe, expect, it } from "vitest";
import type { Decision, Meteo, PointMeteo } from "../types";
import {
  cleJour,
  condition,
  creneaux,
  etatStation,
  explication,
  fiabilite,
  fmtEntier,
  fmtNombre,
  libelleHeure,
  ligneSource,
  matrice,
  nomLisible,
  plancherDuMotif,
  semaine,
  texteFraicheur,
} from "./points";

const pt = (t: string, v: number, extra: Partial<PointMeteo> = {}): PointMeteo => ({
  t,
  v,
  lead_bin: "0-6",
  statut: "selected",
  expiree: false,
  mode: "source_retenue",
  sources: ["open-meteo/ecmwf_ifs025"],
  repli: null,
  ...extra,
});

const decision = (extra: Partial<Decision> = {}): Decision => ({
  variable: "temperature_2m",
  lead_bin: "0-6",
  fenetre: "90j",
  statut: "selected",
  score: "mae",
  source: "open-meteo/ecmwf_ifs025",
  p_meilleur: 0.71,
  candidats: [
    { source: "open-meteo/ecmwf_ifs025", n: 500, mae: 1.1, mae_ic_bas: 0.9, mae_ic_haut: 1.3, p_meilleur: 0.71 },
  ],
  motif: "",
  periode_debut: "",
  periode_fin: "",
  decide_le: "",
  valide_jusqu_au: "",
  algorithm_version: "v1",
  expiree: false,
  ...extra,
});

describe("formatage", () => {
  it("nombres à la française sans -0", () => {
    expect(fmtNombre(-5.84)).toBe("-5,8");
    expect(fmtNombre(-0.04)).toBe("0");
    expect(fmtEntier(-5.6)).toBe("-6");
    expect(fmtEntier(undefined)).toBe("–");
  });
  it("noms lisibles", () => {
    expect(nomLisible("open-meteo/gem_hrdps_continental")).toBe("GEM HRDPS");
    expect(nomLisible("weatherapi/forecast")).toBe("weatherapi/forecast");
  });
  it("heure et jour en America/Toronto (UTC en entrée)", () => {
    expect(libelleHeure("2026-12-16T19:00:00Z")).toBe("14 h");
    expect(cleJour("2026-12-17T03:00:00Z")).toBe("2026-12-16");
  });
});

describe("règles d'affichage", () => {
  it("condition : neige, pluie, sec", () => {
    expect(condition(0.5, -1, true)).toBe("neige");
    expect(condition(0.5, 3, true)).toBe("pluie");
    expect(condition(0, 3, true)).toBe("soleil");
    expect(condition(0, 3, false)).toBe("nuit");
  });
  it("fiabilité : pleine, demi, vide", () => {
    expect(fiabilite(pt("2026-12-16T19:00:00Z", 1))).toBe("pleine");
    expect(fiabilite(pt("t", 1, { statut: "tied", mode: "mediane_indiscernables" }))).toBe("demi");
    expect(fiabilite(pt("t", 1, { statut: "insufficient_data", mode: "mediane_toutes" }))).toBe("vide");
    expect(fiabilite(undefined)).toBe("vide");
  });
  it("explication : selected exige p_meilleur et IC", () => {
    const p = pt("t", 1);
    expect(explication(p, decision())).toMatchObject({ statut: "selected", p: 0.71, icBas: 0.9, icHaut: 1.3 });
    const sansIc = decision({
      candidats: [{ source: "open-meteo/ecmwf_ifs025", n: 5, mae: 1, mae_ic_bas: null, mae_ic_haut: null, p_meilleur: null }],
    });
    expect(explication(p, sansIc).statut).toBe("insufficient_data");
    expect(explication(p, decision({ p_meilleur: null })).statut).toBe("insufficient_data");
    expect(
      explication(pt("t", 1, { mode: "mediane_indiscernables", sources: ["a/x", "b/y"] }), decision()),
    ).toMatchObject({ statut: "tied", egalite: ["a/x", "b/y"] });
  });
  it("station : point horaire normalisé à hh:40, encore en ligne 1 h 47 après", () => {
    const now = new Date("2026-12-17T00:47:00Z");
    const s = etatStation(
      {
        lieu: "sta-01",
        variable: "temperature_2m",
        unite: "degC",
        station: "sta-01",
        mise_en_service: null,
        debut: "",
        fin: "",
        points: [{ t: "2026-12-16T23:00:00Z", v: -2.1, valide: true }],
        raison: null,
      },
      now,
    );
    expect(s).toMatchObject({ enLigne: true, minutes: 107 });
  });

  it("station : fraîcheur et seuil de 2 h", () => {
    const now = new Date("2026-12-16T19:30:00Z");
    const obs = (t: string) => ({
      lieu: "sta-01",
      variable: "temperature_2m",
      unite: "degC",
      station: "ISOREL43",
      mise_en_service: null,
      debut: "",
      fin: "",
      points: [{ t, v: -5.8, valide: true }],
      raison: null,
    });
    const enLigne = etatStation(obs("2026-12-16T19:26:00Z"), now);
    expect(enLigne).toMatchObject({ enLigne: true, minutes: 4, mesure: -5.8 });
    expect(texteFraicheur(enLigne)).toBe("Station il y a 4 min");
    const horsLigne = etatStation(obs("2026-12-16T16:30:00Z"), now);
    expect(texteFraicheur(horsLigne)).toBe("Station hors ligne depuis 3 h, prévision seule");
    expect(texteFraicheur(etatStation(undefined, now))).toBe("Station hors ligne, prévision seule");
  });
});

describe("écrans", () => {
  const meteo: Meteo = {
    lieu: "sta-01",
    fenetre: "90j",
    genere_le: "2026-12-16T19:00:00Z",
    variables: [
      {
        variable: "temperature_2m",
        unite: "degC",
        points: [
          pt("2026-12-16T19:00:00Z", -6, { valeurs: [{ source: "a", v: -7 }, { source: "b", v: -5 }] }),
          pt("2026-12-16T21:00:00Z", -7),
          pt("2026-12-17T04:00:00Z", -11),
          pt("2026-12-17T19:00:00Z", -3),
        ],
        decisions: { "0-6": decision() },
        a_part: [],
        exclues: [],
      },
      {
        variable: "precipitation_1h",
        unite: "mm",
        points: [pt("2026-12-16T19:00:00Z", 1.5), pt("2026-12-16T21:00:00Z", 0.5)],
        decisions: {},
        a_part: [],
        exclues: [],
      },
    ],
  };
  const now = new Date("2026-12-16T19:10:00Z");

  it("créneaux : heure courante puis +2 h, valeurs des sources", () => {
    const c = creneaux(meteo, now);
    expect(c.map((x) => x.t)).toEqual(["2026-12-16T19:00:00.000Z", "2026-12-16T21:00:00.000Z"]);
    expect(c[0].estMaintenant).toBe(true);
    expect(c[0].valeurs).toEqual([-7, -5]);
    expect(c[0].condition).toBe("neige");
    expect(c[1].valeurs).toEqual([]);
  });
  it("semaine : min/max par jour local et cumul en mm", () => {
    const j = semaine(meteo, now);
    expect(j.map((x) => x.cle)).toEqual(["2026-12-16", "2026-12-17"]);
    // 04:00Z le 17 = 23 h le 16 à Toronto.
    expect(j[0]).toMatchObject({ min: -11, max: -6, minSources: -11, maxSources: -5, precipMm: 2, neige: true });
    expect(j[1]).toMatchObject({ min: -3, max: -3, precipMm: null });
  });
  it("Qui croire ? : matrice 1 point = 1 %, égalité en bandes, vide sinon", () => {
    const l = ligneSource("temperature_2m", "Température", meteo, undefined);
    expect(l.statut).toBe("selected");
    expect(matrice(l).filter((n) => n === 3)).toHaveLength(71);
    const vide = ligneSource("dew_point_2m", "Point de rosée", meteo, undefined);
    expect(vide.statut).toBe("insufficient_data");
    expect(matrice(vide).every((n) => n === 0)).toBe(true);
    expect(matrice({ ...l, statut: "tied", egalite: ["a", "b", "c"] }).filter((n) => n === 3)).toHaveLength(34);
  });
  it("Qui croire ? : pluie (ETS) retenue seulement avec l'IC de ΔETS", () => {
    const ets = (bas: number | null, haut: number | null): Meteo => ({
      ...meteo,
      variables: [
        {
          variable: "precipitation_1h",
          unite: "mm",
          points: [],
          decisions: {
            "0-6": decision({
              variable: "precipitation_1h",
              score: "ets",
              seuil: 0.2,
              source: "a/x",
              p_meilleur: 0.78,
              candidats: [
                { source: "a/x", n: 9, mae: null, mae_ic_bas: null, mae_ic_haut: null, p_meilleur: 0.78, ets: 0.41, d_ets: 0, d_ets_ic_bas: bas, d_ets_ic_haut: haut },
              ],
            }),
          },
          a_part: [],
          exclues: [],
        },
      ],
    });
    expect(ligneSource("precipitation_1h", "Pluie", ets(-0.04, 0.04), undefined)).toMatchObject({ statut: "selected", p: 0.78 });
    expect(ligneSource("precipitation_1h", "Pluie", ets(null, null), undefined).statut).toBe("insufficient_data");
  });
  it("Qui croire ? : égalité avec source en tête, P et plancher, jamais « retenue »", () => {
    const cand = (source: string, p: number | null, ic = true) => ({
      source,
      n: 900,
      mae: 1.0,
      mae_ic_bas: ic ? 0.8 : null,
      mae_ic_haut: ic ? 1.2 : null,
      p_meilleur: p,
    });
    const egalite = (candidats: ReturnType<typeof cand>[], motif = "… · plancher station 1.6"): Meteo => ({
      ...meteo,
      variables: [
        {
          variable: "temperature_2m",
          unite: "degC",
          points: [],
          decisions: {
            "0-6": decision({ statut: "tied", source: null, p_meilleur: null, candidats, motif }),
          },
          a_part: [],
          exclues: [],
        },
      ],
    });
    const l = ligneSource("temperature_2m", "Température", egalite([cand("a/x", 0.99), cand("b/y", 0.01)]), undefined);
    expect(l).toMatchObject({ statut: "tied", tete: { source: "a/x", p: 0.99 }, plancher: 1.6 });
    expect(l.source).toBeUndefined(); // pas de source « retenue »
    const m = matrice(l);
    expect(m.filter((n) => n === 2)).toHaveLength(99);
    expect(m.some((n) => n === 3)).toBe(false); // jamais allumé comme une sélection
    // Pas de tête : P < 50 %, ex æquo de P, IC absent ou P absente.
    const sans = (c: ReturnType<typeof cand>[]) =>
      ligneSource("temperature_2m", "Température", egalite(c), undefined).tete;
    expect(sans([cand("a/x", 0.49), cand("b/y", 0.3), cand("c/z", 0.21)])).toBeUndefined();
    expect(sans([cand("a/x", 0.5), cand("b/y", 0.5)])).toBeUndefined();
    expect(sans([cand("a/x", 0.9, false), cand("b/y", 0.1)])).toBeUndefined();
    expect(sans([cand("a/x", null), cand("b/y", null)])).toBeUndefined();
    expect(sans([cand("a/x", 0.5), cand("b/y", 0.3)])).toEqual({ source: "a/x", p: 0.5 });
    expect(plancherDuMotif("x · plancher station 22 · sources arrêtées exclues : y")).toBe(22);
    expect(plancherDuMotif("x · plancher station absent")).toBeUndefined();
    expect(plancherDuMotif("x · plancher station 1.2e+02")).toBe(120);
    // Pluie (ETS) : tête seulement avec l'IC de ΔETS, comme une sélection.
    const etsCand = (p: number, ic: boolean) => ({
      source: "a/x",
      n: 900,
      mae: null,
      mae_ic_bas: null,
      mae_ic_haut: null,
      p_meilleur: p,
      ets: 0.4,
      d_ets_ic_bas: ic ? -0.05 : null,
      d_ets_ic_haut: ic ? 0.05 : null,
    });
    const pluie = (ic: boolean) =>
      ligneSource(
        "precipitation_1h",
        "Pluie",
        {
          ...meteo,
          variables: [
            {
              variable: "precipitation_1h",
              unite: "mm",
              points: [],
              decisions: {
                "0-6": decision({
                  variable: "precipitation_1h",
                  score: "ets",
                  statut: "tied",
                  source: null,
                  p_meilleur: null,
                  candidats: [etsCand(0.8, ic), { ...etsCand(0.2, ic), source: "b/y", d_ets: 0 }],
                }),
              },
              a_part: [],
              exclues: [],
            },
          ],
        },
        undefined,
      ).tete;
    expect(pluie(true)).toEqual({ source: "a/x", p: 0.8 });
    expect(pluie(false)).toBeUndefined();
  });
  it("semaine vide sans série de température", () => {
    expect(semaine({ ...meteo, variables: [] }, now)).toEqual([]);
    expect(creneaux({ ...meteo, variables: [] }, now)).toHaveLength(1);
  });
});
