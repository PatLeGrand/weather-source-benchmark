import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

async function renderMeteo(hash: string) {
  vi.resetModules();
  vi.stubEnv("MODE", "production");
  vi.stubEnv("DEV", false);
  vi.stubEnv("PROD", true);
  vi.stubEnv("VITE_MOCK", "1");
  window.location.hash = hash;
  const { default: MeteoApp } = await import("./MeteoApp");
  return render(<MeteoApp />);
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe("MeteoApp (Points)", () => {
  it("Ici : lieu, fraîcheur, arc des heures, tuiles et mention des données d'exemple", async () => {
    await renderMeteo("#ici");
    expect(await screen.findByRole("heading", { level: 1, name: "Sorel-Tracy" })).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("Données d'exemple");
    expect(screen.getByText(/^Station /)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Choisir une heure" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Maint\./ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("link", { name: /^Vent / })).toHaveAttribute("href", "#vent");
    expect(screen.getByRole("group", { name: /^Humidité / })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/pression|direction/i);
    expect(screen.getByRole("navigation", { name: "Navigation principale" })).toBeInTheDocument();
  });

  it("Qui croire ? : pourcentage seulement avec selected + IC, égalité et pas encore évaluée", async () => {
    await renderMeteo("#sources");
    expect(await screen.findByRole("heading", { level: 1, name: "Qui croire ?" })).toBeInTheDocument();
    // Température : retenue à 84 % (mock) avec son IC.
    expect(screen.getByText(/84 % · erreur 0,9 °C \(0,8 à 1\)/)).toBeInTheDocument();
    // Vent : égalité, jamais de pourcentage.
    expect(screen.getByText("Égalité entre 2 sources")).toBeInTheDocument();
    // Point de rosée : insufficient_data.
    expect(screen.getAllByText("Pas encore évaluée").length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toMatch(/pression/i);
  });

  it("Vent : barres MAE + IC, égalité annoncée sans pourcentage", async () => {
    await renderMeteo("#vent");
    expect(await screen.findByText(/Erreur moyenne · 90 jours/)).toBeInTheDocument();
    expect(screen.getAllByRole("img", { name: /erreur moyenne .* de .* à / }).length).toBe(2);
    expect(screen.getByText(/^Égalité entre/)).toBeInTheDocument();
    expect(screen.queryByText(/chances d'être la meilleure/)).not.toBeInTheDocument();
  });

  it("Semaine : 7 jours locaux", async () => {
    await renderMeteo("#semaine");
    expect(await screen.findByRole("heading", { level: 1, name: "7 jours" })).toBeInTheDocument();
    expect(screen.getByText("Auj.")).toBeInTheDocument();
  });
});
