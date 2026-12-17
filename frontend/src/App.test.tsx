import { act, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { Endpoints } from "./types";

const BADGE = "Données de démonstration";

async function renderApp(
  mode: "production" | "development",
  viteMock = "",
) {
  vi.resetModules();
  vi.stubEnv("MODE", mode);
  vi.stubEnv("DEV", mode === "development");
  vi.stubEnv("PROD", mode === "production");
  vi.stubEnv("VITE_MOCK", viteMock);
  const { default: App } = await import("./App");
  return render(<App />);
}

// Préchauffe la transformation d'App (Recharts) : le premier import est lent à froid.
beforeAll(async () => {
  await import("./App");
}, 60_000);
beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => null,
    setItem: () => {},
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("badge de données de démonstration", () => {
  it("apparaît en développement quand fetch échoue", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("network")),
    );
    await renderApp("development");
    expect(await screen.findByText(BADGE)).toBeInTheDocument();
  });

  it("apparaît en développement après un HTTP 5xx", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 503 })),
    );
    await renderApp("development");
    expect(await screen.findByText(BADGE)).toBeInTheDocument();
  });

  it("apparaît quand le mock est forcé (VITE_MOCK=1), sans appel fetch", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await renderApp("production", "1");
    expect(await screen.findByText(BADGE)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("n'apparaît pas en production avec des réponses valides", async () => {
    // Les corps des réponses sont fabriqués par le mock, mais servis via fetch.
    const { mock } = await import("./mock");
    const fetchMock = vi.fn(async (url: string) => {
      const [path, query = ""] = url.replace("/api/", "").split("?");
      const body = mock(
        path as keyof Endpoints,
        new URLSearchParams(query),
      );
      return new Response(JSON.stringify(body), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    // Le choix du lieu (Montréal) est dans l'onglet Prévisions.
    window.location.hash = "#previsions";
    await renderApp("production");
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(5));
    // Laisse les réponses se résoudre et le rendu se stabiliser.
    await waitFor(() =>
      expect(screen.getAllByText(/Montréal/).length).toBeGreaterThan(0),
    );
    expect(screen.queryByText(BADGE)).not.toBeInTheDocument();
  });

  it("n'apparaît pas en production quand fetch échoue (erreur, pas de mock)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("network")),
    );
    await renderApp("production");
    await waitFor(() =>
      expect(screen.getAllByText(/Connexion impossible/).length).toBeGreaterThan(
        0,
      ),
    );
    expect(screen.queryByText(BADGE)).not.toBeInTheDocument();
  });
});

describe("onglets", () => {
  const aller = async (id: string) => {
    await act(async () => {
      window.location.hash = id;
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
  };

  it("une section à la fois, onglet actif annoncé, scores avec leurs sélecteurs", async () => {
    vi.stubGlobal("fetch", vi.fn());
    await renderApp("production", "1");
    const nav = screen.getByRole("navigation", { name: "Sections du tableau de bord" });
    expect(within(nav).getByRole("link", { name: "Qui croire ?" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByRole("heading", { name: /Qui croire, ici/ })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Coulisses" })).toBeNull();

    await aller("#scores");
    expect(within(nav).getByRole("link", { name: "Scores" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.queryByRole("heading", { name: /Qui croire, ici/ })).toBeNull();
    expect(screen.getByRole("heading", { name: "Scores de fiabilité" })).toBeInTheDocument();
    expect(screen.getByLabelText("Variable")).toBeInTheDocument();
    expect(screen.getByLabelText("Horizon")).toBeInTheDocument();
    expect(screen.queryByLabelText("Lieu")).toBeNull();

    await aller("#coulisses");
    expect(screen.getByRole("heading", { name: "Coulisses" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Scores de fiabilité" })).toBeNull();
  });
});
