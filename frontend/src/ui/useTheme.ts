import { useEffect, useState } from "react";

export type Theme = "auto" | "light" | "dark";

export const LIBELLES_THEME: Record<Theme, string> = {
  auto: "Auto",
  light: "Clair",
  dark: "Sombre",
};

/** Clé partagée : le choix vaut pour le tableau de bord et l'appli météo. */
const CLE = "wsb-theme";

/** Thème « auto » (suit le système), « light » ou « dark », posé dans `data-theme`. */
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => {
    try {
      const saved = localStorage.getItem(CLE);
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
      localStorage.setItem(CLE, theme);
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
