import { LIBELLES_THEME, type Theme } from "./useTheme";

const ICONES: Record<Theme, string> = { auto: "◐", light: "☀", dark: "☾" };

interface ThemeButtonProps {
  theme: Theme;
  cycle: () => void;
  /** Classe du bouton : `theme-button` (tableau de bord) par défaut. */
  className?: string;
  /** Pictogramme avant le libellé. */
  icone?: boolean;
}

/** Bascule Auto → Clair → Sombre, même libellé accessible dans les deux interfaces. */
export function ThemeButton({
  theme,
  cycle,
  className = "theme-button",
  icone = true,
}: ThemeButtonProps) {
  return (
    <button
      type="button"
      className={className}
      onClick={cycle}
      aria-label={`Thème : ${LIBELLES_THEME[theme]}. Changer le thème.`}
    >
      {icone && <span aria-hidden="true">{ICONES[theme]}</span>}
      <span>{LIBELLES_THEME[theme]}</span>
    </button>
  );
}
