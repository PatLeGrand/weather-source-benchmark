import { mock } from "./mock";
import type { Endpoints } from "./types";

export const forcedMock =
  import.meta.env.MODE === "mock" || import.meta.env.VITE_MOCK === "1";
let usingMock = forcedMock;
const listeners = new Set<() => void>();
export const mockStore = {
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
  getSnapshot: () => usingMock,
};
function markMock() {
  usingMock = true;
  listeners.forEach((listener) => listener());
}

export async function api<K extends keyof Endpoints>(
  endpoint: K,
  params = new URLSearchParams(),
  signal?: AbortSignal,
): Promise<Endpoints[K]> {
  if (forcedMock) return mock(endpoint, params);
  let response: Response;
  try {
    response = await fetch(
      `/api/${endpoint}${params.size ? `?${params}` : ""}`,
      { signal },
    );
  } catch (error) {
    if (signal?.aborted) throw error;
    if (import.meta.env.DEV) {
      markMock();
      return mock(endpoint, params);
    }
    throw new Error(
      "Connexion impossible. Vérifiez que le service météo est accessible.",
    );
  }
  // /api/sante répond 503 avec un corps JSON décrivant l'état dégradé : c'est une donnée.
  if (endpoint === "sante" && response.status === 503) {
    try {
      return (await response.json()) as Endpoints[K];
    } catch {
      /* Corps absent (ex. proxy) : traité comme une erreur ci-dessous. */
    }
  }
  if (!response.ok) {
    if (import.meta.env.DEV && response.status >= 500) {
      markMock();
      return mock(endpoint, params);
    }
    throw new Error(
      `Données indisponibles (HTTP ${response.status}). Réessayez dans un instant.`,
    );
  }
  return response.json() as Promise<Endpoints[K]>;
}
