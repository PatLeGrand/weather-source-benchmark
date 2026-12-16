import { describe, expect, it } from "vitest";
import type { CandidatSelection, Decision, PointMeteo } from "../types";
import {
  formatCandidat,
  formatHeureToronto,
  formatProbabilite,
  pointLabel,
} from "./labels";

const baseDecision: Decision = {
  variable: "temperature_2m",
  lead_bin: "6-24",
  fenetre: "90j",
  score: "mae",
  seuil: null,
  statut: "selected",
  source: "open-meteo/ecmwf_ifs025",
  p_meilleur: 0.84,
  candidats: [],
  motif: "P(meilleur) au-dessus du seuil",
  periode_debut: "2026-09-01T00:00:00Z",
  periode_fin: "2026-11-29T00:00:00Z",
  decide_le: "2026-12-10T06:00:00Z",
  valide_jusqu_au: "2026-12-20T06:00:00Z",
  algorithm_version: "v1",
  expiree: false,
};

const basePoint: PointMeteo = {
  t: "2026-12-16T18:00:00Z",
  v: 2.0,
  lead_bin: "6-24",
  statut: "selected",
  expiree: false,
  mode: "source_retenue",
  sources: ["open-meteo/ecmwf_ifs025"],
  repli: null,
};

describe("pointLabel", () => {
  it("formate le mode source_retenue avec P(meilleur) en %", () => {
    expect(pointLabel(basePoint, baseDecision)).toBe(
      "Source la plus fiable : open-meteo/ecmwf_ifs025 — P(meilleur) 84 %",
    );
  });

  it("gère l'absence de P(meilleur) en mode source_retenue", () => {
    const sansP: Decision = { ...baseDecision, p_meilleur: null };
    expect(pointLabel(basePoint, sansP)).toBe(
      "Source la plus fiable : open-meteo/ecmwf_ifs025 — P(meilleur) indisponible",
    );
  });

  it("formate le mode mediane_indiscernables avec le nombre et la liste des sources", () => {
    const point: PointMeteo = {
      ...basePoint,
      statut: "tied",
      mode: "mediane_indiscernables",
      sources: ["environnement-canada/rdps", "open-meteo/gem_regional"],
    };
    expect(pointLabel(point)).toBe(
      "2 sources à égalité : environnement-canada/rdps, open-meteo/gem_regional",
    );
  });

  it("formate le mode mediane_toutes simple", () => {
    const point: PointMeteo = {
      ...basePoint,
      statut: "insufficient_data",
      mode: "mediane_toutes",
      expiree: false,
      repli: null,
    };
    expect(pointLabel(point)).toBe("Pas encore de verdict");
  });

  it("ajoute la mention décision expirée quand expiree est vrai", () => {
    const point: PointMeteo = {
      ...basePoint,
      statut: "selected",
      mode: "mediane_toutes",
      expiree: true,
      repli: null,
    };
    expect(pointLabel(point)).toBe("Pas encore de verdict — décision expirée");
  });

  it("ajoute le texte de repli quand il est non nul", () => {
    const point: PointMeteo = {
      ...basePoint,
      statut: "selected",
      mode: "mediane_toutes",
      expiree: false,
      repli: "source retenue sans prévision à cette échéance",
    };
    expect(pointLabel(point)).toBe(
      "Pas encore de verdict — source retenue sans prévision à cette échéance",
    );
  });

  it("combine expirée et repli si les deux sont présents", () => {
    const point: PointMeteo = {
      ...basePoint,
      statut: "selected",
      mode: "mediane_toutes",
      expiree: true,
      repli: "source retenue sans prévision à cette échéance",
    };
    expect(pointLabel(point)).toBe(
      "Pas encore de verdict — décision expirée — source retenue sans prévision à cette échéance",
    );
  });
});

describe("formatCandidat", () => {
  it("affiche MAE, IC 95 % et P(meilleur) en % quand l'IC est présent", () => {
    const candidat: CandidatSelection = {
      source: "open-meteo/ecmwf_ifs025",
      n: 1840,
      mae: 0.88,
      mae_ic_bas: 0.8,
      mae_ic_haut: 0.96,
      p_meilleur: 0.84,
    };
    const res = formatCandidat(candidat, baseDecision, "degC");
    expect(res.scoreLabel).toBe("MAE");
    expect(res.hasIc).toBe(true);
    expect(res.icText).toContain("IC 95 %");
    expect(res.pMeilleurText).toBe("84 %");
  });

  it("affiche IC indisponible et masque P(meilleur) si l'IC est absent", () => {
    const candidat: CandidatSelection = {
      source: "environnement-canada/rdps",
      n: 120,
      mae: 1.32,
      mae_ic_bas: null,
      mae_ic_haut: null,
      p_meilleur: 0.72,
    };
    const res = formatCandidat(candidat, baseDecision, "degC");
    expect(res.hasIc).toBe(false);
    expect(res.icText).toBe("IC indisponible");
    expect(res.pMeilleurText).toBe("—");
  });

  it("affiche ETS et IC 95 % pour la pluie (score ets), ou IC indisponible sans IC", () => {
    const decisionEts: Decision = {
      ...baseDecision,
      variable: "precipitation_1h",
      score: "ets",
      seuil: 0.2,
    };
    const avecIc: CandidatSelection = {
      source: "open-meteo/gem_regional",
      n: 1520,
      mae: null,
      mae_ic_bas: null,
      mae_ic_haut: null,
      p_meilleur: 0.78,
      ets: 0.41,
      d_ets: 0,
      d_ets_ic_bas: -0.04,
      d_ets_ic_haut: 0.04,
    };
    const sansIc: CandidatSelection = {
      ...avecIc,
      source: "environnement-canada/rdps",
      d_ets_ic_bas: null,
      d_ets_ic_haut: null,
      p_meilleur: 0.12,
    };
    const resAvec = formatCandidat(avecIc, decisionEts, "mm");
    expect(resAvec.scoreLabel).toContain("ETS");
    expect(resAvec.hasIc).toBe(true);
    expect(resAvec.icText).toContain("IC 95 %");
    expect(resAvec.pMeilleurText).toBe("78 %");

    const resSans = formatCandidat(sansIc, decisionEts, "mm");
    expect(resSans.hasIc).toBe(false);
    expect(resSans.icText).toBe("IC indisponible");
    expect(resSans.pMeilleurText).toBe("—");
  });
});

describe("formatage pourcentage et fuseau America/Toronto", () => {
  it("arrondit P(meilleur) en pourcentage", () => {
    expect(formatProbabilite(0.844)).toBe("84 %");
    expect(formatProbabilite(null)).toBeNull();
  });

  it("convertit une heure UTC en heure d'hiver de Toronto (UTC-5)", () => {
    expect(formatHeureToronto("2026-12-16T18:00:00Z")).toMatch(/13\s*(h|:)\s*00/);
  });
});
