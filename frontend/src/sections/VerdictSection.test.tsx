import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { CandidatSelection, Decision, Selections, Variable } from "../types";
import { VerdictSection } from "./VerdictSection";

const GEM = "open-meteo/gem_regional";
const ECMWF = "open-meteo/ecmwf_ifs025";

const variables: Variable[] = [
  { code: "temperature_2m", nom: "Température", unite: "degC" },
  { code: "wind_speed_10m", nom: "Vent", unite: "m/s" },
  { code: "pressure_msl", nom: "Pression", unite: "hPa" },
];

const cand = (source: string, mae: number, p: number, ic = true): CandidatSelection => ({
  source,
  n: 500,
  mae,
  mae_ic_bas: ic ? mae - 0.1 : null,
  mae_ic_haut: ic ? mae + 0.1 : null,
  p_meilleur: p,
});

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

const ok = <T,>(data: T) => ({ data, error: undefined, retry: () => {} });

const decisions: Decision[] = [
  decision({
    variable: "temperature_2m",
    statut: "selected",
    source: ECMWF,
    p_meilleur: 0.84,
    candidats: [cand(ECMWF, 0.9, 0.84), cand(GEM, 1.3, 0.16, false)],
  }),
  decision({
    variable: "wind_speed_10m",
    statut: "tied",
    candidats: [cand(GEM, 1.65, 0.51), cand(ECMWF, 1.71, 0.49)],
  }),
  decision({ variable: "pressure_msl", statut: "insufficient_data", motif: "trop peu de paires" }),
  decision({
    variable: "temperature_2m",
    lead_bin: "24-48",
    statut: "tied",
    candidats: [cand(GEM, 1.5, 0.4), cand(ECMWF, 1.55, 0.35)],
  }),
];

const rendre = (selections: Selections | undefined, error?: string) =>
  render(
    <VerdictSection
      selections={{ data: selections, error, retry: () => {} }}
      variables={ok(variables)}
      health={{ data: undefined, error: undefined, retry: () => {} }}
      now={Date.parse("2026-12-16T12:00:00Z")}
      names={{}}
    />,
  );

describe("VerdictSection", () => {
  it("source retenue avec P(meilleur), égalité avec tête, IC décrits, non évaluées groupées", () => {
    rendre({ disponible: true, raison: null, decisions });
    const temp = screen.getByRole("article", { name: "Température" });
    expect(temp.querySelector(".verdict-source")).toHaveTextContent("ECMWF IFS");
    expect(within(temp).getByText("84 %")).toBeInTheDocument();
    expect(
      within(temp).getByLabelText("ECMWF IFS : erreur moyenne 0,9 °C (IC 95 % 0,8 à 1)"),
    ).toBeInTheDocument();
    expect(within(temp).getByLabelText("GEM RDPS : erreur moyenne 1,3 °C, sans IC")).toBeInTheDocument();

    const vent = screen.getByRole("article", { name: "Vent" });
    expect(within(vent).getByText("Égalité · GEM RDPS en tête")).toBeInTheDocument();
    expect(within(vent).getByText("51 %")).toBeInTheDocument();

    expect(screen.getByText("Pas encore évaluées :")).toBeInTheDocument();
    expect(screen.getByText("Pression", { exact: false }).closest("li")).toHaveTextContent(
      "Pression · trop peu de paires",
    );
  });

  it("changer de tranche affiche ses décisions", () => {
    rendre({ disponible: true, raison: null, decisions });
    const bouton = screen.getByRole("button", { name: "24-48 h" });
    expect(screen.getByRole("button", { name: "0-6 h" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(bouton);
    expect(bouton).toHaveAttribute("aria-pressed", "true");
    const temp = screen.getByRole("article", { name: "Température" });
    expect(within(temp).getByText("aucune source ne se distingue")).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "Vent" })).toBeNull();
  });

  it("chargement, erreur et absence de décision", () => {
    const { unmount } = rendre(undefined);
    expect(screen.getByText("Chargement des décisions…")).toBeInTheDocument();
    unmount();
    const r = rendre(undefined, "HTTP 500");
    expect(screen.getByText(/HTTP 500/)).toBeInTheDocument();
    r.unmount();
    rendre({ disponible: false, raison: "base vide", decisions: [] });
    expect(
      screen.getByText("Aucune décision sur 90 jours pour l’instant : base vide."),
    ).toBeInTheDocument();
  });
});
