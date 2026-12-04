import { useEffect, useState } from "react";
import { api } from "../api";
import type { Endpoints } from "../types";

export type Resource<K extends keyof Endpoints> = ReturnType<
  typeof useResource<K>
>;

export function useResource<K extends keyof Endpoints>(
  endpoint: K,
  query = "",
) {
  const [attempt, setAttempt] = useState(0);
  const key = `${endpoint}?${query}:${attempt}`;
  const [state, setState] = useState<{
    key: string;
    data?: Endpoints[K];
    error?: string;
  }>({ key: "" });
  useEffect(() => {
    const controller = new AbortController();
    void api(endpoint, new URLSearchParams(query), controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setState({ key, data });
      },
      (error) => {
        if (!controller.signal.aborted)
          setState({
            key,
            error:
              error instanceof Error
                ? error.message
                : "Impossible de charger les données.",
          });
      },
    );
    return () => controller.abort();
  }, [endpoint, query, key]);
  return {
    data: state.key === key ? state.data : undefined,
    error: state.key === key ? state.error : undefined,
    retry: () => setAttempt((value) => value + 1),
  };
}
