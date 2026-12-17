import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BANDEAU_VENT, MENTION_MEDIANE } from "./labels";

async function renderMeteo(
  mode: "production" | "development",
  viteMock = "",
  hash = "",
) {
  vi.resetModules();
  vi.stubEnv("MODE", mode);
  vi.stubEnv("DEV", mode === "development");
  vi.stubEnv("PROD", mode === "production");
  vi.stubEnv("VITE_MOCK", viteMock);
  window.location.hash = hash;
  const { default: MeteoApp } = await import("./MeteoApp");
  return render(<MeteoApp />);
}

beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => null,
    setItem: () => {},
  });
  vi.stubGlobal("matchMedia", () => ({
    matches: true,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("MeteoApp", () => {
  it("vue Maintenant : titre, navigation des vues, thème, attributions, aucune pression", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await renderMeteo("production", "1", "#maintenant");

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: /Météo à la station du Cégep de Sorel-Tracy/,
      }),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(await screen.findByRole("region", { name: "Maintenant" })).toBeInTheDocument();

    const vues = screen.getByRole("navigation", { name: "Vues" });
    expect(within(vues).getByRole("link", { name: "Maintenant" })).toHaveAttribute("aria-current", "page");
    expect(within(vues).getByRole("link", { name: "Prévisions" })).toHaveAttribute("href", "#previsions");

    // Bascule de thème : auto → clair
    fireEvent.click(screen.getByRole("button", { name: /Thème : Auto/ }));
    expect(screen.getByRole("button", { name: /Thème : Clair/ })).toBeInTheDocument();
    expect(document.documentElement.dataset.theme).toBe("light");

    expect(screen.queryByText(/pression/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/direction du vent/i)).not.toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Weather data by Open-Meteo.com" }),
    ).toHaveAttribute("href", "https://open-meteo.com/");
    expect(
      screen.getByRole("link", { name: "Powered by WeatherAPI.com" }),
    ).toHaveAttribute("href", "https://www.weatherapi.com/");
    expect(
      screen.getByRole("link", { name: "OpenWeatherMap" }),
    ).toHaveAttribute("href", "https://openweathermap.org/");
  });

  it("vue Prévisions : mention médiane et panneau « pourquoi » avec IC", async () => {
    vi.stubGlobal("fetch", vi.fn());
    await renderMeteo("production", "1", "#previsions:temperature_2m");

    const tempSection = await screen.findByRole("region", { name: "Température" });
    expect(screen.getByText(new RegExp(MENTION_MEDIANE))).toBeInTheDocument();
    fireEvent.click(within(tempSection).getAllByRole("listitem")[0]);
    const whyPanel = within(tempSection).getByRole("region", {
      name: /Détail de fiabilité/,
    });
    expect(within(whyPanel).getByText(/P\(meilleur\) 84 %/)).toBeInTheDocument();
    expect(within(whyPanel).getByText("IC indisponible")).toBeInTheDocument();
  });

  it("vue Prévisions du vent : bandeau d'avertissement", async () => {
    vi.stubGlobal("fetch", vi.fn());
    await renderMeteo("production", "1", "#previsions:wind_speed_10m");
    expect(await screen.findByText(BANDEAU_VENT)).toBeInTheDocument();
  });

  it("vue Sources : a_part dans une section séparée", async () => {
    vi.stubGlobal("fetch", vi.fn());
    await renderMeteo("production", "1", "#sources");
    const sectionApart = await screen.findByRole("region", {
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
