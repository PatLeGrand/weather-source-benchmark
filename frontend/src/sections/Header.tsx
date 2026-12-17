import { DemoBadge } from "../ui/DemoBadge";
import { ThemeButton } from "../ui/ThemeButton";
import type { Theme } from "../ui/useTheme";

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
          <DemoBadge visible={isMock} />
          <ThemeButton theme={theme} cycle={cycle} />
        </div>
      </div>
    </header>
  );
}
