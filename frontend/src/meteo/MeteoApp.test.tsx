import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BANDEAU_VENT, MENTION_MEDIANE } from "./labels";

async function renderMeteo(
  mode: "production" | "development",
  viteMock = "",
) {
  vi.resetModules();
  vi.stubEnv("MODE", mode);
  vi.stubEnv("DEV", mode === "development");
  vi.stubEnv("PROD", mode === "production");
  vi.stubEnv("VITE_MOCK", viteMock);
  const { default: MeteoApp } = await import("./MeteoApp");
  return render(<MeteoApp />);
}

beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => null,
    setItem: () => {},
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("MeteoApp", () => {
  it("affiche les prévisions mock, le bandeau vent, a_part séparé et aucune pression", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await renderMeteo("production", "1");

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: /Météo à la station du Cégep de Sorel-Tracy/,
      }),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();

    // Mention permanente sur la médiane
    expect(screen.getByText(new RegExp(MENTION_MEDIANE))).toBeInTheDocument();

    // Bandeau vent présent (vitesse du vent et rafales)
    const bandeauxVent = screen.getAllByText(BANDEAU_VENT);
    expect(bandeauxVent.length).toBeGreaterThanOrEqual(2);

    // Section séparée « Autres sources (non classées) » pour a_part
    const sectionApart = screen.getByRole("region", {
      name: /Autres sources \(non classées\)/,
    });
    expect(
      within(sectionApart).getByText(
        /Sans heure d'émission, ces sources ne sont pas comparées/,
      ),
    ).toBeInTheDocument();
    expect(
      within(sectionApart).getAllByText("weatherapi/forecast").length,
    ).toBeGreaterThan(0);
    expect(
      within(sectionApart).getAllByText("openweathermap/forecast5").length,
    ).toBeGreaterThan(0);

    // Pas de pression ni de direction du vent
    expect(screen.queryByText(/pression/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/pressure_msl/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/direction du vent/i)).not.toBeInTheDocument();

    // Attributions obligatoires en pied de page
    expect(
      screen.getByRole("link", { name: "Weather data by Open-Meteo.com" }),
    ).toHaveAttribute("href", "https://open-meteo.com/");
    expect(
      screen.getByRole("link", { name: "Powered by WeatherAPI.com" }),
    ).toHaveAttribute("href", "https://www.weatherapi.com/");
    expect(
      screen.getByRole("link", { name: "OpenWeatherMap" }),
    ).toHaveAttribute("href", "https://openweathermap.org/");

    // Clic sur un point de température -> panneau « pourquoi » avec candidats et IC indisponible
    const tempSection = screen.getByRole("region", { name: "Température" });
    const hourButtons = within(tempSection).getAllByRole("listitem");
    fireEvent.click(hourButtons[0]);

    const whyPanel = within(tempSection).getByRole("region", {
      name: /Détail de fiabilité/,
    });
    expect(within(whyPanel).getByText(/P\(meilleur\) 84 %/)).toBeInTheDocument();
    expect(within(whyPanel).getByText("IC indisponible")).toBeInTheDocument();
  });

  it("affiche un état d'erreur réseau en production si fetch échoue", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("network")),
    );
    await renderMeteo("production");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Connexion impossible/,
    );
  });
});
