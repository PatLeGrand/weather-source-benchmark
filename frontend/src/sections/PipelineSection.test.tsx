import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Scores } from "../types";
import { etatsPipeline, libelleEtat, PipelineSection } from "./PipelineSection";

const scores = (partiel: Partial<Scores>): Scores => ({
  disponible: false,
  raison: null,
  paires: 0,
  cellules: [],
  ...partiel,
});

describe("etatsPipeline", () => {
  it("état inconnu tant que l'API n'a pas répondu", () => {
    expect(etatsPipeline(undefined)).toEqual({ station: null, scores: null });
  });

  it("sans observation : station et scores à venir", () => {
    expect(
      etatsPipeline(scores({ raison: "observations station non disponibles" })),
    ).toEqual({ station: false, scores: false });
  });

  it("paires sans agrégats : station en place, scores à venir", () => {
    expect(
      etatsPipeline(
        scores({ raison: "agrégats de métriques non calculés", paires: 12 }),
      ),
    ).toEqual({ station: true, scores: false });
  });

  it("cellules disponibles : tout est en place", () => {
    expect(etatsPipeline(scores({ disponible: true, paires: 40 }))).toEqual({
      station: true,
      scores: true,
    });
  });

  it("agrégats hors des filtres courants : scores en place", () => {
    expect(
      etatsPipeline(scores({ raison: "aucun score pour ces filtres" })),
    ).toEqual({ station: true, scores: true });
  });
});

describe("PipelineSection", () => {
  it("affiche Station et Scores en place quand les scores existent", () => {
    render(
      <PipelineSection
        sources={{ data: [], error: undefined, retry: () => {} }}
        scores={{
          data: scores({ disponible: true, paires: 40 }),
          error: undefined,
          retry: () => {},
        }}
      />,
    );
    expect(screen.getAllByText("En place")).toHaveLength(6);
    expect(screen.queryByText("À venir")).toBeNull();
    expect(screen.queryByText(/attend les premières observations/)).toBeNull();
  });

  it("affiche Vérification… pendant le chargement", () => {
    render(
      <PipelineSection
        sources={{ data: undefined, error: undefined, retry: () => {} }}
        scores={{ data: undefined, error: undefined, retry: () => {} }}
      />,
    );
    expect(screen.getAllByText("Vérification…")).toHaveLength(2);
  });

  it("affiche Indisponible si l'API des scores échoue", () => {
    render(
      <PipelineSection
        sources={{ data: undefined, error: undefined, retry: () => {} }}
        scores={{ data: undefined, error: "HTTP 500", retry: () => {} }}
      />,
    );
    expect(screen.getAllByText("Indisponible")).toHaveLength(2);
    expect(screen.queryByText("Vérification…")).toBeNull();
  });

  it("note : station en place, scores en attente", () => {
    render(
      <PipelineSection
        sources={{ data: [], error: undefined, retry: () => {} }}
        scores={{
          data: scores({
            raison: "agrégats de métriques non calculés",
            paires: 12,
          }),
          error: undefined,
          retry: () => {},
        }}
      />,
    );
    expect(
      screen.getByText(/Les scores attendent assez de paires/),
    ).toBeInTheDocument();
    expect(screen.getAllByText("À venir")).toHaveLength(1);
  });

  it("note : aucune observation locale", () => {
    render(
      <PipelineSection
        sources={{ data: [], error: undefined, retry: () => {} }}
        scores={{
          data: scores({ raison: "observations station non disponibles" }),
          error: undefined,
          retry: () => {},
        }}
      />,
    );
    expect(
      screen.getByText(/attend les premières observations locales/),
    ).toBeInTheDocument();
    expect(screen.getAllByText("À venir")).toHaveLength(2);
  });
});

describe("libelleEtat", () => {
  it("distingue chargement, erreur et états connus", () => {
    expect(libelleEtat(null)).toBe("Vérification…");
    expect(libelleEtat(null, "HTTP 500")).toBe("Indisponible");
    expect(libelleEtat(true, "HTTP 500")).toBe("En place");
    expect(libelleEtat(false)).toBe("À venir");
  });
});
