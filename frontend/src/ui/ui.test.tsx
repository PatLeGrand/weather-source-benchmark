import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DemoBadge } from "./DemoBadge";
import { State } from "./State";
import { Status } from "./Status";
import { ThemeButton } from "./ThemeButton";
import { useTheme } from "./useTheme";

function Bascule({ icone }: { icone?: boolean }) {
  const { theme, cycle } = useTheme();
  return <ThemeButton theme={theme} cycle={cycle} icone={icone} />;
}

/** matchMedia simulé dont on peut changer la préférence système en cours de test. */
function systeme(sombre: boolean) {
  let ecouteur: (() => void) | undefined;
  const requete = {
    matches: sombre,
    addEventListener: (_: string, f: () => void) => (ecouteur = f),
    removeEventListener: () => (ecouteur = undefined),
  };
  vi.stubGlobal("matchMedia", () => requete);
  return {
    basculer(valeur: boolean) {
      requete.matches = valeur;
      ecouteur?.();
    },
  };
}

describe("socle commun", () => {
  beforeEach(() => {
    localStorage.removeItem("wsb-theme");
    delete document.documentElement.dataset.theme;
  });
  afterEach(() => vi.unstubAllGlobals());

  it("useTheme : reprend le choix stocké", () => {
    localStorage.setItem("wsb-theme", "dark");
    render(<Bascule />);
    expect(screen.getByRole("button", { name: /Thème : Sombre/ })).toBeInTheDocument();
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("useTheme : « Auto » suit le système, y compris quand il change", () => {
    const s = systeme(true);
    render(<Bascule />);
    expect(document.documentElement.dataset.theme).toBe("dark");
    act(() => s.basculer(false));
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("ThemeButton : Auto → Clair → Sombre → Auto, data-theme et stockage partagés", () => {
    render(<Bascule />);
    fireEvent.click(screen.getByRole("button", { name: "Thème : Auto. Changer le thème." }));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(localStorage.getItem("wsb-theme")).toBe("light");
    fireEvent.click(screen.getByRole("button", { name: /Thème : Clair/ }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.click(screen.getByRole("button", { name: /Thème : Sombre/ }));
    expect(screen.getByRole("button", { name: /Thème : Auto/ })).toBeInTheDocument();
    expect(localStorage.getItem("wsb-theme")).toBe("auto");
  });

  it("ThemeButton sans pictogramme : libellé seul", () => {
    render(<Bascule icone={false} />);
    expect(screen.getByRole("button", { name: /Thème/ }).textContent).toMatch(
      /^(Auto|Clair|Sombre)$/,
    );
  });

  it("State : chargement, vide et erreur avec Réessayer, dans les deux variantes", () => {
    const retry = vi.fn();
    const { rerender } = render(<State />);
    expect(screen.getByRole("status")).toHaveTextContent("Chargement des données…");
    rerender(<State variant="points" empty="Rien." />);
    expect(screen.getByRole("status")).toHaveClass("meteo-state");
    expect(screen.getByText("Rien.").tagName).toBe("P");
    rerender(<State error="Panne" retry={retry} />);
    expect(screen.getByRole("alert")).toHaveClass("state", "state-error");
    fireEvent.click(screen.getByRole("button", { name: "Réessayer" }));
    expect(retry).toHaveBeenCalledOnce();
    rerender(<State variant="points" error="Panne" retry={retry} />);
    expect(screen.getByRole("alert")).toHaveAttribute("class", "meteo-state");
    expect(screen.getByRole("button", { name: "Réessayer" })).toHaveClass("meteo-btn");
  });

  it("Status : libellés par défaut, libellé imposé et classe du statut", () => {
    const { rerender, container } = render(<Status status="ok" />);
    expect(container.firstChild).toHaveClass("status", "ok");
    expect(container).toHaveTextContent("À jour");
    rerender(<Status status="retard" />);
    expect(container).toHaveTextContent("En retard");
    rerender(<Status status="erreur" />);
    expect(container).toHaveTextContent("Incident");
    rerender(<Status status="inconnu" label="En service" />);
    expect(container.firstChild).toHaveClass("status", "inconnu");
    expect(container).toHaveTextContent("En service");
  });

  it("DemoBadge : affiché seulement avec des données de démonstration", () => {
    const { rerender, container } = render(<DemoBadge visible={false} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<DemoBadge visible />);
    expect(screen.getByText("Données de démonstration")).toHaveClass("demo-badge");
  });
});
