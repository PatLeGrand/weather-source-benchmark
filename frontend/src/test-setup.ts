import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";

configure({ asyncUtilTimeout: 5000 });

// jsdom n'a pas de layout : Recharts avertit que le conteneur mesure 0x0. On ne masque que ce message.
const warn = console.warn.bind(console);
const error = console.error.bind(console);
const isChartSizeNoise = (args: unknown[]) =>
  typeof args[0] === "string" && args[0].includes("width(0) and height(0)");
beforeEach(() => {
  vi.spyOn(console, "warn").mockImplementation((...args) => {
    if (!isChartSizeNoise(args)) warn(...args);
  });
  vi.spyOn(console, "error").mockImplementation((...args) => {
    if (!isChartSizeNoise(args)) error(...args);
  });
});

// jsdom ne fournit ni matchMedia ni ResizeObserver (utilisés par useTheme et Recharts).
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
    onchange: null,
  }),
});
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
window.ResizeObserver = ResizeObserverStub;

afterEach(() => {
  cleanup();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});
