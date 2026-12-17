import { describe, expect, it } from "vitest";
import { avecIc, teteEgalite } from "./selection";
import type { CandidatSelection, Decision } from "./types";

const pluie = (premier: Partial<CandidatSelection>, autres: Partial<CandidatSelection>[]): Decision => ({
  variable: "precipitation_1h",
  lead_bin: "0-6",
  fenetre: "90j",
  statut: "tied",
  score: "ets",
  seuil: 0.2,
  source: null,
  p_meilleur: null,
  candidats: [
    { source: "a", n: 500, mae: null, mae_ic_bas: null, mae_ic_haut: null, p_meilleur: 0.6, ets: 0.4, d_ets: null, ...premier },
    ...autres.map((x, i) => ({
      source: `b${i}`,
      n: 500,
      mae: null,
      mae_ic_bas: null,
      mae_ic_haut: null,
      p_meilleur: 0.4 / autres.length,
      ets: 0.3,
      d_ets: 0.1,
      d_ets_ic_bas: 0.05,
      d_ets_ic_haut: 0.15,
      ...x,
    })),
  ],
  motif: "",
  periode_debut: "2026-09-01T00:00:00Z",
  periode_fin: "2026-11-29T00:00:00Z",
  decide_le: "2026-12-10T06:00:00Z",
  valide_jusqu_au: "2026-12-20T06:00:00Z",
  algorithm_version: "ets-2",
  expiree: false,
});

describe("avecIc (pluie, écarts au premier)", () => {
  it("premier sans écart propre : appuyé par l'IC de l'écart de chaque autre source", () => {
    const d = pluie({}, [{}, {}]);
    expect(avecIc(d, d.candidats[0], "ets")).toBe(true);
    expect(teteEgalite(d, "ets")).toEqual({ source: "a", p: 0.6 });
  });

  it("un écart sans IC suffit à retirer la conclusion", () => {
    const d = pluie({}, [{}, { d_ets_ic_bas: null, d_ets_ic_haut: null }]);
    expect(avecIc(d, d.candidats[0], "ets")).toBe(false);
    expect(teteEgalite(d, "ets")).toBeUndefined();
  });

  it("premier seul, ou sans ETS : pas de conclusion ; autre source : son propre IC", () => {
    const seul = pluie({}, []);
    expect(avecIc(seul, seul.candidats[0], "ets")).toBe(false);
    const sansEts = pluie({ ets: null }, [{}]);
    expect(avecIc(sansEts, sansEts.candidats[0], "ets")).toBe(false);
    const d = pluie({}, [{ d_ets_ic_bas: null }]);
    expect(avecIc(d, d.candidats[1], "ets")).toBe(false);
    expect(avecIc(d, undefined, "ets")).toBe(false);
  });

  it("une borne NaN ne vaut pas un IC (pluie et MAE)", () => {
    const d = pluie({}, [{ d_ets_ic_haut: Number.NaN }]);
    expect(avecIc(d, d.candidats[0], "ets")).toBe(false);
    const mae = { ...d.candidats[0], mae: 1, mae_ic_bas: 0.9, mae_ic_haut: Number.NaN };
    expect(avecIc(d, mae, "mae")).toBe(false);
    expect(avecIc(d, { ...mae, mae_ic_haut: 1.1 }, "mae")).toBe(true);
  });
});
