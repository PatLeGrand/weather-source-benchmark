import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Source, Station } from "../types";
import { SourcesSection } from "./SourcesSection";

const ressource = <T,>(data: T | undefined, error?: string) => ({
  data,
  error,
  retry: () => {},
});

const station: Station = {
  code: "sta-01",
  nom: "Station du Cégep",
  source: "wu-pws/ISOREL43",
  mise_en_service: "2026-11-26",
  statut: "ok",
  derniere_collecte: "2026-12-11T22:55:00Z",
  derniere_observation: "2026-12-11T22:00:00Z",
  completude_24h: 95.8,
};

const source: Source = {
  id: "open-meteo/gfs_global",
  nom: "Open-Meteo - GFS",
  statut: "ok",
  derniere_collecte: "2026-12-11T22:00:00Z",
  appels_24h: 24,
  incidents_24h: 0,
  completude_24h: 100,
};

const now = Date.parse("2026-12-11T23:00:00Z");

describe("SourcesSection", () => {
  it("affiche la station en premier, puis les fournisseurs", () => {
    render(
      <SourcesSection
        sources={ressource([source])}
        stations={ressource([station])}
        now={now}
      />,
    );
    const cartes = screen.getAllByRole("article");
    expect(cartes).toHaveLength(2);
    const carte = within(cartes[0]);
    expect(carte.getByText("Station du Cégep")).toBeInTheDocument();
    expect(carte.getByText("À jour")).toBeInTheDocument();
    expect(carte.getByText("wu-pws/ISOREL43")).toBeInTheDocument();
    expect(carte.getByText("En service depuis le 26 nov. 2026")).toBeInTheDocument();
    expect(carte.getByRole("meter")).toHaveAttribute("aria-valuenow", "95.8");
    expect(within(cartes[1]).getByText("Open-Meteo - GFS")).toBeInTheDocument();
  });

  it("station sans observation : statut inconnu et heure absente", () => {
    render(
      <SourcesSection
        sources={ressource([source])}
        stations={ressource([
          {
            ...station,
            statut: "inconnu",
            derniere_observation: null,
            completude_24h: null,
          },
        ])}
        now={now}
      />,
    );
    const carte = within(screen.getAllByRole("article")[0]);
    expect(carte.getByText("Inconnu")).toBeInTheDocument();
    expect(carte.getByText("Aucune heure observée")).toBeInTheDocument();
    expect(carte.getAllByText("Non disponible").length).toBeGreaterThan(0);
  });

  it("mise en service future ou inconnue", () => {
    const { unmount } = render(
      <SourcesSection
        sources={ressource([source])}
        stations={ressource([
          { ...station, statut: "inconnu", mise_en_service: "2026-12-12" },
        ])}
        now={now}
      />,
    );
    expect(
      screen.getByText("Mise en service prévue le 12 déc. 2026"),
    ).toBeInTheDocument();
    unmount();
    render(
      <SourcesSection
        sources={ressource([source])}
        stations={ressource([
          { ...station, statut: "inconnu", mise_en_service: null },
        ])}
        now={now}
      />,
    );
    expect(
      screen.getByText("Date de mise en service inconnue"),
    ).toBeInTheDocument();
  });

  it("une erreur sur les stations ne masque pas les fournisseurs", () => {
    render(
      <SourcesSection
        sources={ressource([source])}
        stations={ressource<Station[]>(undefined, "HTTP 503")}
        now={now}
      />,
    );
    const cartes = screen.getAllByRole("article");
    expect(cartes).toHaveLength(1);
    expect(within(cartes[0]).getByText("Open-Meteo - GFS")).toBeInTheDocument();
  });
});
