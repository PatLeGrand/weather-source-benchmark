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
    expect(within(vues).getByRole("link", { name: "48 h" })).toHaveAttribute("href", "#previsions");
    expect(within(vues).getByRole("link", { name: "7 jours" })).toHaveAttribute("href", "#semaine");

    // Station en direct (observations)
    expect(await screen.findByText(/^Station (il y a|à l'instant|hors ligne)/)).toBeInTheDocument();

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

  it("vue 7 jours : journées locales", async () => {
    vi.stubGlobal("fetch", vi.fn());
    await renderMeteo("production", "1", "#semaine");
    const vue = await screen.findByRole("region", { name: "7 jours" });
    expect(within(vue).getByText("Auj.")).toBeInTheDocument();
    expect(within(vue).getAllByRole("img", { name: /^De .* à .*, les sources disent/ }).length).toBeGreaterThan(1);
  });

  it("vue Qui croire ? : % seulement si retenue avec IC, sinon égalité ou pas encore évaluée", async () => {
    vi.stubGlobal("fetch", vi.fn());
    await renderMeteo("production", "1", "#qui-croire");
    const vue = await screen.findByRole("region", { name: "Qui croire ?" });
    expect(within(vue).getByText(/84 % · erreur 0,9 °C \(IC 95 % 0,8 à 1\)/)).toBeInTheDocument();
    // Égalité du vent : GEM RDPS en tête (P 51 %), affichée comme telle, jamais comme retenue.
    expect(within(vue).getByText("Égalité · GEM RDPS en tête")).toBeInTheDocument();
    expect(
      within(vue).getByText("51 % de chances d'être la meilleure · écart non concluant"),
    ).toBeInTheDocument();
    expect(within(vue).getAllByText("Pas encore évaluée").length).toBeGreaterThan(0);
    expect(within(vue).queryByText(/pression/i)).not.toBeInTheDocument();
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
