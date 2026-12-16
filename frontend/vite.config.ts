/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  base: "/",
  build: {
    rollupOptions: {
      input: {
        main: new URL("./index.html", import.meta.url).pathname,
        meteo: new URL("./meteo.html", import.meta.url).pathname,
      },
    },
  },
  server: { proxy: { "/api": "http://127.0.0.1:8001" } },
  test: {
    // Fuseau du navigateur fixé pour les tests (vérifié par data.test.ts).
    env: { TZ: "America/Toronto" },
    environment: "jsdom",
    testTimeout: 15000,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
