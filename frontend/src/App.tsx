import { useEffect, useState, useSyncExternalStore } from "react";
import { mockStore } from "./api";
import { leadBinForHorizon } from "./data";
import { useForecastView } from "./hooks/useForecastView";
import { useResource } from "./hooks/useResource";
import { useTheme } from "./ui/useTheme";
import { DisagreementSection } from "./sections/DisagreementSection";
import { ForecastSection } from "./sections/ForecastSection";
import { Footer } from "./sections/Footer";
import { Header } from "./sections/Header";
import { StationNote } from "./sections/HealthSection";
import { PipelineSection } from "./sections/PipelineSection";
import { ScoresSection } from "./sections/ScoresSection";
import { SourcesSection } from "./sections/SourcesSection";
import { VerdictSection } from "./sections/VerdictSection";
import { FENETRE_VERDICT } from "./verdict";

export default function App() {
  const { theme, cycle } = useTheme();
  const isMock = useSyncExternalStore(
    mockStore.subscribe,
    mockStore.getSnapshot,
  );
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const interval = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(interval);
  }, []);
  const health = useResource("sante");
  const sources = useResource("sources");
  const stations = useResource("stations");
  const places = useResource("lieux");
  const variables = useResource("variables");
  const view = useForecastView(places.data, variables.data, sources.data);
  // Verdict : dernières décisions sur 90 jours, toutes variables et tranches.
  const verdict = useResource("selections", `fenetre=${FENETRE_VERDICT}`);
  // Scores et décisions : variable et tranche d'échéance de l'horizon choisi.
  const scoresQuery = new URLSearchParams({
    variable: view.variable,
    lead_bin: leadBinForHorizon(view.heures),
  }).toString();
  const scores = useResource("scores", scoresQuery);
  const selections = useResource("selections", scoresQuery);
  // État global de la station et des scores : sans filtre de variable ni d'échéance,
  // pour ne pas dépendre de la vue choisie (fenêtre cumul : réponse plus légère).
  const etatScores = useResource("scores", "fenetre=cumul");

  return (
    <>
      <a className="skip-link" href="#verdict-title">
        Aller au verdict
      </a>
      <Header isMock={isMock} theme={theme} cycle={cycle} />
      <main>
        <VerdictSection
          selections={verdict}
          variables={variables}
          health={health}
          now={now}
          names={view.names}
        />

        <ForecastSection
          view={view}
          places={places}
          variables={variables}
          now={now}
        />

        <div className="insights-grid insights-grid-single">
          <DisagreementSection view={view} now={now} />
        </div>

        <ScoresSection
          scores={scores}
          selections={selections}
          variable={view.variable}
          heures={view.heures}
          names={view.names}
        />

        <section className="coulisses" aria-labelledby="coulisses-title">
          <div className="coulisses-intro">
            <h2 id="coulisses-title">Coulisses</h2>
            <p className="muted">
              Collecte des sources, station de référence et chaîne de traitement.
            </p>
          </div>
          <StationNote scores={etatScores} />
          <SourcesSection sources={sources} stations={stations} now={now} />
          <PipelineSection sources={sources} scores={etatScores} />
        </section>
      </main>
      <Footer />
    </>
  );
}
