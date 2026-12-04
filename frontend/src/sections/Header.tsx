import type { Theme } from "../hooks/useTheme";

interface HeaderProps {
  isMock: boolean;
  theme: Theme;
  cycle: () => void;
}

export function Header({ isMock, theme, cycle }: HeaderProps) {
  return (
    <header className="header">
      <div className="header-inner">
        <a className="brand" href="#">
          <span className="brand-icon" aria-hidden="true">
            ⌁
          </span>
          <span>
            weather-source-benchmark<small>OBSERVATOIRE MÉTÉO LOCAL</small>
          </span>
        </a>
        <div className="header-actions">
          {isMock && (
            <span className="demo-badge">Données de démonstration</span>
          )}
          <button
            className="theme-button"
            onClick={cycle}
            aria-label={`Thème ${theme === "auto" ? "automatique" : theme === "light" ? "clair" : "sombre"}. Changer le thème.`}
          >
            <span aria-hidden="true">
              {theme === "dark" ? "☾" : theme === "light" ? "☀" : "◐"}
            </span>
            <span>
              {theme === "auto"
                ? "Auto"
                : theme === "light"
                  ? "Clair"
                  : "Sombre"}
            </span>
          </button>
        </div>
      </div>
    </header>
  );
}
