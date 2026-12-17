import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Sante, Scores } from "../types";
import { ServiceLine, StationNote } from "./HealthSection";

const ressource = <T,>(data: T | undefined) => ({
  data,
  error: undefined,
  retry: () => {},
});

describe("StationNote", () => {
  it("station en service dès que des paires existent", () => {
    render(
      <StationNote
        scores={ressource<Scores>({
          disponible: true,
          raison: null,
          paires: 40,
          cellules: [],
        })}
      />,
    );
    expect(screen.getByText("La station est en service.")).toBeInTheDocument();
    expect(screen.queryByText("La station se prépare.")).toBeNull();
  });

  it("station en préparation sans observation", () => {
    render(
      <StationNote
        scores={ressource<Scores>({
          disponible: false,
          raison: "observations station non disponibles",
          paires: 0,
          cellules: [],
        })}
      />,
    );
    expect(screen.getByText("La station se prépare.")).toBeInTheDocument();
  });

  it("état inconnu pendant le chargement, Indisponible en erreur", () => {
    const { unmount } = render(<StationNote scores={ressource<Scores>(undefined)} />);
    expect(screen.getByText("Vérification…")).toBeInTheDocument();
    expect(screen.queryByText("La station se prépare.")).toBeNull();
    unmount();
    render(
      <StationNote
        scores={{ data: undefined, error: "HTTP 500", retry: () => {} }}
      />,
    );
    expect(screen.getByText("Indisponible")).toBeInTheDocument();
  });
});

describe("ServiceLine", () => {
  const sante = (statut: string, base = true): Sante => ({
    statut,
    base,
    derniere_collecte: "2026-12-16T22:00:00Z",
    derniere_normalisation: null,
    genere_le: null,
  });
  const now = Date.parse("2026-12-16T22:10:00Z");

  it("service opérationnel et fraîcheur de la collecte", () => {
    render(<ServiceLine health={ressource(sante("ok"))} now={now} />);
    expect(screen.getByText("Service opérationnel")).toBeInTheDocument();
    expect(screen.getByText("Mis à jour il y a 10 min")).toBeInTheDocument();
  });

  it("base indisponible, puis attente sans données", () => {
    const { unmount } = render(
      <ServiceLine health={ressource(sante("ok", false))} now={now} />,
    );
    expect(screen.getByText("Base de données indisponible")).toBeInTheDocument();
    unmount();
    render(<ServiceLine health={ressource<Sante>(undefined)} now={now} />);
    expect(screen.getByText("Santé en attente")).toBeInTheDocument();
  });
});
