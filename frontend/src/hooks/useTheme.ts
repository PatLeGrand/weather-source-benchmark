import { useEffect, useState } from "react";

export type Theme = "auto" | "light" | "dark";
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => {
    try {
      const saved = localStorage.getItem("wsb-theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      /* Stockage facultatif. */
    }
    return "auto";
  });
  useEffect(() => {
    const query = matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      document.documentElement.dataset.theme =
        theme === "auto" ? (query.matches ? "dark" : "light") : theme;
    };
    apply();
    query.addEventListener("change", apply);
    try {
      localStorage.setItem("wsb-theme", theme);
    } catch {
      /* Navigation privée. */
    }
    return () => query.removeEventListener("change", apply);
  }, [theme]);
  return {
    theme,
    cycle: () =>
      setTheme(
        theme === "auto" ? "light" : theme === "light" ? "dark" : "auto",
      ),
  };
}
