import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Mode = "production" | "development" | "mock";

/** Réévalue `api.ts` avec l'environnement Vite demandé (forcedMock est calculé à l'import). */
async function load(mode: Mode, viteMock = "") {
  vi.resetModules();
  vi.stubEnv("MODE", mode);
  vi.stubEnv("DEV", mode !== "production");
  vi.stubEnv("PROD", mode === "production");
  vi.stubEnv("VITE_MOCK", viteMock);
  return import("./api");
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.restoreAllMocks();
});

const SANTE = {
  statut: "degrade",
  base: false,
  derniere_collecte: null,
  derniere_normalisation: null,
  genere_le: null,
};

describe("production", () => {
  it("propage l'échec réseau sans mock", async () => {
    const { api, mockStore } = await load("production");
    fetchMock.mockRejectedValue(new TypeError("network"));
    await expect(api("sources")).rejects.toThrow(/Connexion impossible/);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("signale HTTP 404", async () => {
    const { api, mockStore } = await load("production");
    fetchMock.mockResolvedValue(json({}, 404));
    await expect(api("sources")).rejects.toThrow(/HTTP 404/);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("signale HTTP 500 sans mock", async () => {
    const { api, mockStore } = await load("production");
    fetchMock.mockResolvedValue(json({}, 500));
    await expect(api("lieux")).rejects.toThrow(/HTTP 500/);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("retourne le corps JSON de /sante en 503", async () => {
    const { api, mockStore } = await load("production");
    fetchMock.mockResolvedValue(json(SANTE, 503));
    await expect(api("sante")).resolves.toEqual(SANTE);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("traite un 503 de /sante sans JSON valide comme une erreur", async () => {
    const { api, mockStore } = await load("production");
    fetchMock.mockResolvedValue(new Response("<html>", { status: 503 }));
    await expect(api("sante")).rejects.toThrow(/HTTP 503/);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("appelle /api/<endpoint> avec les paramètres", async () => {
    const { api } = await load("production");
    fetchMock.mockResolvedValue(json([]));
    await api("lieux", new URLSearchParams({ a: "1" }));
    expect(fetchMock).toHaveBeenCalledWith("/api/lieux?a=1", {
      signal: undefined,
    });
  });
});

describe("développement", () => {
  it("bascule sur le mock après un échec réseau et notifie", async () => {
    const { api, mockStore } = await load("development");
    const listener = vi.fn();
    mockStore.subscribe(listener);
    fetchMock.mockRejectedValue(new TypeError("network"));
    const lieux = await api("lieux");
    expect(lieux.length).toBeGreaterThan(0);
    expect(mockStore.getSnapshot()).toBe(true);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("bascule sur le mock après un HTTP 5xx", async () => {
    const { api, mockStore } = await load("development");
    const listener = vi.fn();
    mockStore.subscribe(listener);
    fetchMock.mockResolvedValue(json({}, 502));
    const variables = await api("variables");
    expect(variables.length).toBeGreaterThan(0);
    expect(mockStore.getSnapshot()).toBe(true);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("ne bascule pas sur le mock pour un HTTP 4xx", async () => {
    const { api, mockStore } = await load("development");
    fetchMock.mockResolvedValue(json({}, 404));
    await expect(api("lieux")).rejects.toThrow(/HTTP 404/);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("retourne le corps JSON de /sante en 503", async () => {
    const { api, mockStore } = await load("development");
    fetchMock.mockResolvedValue(json(SANTE, 503));
    await expect(api("sante")).resolves.toEqual(SANTE);
    expect(mockStore.getSnapshot()).toBe(false);
  });

  it("ne bascule pas sur le mock quand la requête est annulée", async () => {
    const { api, mockStore } = await load("development");
    const controller = new AbortController();
    controller.abort();
    fetchMock.mockRejectedValue(new DOMException("aborted", "AbortError"));
    await expect(
      api("lieux", new URLSearchParams(), controller.signal),
    ).rejects.toThrow();
    expect(mockStore.getSnapshot()).toBe(false);
  });
});

describe("mock forcé", () => {
  it.each([
    ["MODE=mock", "mock", ""],
    ["VITE_MOCK=1", "production", "1"],
  ] as const)("%s : aucun appel fetch", async (_label, mode, viteMock) => {
    const { api, mockStore } = await load(mode, viteMock);
    const lieux = await api("lieux");
    expect(lieux.length).toBeGreaterThan(0);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(mockStore.getSnapshot()).toBe(true);
  });
});
