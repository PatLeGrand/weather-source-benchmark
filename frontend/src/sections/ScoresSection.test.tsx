import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { leadBinForHorizon, probabilite } from "../data";
import { mock } from "../mock";
import type { Resource } from "../hooks/useResource";
import type { Endpoints } from "../types";
import { ScoresSection } from "./ScoresSection";

const names = {
  "open-meteo/gem_regional": "Open-Meteo - GEM régional",
  "environnement-canada/rdps": "Environnement Canada - RDPS",
};
const retry = () => {};

function renderSection(
  scores: Endpoints["scores"],
  selections: Endpoints["selections"],
  heures = 48,
) {
  return render(
    <ScoresSection
      scores={{ data: scores, retry } as Resource<"scores">}
      selections={{ data: selections, retry } as Resource<"selections">}
      variable="temperature_2m"
      heures={heures}
      names={names}
    />,
  );
}
const demo = (heures: number) => {
  const params = new URLSearchParams({
    variable: "temperature_2m",
    lead_bin: leadBinForHorizon(heures),
  });
  return [mock("scores", params), mock("selections", params)] as const;
};

describe("ScoresSection", () => {
  it("associe l'horizon à la tranche d'échéance", () => {
    // Intervalles semi-ouverts [0,6) [6,24) [24,48) [48,72) [72,∞), comme le serveur.
    expect(
      [0, 5.9, 6, 23.9, 24, 47.9, 48, 71.9, 72, 120].map((h) =>
        leadBinForHorizon(h),
      ),
    ).toEqual([
      "0-6",
      "0-6",
      "6-24",
      "6-24",
      "24-48",
      "24-48",
      "48-72",
      "48-72",
      "72+",
      "72+",
    ]);
  });

  it("n'affiche aucun rang quand toutes les sources sont classées mais la décision est tied", () => {
    const [scores, selections] = demo(48);
    const toutesClassees = {
      ...scores,
      cellules: scores.cellules.map((c) => ({
        ...c,
        sources: c.sources.map((s) => ({
          ...s,
          statut: "ok" as const,
          classee: true,
          p_meilleur: s.p_meilleur ?? 0.01,
        })),
      })),
    };
    renderSection(toutesClassees, selections);
    const cumul = screen.getByRole("region", { name: "Cumul depuis le début" });
    expect(
      within(cumul).getByText(/Ex æquo : aucune source ne se distingue/),
    ).toBeInTheDocument();
    expect(
      within(cumul).queryByRole("columnheader", { name: "Rang" }),
    ).not.toBeInTheDocument();
    expect(
      within(cumul).getByText(/Aucun classement possible/),
    ).toBeInTheDocument();
    // La fenêtre selected garde son rang.
    const glissants = screen.getByRole("region", {
      name: "90 jours glissants",
    });
    expect(
      within(glissants).getByRole("columnheader", { name: "Rang" }),
    ).toBeInTheDocument();
    expect(
      within(glissants).getByText(
        /MAE de la source retenue : 0,9 \[0,82 ; 0,98\] °C/,
      ),
    ).toBeInTheDocument();
  });

  it("affiche la source retenue (selected) avec P(meilleur) en %", () => {
    renderSection(...demo(48));
    const fenetre = screen.getByRole("region", {
      name: "90 jours glissants",
    });
    expect(
      within(fenetre).getByText(/Source retenue : Open-Meteo - GEM régional/),
    ).toBeInTheDocument();
    expect(within(fenetre).getAllByText(/82 %/).length).toBeGreaterThan(0);
    expect(within(fenetre).queryByText(/expirée/)).not.toBeInTheDocument();
  });

  it("affiche ex æquo (tied) avec les candidats, et sans rang quand une source n'est pas classée", () => {
    renderSection(...demo(48));
    const fenetre = screen.getByRole("region", {
      name: "Cumul depuis le début",
    });
    expect(
      within(fenetre).getByText(/Ex æquo : aucune source ne se distingue/),
    ).toBeInTheDocument();
    expect(
      within(fenetre).getAllByText(/Environnement Canada - RDPS/).length,
    ).toBeGreaterThan(1);
    expect(
      within(fenetre).getByText(/Aucun classement possible/),
    ).toBeInTheDocument();
    expect(
      within(fenetre).queryByRole("columnheader", { name: "Rang" }),
    ).not.toBeInTheDocument();
    // Ordre alphabétique des codes, pas par MAE.
    const lignes = within(fenetre).getAllByRole("row").slice(1);
    expect(lignes[0]).toHaveTextContent("Environnement Canada - RDPS");
    // La source sans IC n'a pas de P(meilleur) et son IC est dit indisponible.
    const weather = lignes.find((l) => l.textContent?.includes("weatherapi"));
    expect(weather).toHaveTextContent("IC non disponible");
    expect(
      within(weather as HTMLElement)
        .getAllByRole("cell")
        .at(-2),
    ).toHaveTextContent("—");
  });

  it("classe par MAE avec rang quand toutes les sources sont classées", () => {
    renderSection(...demo(48));
    const fenetre = screen.getByRole("region", { name: "90 jours glissants" });
    expect(
      within(fenetre).getByRole("columnheader", { name: "Rang" }),
    ).toBeInTheDocument();
    const lignes = within(fenetre).getAllByRole("row").slice(1);
    expect(lignes[0]).toHaveTextContent("Open-Meteo - GEM régional");
    expect(lignes[0]).toHaveTextContent("0,9 [0,82 ; 0,98] °C");
    expect(lignes[0]).toHaveTextContent("1 980 paires");
  });

  it("affiche les données insuffisantes avec le motif et le nombre de paires", () => {
    const [scores, selections] = demo(24);
    renderSection(scores, selections, 24);
    expect(
      screen.getByText("Données insuffisantes", { selector: "strong" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/moins de 200 paires/)).toBeInTheDocument();
    expect(screen.getAllByText("Données insuffisantes").length).toBeGreaterThan(
      1,
    );
    expect(screen.getAllByText(/12 paires/).length).toBeGreaterThan(0);
  });

  it("marque une décision expirée", () => {
    const [scores, selections] = demo(48);
    const expirees = {
      ...selections,
      decisions: selections.decisions.map((d) => ({ ...d, expiree: true })),
    };
    renderSection(scores, expirees);
    expect(screen.getAllByText("expirée").length).toBe(2);
    // Décision expirée : plus de rang, même si toutes les sources sont classées.
    expect(
      screen.queryByRole("columnheader", { name: "Rang" }),
    ).not.toBeInTheDocument();
  });

  it("n'affiche pas de rang quand la source retenue n'est pas la première par MAE", () => {
    // Hystérésis : RDPS maintenue alors que GEM régional a la plus petite MAE.
    const [scores, selections] = demo(48);
    const maintenue = {
      ...selections,
      decisions: selections.decisions.map((d) =>
        d.fenetre === "90j" ? { ...d, source: "environnement-canada/rdps" } : d,
      ),
    };
    renderSection(scores, maintenue);
    const fenetre = screen.getByRole("region", { name: "90 jours glissants" });
    expect(
      within(fenetre).queryByRole("columnheader", { name: "Rang" }),
    ).not.toBeInTheDocument();
    expect(
      within(fenetre).getByText(/Aucun classement possible/),
    ).toBeInTheDocument();
  });

  it("borne P(meilleur) aux extrêmes", () => {
    expect(probabilite(0.996)).toBe("> 99 %");
    expect(probabilite(1)).toBe("> 99 %");
    expect(probabilite(0.004)).toBe("< 1 %");
    expect(probabilite(0.82)).toBe("82 %");
  });

  it("met en garde sur les scores de la pluie", () => {
    const [scores, selections] = demo(48);
    const pluie = {
      ...scores,
      cellules: scores.cellules.map((c) => ({
        ...c,
        variable: "precipitation_1h",
      })),
    };
    render(
      <ScoresSection
        scores={{ data: pluie, retry } as Resource<"scores">}
        selections={{ data: selections, retry } as Resource<"selections">}
        variable="precipitation_1h"
        heures={48}
        names={names}
      />,
    );
    expect(
      screen.getAllByText(/prévision constante de 0 mm/).length,
    ).toBeGreaterThan(0);
  });

  it("affiche la décision de pluie à l'ETS avec l'IC de l'écart au second", () => {
    const [scores, selections] = demo(48);
    const base = selections.decisions[0];
    const candidat = {
      mae: null,
      mae_ic_bas: null,
      mae_ic_haut: null,
    };
    const decision = {
      ...base,
      variable: "precipitation_1h",
      statut: "selected" as const,
      source: "open-meteo/gem_regional",
      p_meilleur: 0.97,
      score: "ets" as const,
      seuil: 0.2,
      candidats: [
        {
          ...candidat,
          source: "environnement-canada/rdps",
          n: 900,
          p_meilleur: 0.03,
          ets: 0.21,
          d_ets: 0.14,
          d_ets_ic_bas: 0.06,
          d_ets_ic_haut: 0.22,
          p_bh: 0.004,
        },
        {
          ...candidat,
          source: "open-meteo/gem_regional",
          n: 900,
          p_meilleur: 0.97,
          ets: 0.35,
          d_ets: null,
          d_ets_ic_bas: null,
          d_ets_ic_haut: null,
          p_bh: null,
        },
      ],
    };
    render(
      <ScoresSection
        scores={
          {
            data: { ...scores, cellules: [] },
            error: undefined,
            retry,
          } as Resource<"scores">
        }
        selections={
          {
            data: { ...selections, decisions: [decision] },
            retry,
          } as Resource<"selections">
        }
        variable="precipitation_1h"
        heures={48}
        names={names}
      />,
    );
    expect(
      screen.getByText(
        /Score ETS \(pluie ≥ 0,2 mm, plus grand = meilleur\) : 0,35 ; écart au second : 0,14 \(IC 95 % 0,06 à 0,22\)/,
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/MAE de la source retenue/),
    ).not.toBeInTheDocument();
  });

  it("affiche la raison renvoyée par l'API tant que disponible est faux", () => {
    renderSection(
      {
        disponible: false,
        raison: "observations station non disponibles",
        paires: 0,
        cellules: [],
      },
      {
        disponible: false,
        raison: "aucune décision journalisée",
        decisions: [],
      },
    );
    expect(
      screen.getByText("Observations station non disponibles"),
    ).toBeInTheDocument();
    expect(screen.getByText(/0 paires prévision/)).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
