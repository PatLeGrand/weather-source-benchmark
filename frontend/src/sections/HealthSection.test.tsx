import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Scores } from "../types";
import { HealthSection } from "./HealthSection";

const sante = { data: undefined, error: undefined, retry: () => {} };
const ressource = (data: Scores | undefined) => ({
  data,
  error: undefined,
  retry: () => {},
});

describe("HealthSection", () => {
  it("station en service dès que des paires existent", () => {
    render(
      <HealthSection
        health={sante}
        scores={ressource({
          disponible: true,
          raison: null,
          paires: 40,
          cellules: [],
        })}
        now={0}
      />,
    );
    expect(screen.getByText("La station est en service.")).toBeInTheDocument();
    expect(screen.queryByText("La station se prépare.")).toBeNull();
  });

  it("station en préparation sans observation", () => {
    render(
      <HealthSection
        health={sante}
        scores={ressource({
          disponible: false,
          raison: "observations station non disponibles",
          paires: 0,
          cellules: [],
        })}
        now={0}
      />,
    );
    expect(screen.getByText("La station se prépare.")).toBeInTheDocument();
  });

  it("état inconnu pendant le chargement, Indisponible en erreur", () => {
    const { unmount } = render(
      <HealthSection health={sante} scores={ressource(undefined)} now={0} />,
    );
    expect(screen.getByText("Vérification…")).toBeInTheDocument();
    expect(screen.queryByText("La station se prépare.")).toBeNull();
    unmount();
    render(
      <HealthSection
        health={sante}
        scores={{ data: undefined, error: "HTTP 500", retry: () => {} }}
        now={0}
      />,
    );
    expect(screen.getByText("Indisponible")).toBeInTheDocument();
  });
});
