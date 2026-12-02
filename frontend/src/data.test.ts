import { describe, expect, it } from "vitest";
import { local, utc } from "./data";

// Le fuseau America/Toronto est fixé dans vite.config.ts.
const hourOf = (text: string) => Number(/(\d{1,2})\D+\d{2}/.exec(text)?.[1]);

describe("fuseau de test", () => {
  it("est America/Toronto", () => {
    expect(Intl.DateTimeFormat().resolvedOptions().timeZone).toBe(
      "America/Toronto",
    );
  });
});

describe("local()", () => {
  it("convertit une heure UTC en heure locale d'hiver (UTC-5)", () => {
    expect(hourOf(local("2026-01-15T18:00:00Z"))).toBe(13);
  });

  it("convertit une heure UTC en heure locale d'été (UTC-4)", () => {
    expect(hourOf(local("2026-07-15T18:00:00Z"))).toBe(14);
  });

  it("passe au jour précédent quand l'heure locale recule", () => {
    const text = local("2026-01-15T02:30:00Z", true);
    expect(text).toContain("14");
    expect(text).toContain("21");
  });
});

describe("utc()", () => {
  it("reste en UTC malgré le fuseau local", () => {
    expect(utc("2026-01-15T18:00:00Z")).toBe("2026-01-15 18:00 UTC");
    expect(utc("2026-07-15T18:00:00Z")).toBe("2026-07-15 18:00 UTC");
  });
});
