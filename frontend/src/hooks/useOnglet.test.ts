import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ongletDuHash, useOnglet } from "./useOnglet";

afterEach(() => {
  window.location.hash = "";
});

describe("onglets du tableau de bord", () => {
  it("lit l'onglet dans l'adresse ; sans ancre : Qui croire ?", () => {
    expect(ongletDuHash("")).toBe("verdict");
    expect(ongletDuHash("#")).toBe("verdict");
    expect(ongletDuHash("#scores")).toBe("scores");
    expect(ongletDuHash("#coulisses")).toBe("coulisses");
    // Autre ancre (lien d'évitement…) : l'onglet ne change pas.
    expect(ongletDuHash("#contenu")).toBeNull();
  });

  it("suit l'adresse : changement d'ancre et retour arrière", async () => {
    const { result } = renderHook(() => useOnglet());
    expect(result.current).toBe("verdict");
    await act(async () => {
      window.location.hash = "#previsions";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current).toBe("previsions");
    await act(async () => {
      window.location.hash = "#contenu";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current).toBe("previsions");
    await act(async () => {
      window.location.hash = "";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(result.current).toBe("verdict");
  });
});
