# Démo météo

React 18, TypeScript strict, Vite et Recharts. Aucune ressource externe : Inter et Doto
sont embarquées (`@fontsource`, OFL-1.1).

Socle commun aux deux pages dans `src/ui/` : polices, jetons de style « Points » (clair et
sombre), base CSS, thème partagé (`useTheme`, clé `wsb-theme`) et composants (`ThemeButton`,
`DemoBadge`, `State`, `Status`). Chaque entrée importe `src/ui/index.css` en premier.

```sh
bun x npm@10.9.2 --prefix frontend ci
bun x npm@10.9.2 --prefix frontend run dev
```

Vite transmet `/api` à `http://127.0.0.1:8001`, sans modifier le préfixe.
Les heures de l’API restent en UTC ; l’affichage utilise le fuseau du navigateur.

## Démonstration sans API

```sh
bun x npm@10.9.2 --prefix frontend run dev:mock
```

Disponible sur http://localhost:5173 (port strict), également via la configuration
`frontend-mock` de `.claude/launch.json`. Le mode Vite `mock` ou `VITE_MOCK=1`
active les données déterministes générées côté client. En développement, un échec
réseau ou HTTP ≥ 500 déclenche aussi le mock pour l’endpoint concerné. Un badge
signale toute utilisation de données de démonstration. Aucun repli automatique
n’est effectué dans le build de production ; HTTP 4xx et réponses invalides restent
visibles comme états d’erreur.

## Vérification et build

```sh
bun x npm@10.9.2 --prefix frontend run lint
bun x npm@10.9.2 --prefix frontend run typecheck
bun x npm@10.9.2 --prefix frontend test
bun x npm@10.9.2 --prefix frontend run build
bun x npm@10.9.2 --prefix frontend run preview
```

Le job CI `frontend` (`.github/workflows/ci.yml`) exécute `npm ci`, lint, typecheck, tests (Vitest, fuseau fixé à
America/Toronto) et build avec Node 22.23.5 épinglé, et échoue sur toute erreur.

Le build est généré dans `frontend/dist/`, avec `base: '/'`. Pour un build mock :
`VITE_MOCK=1 bun x npm@10.9.2 --prefix frontend run build`.
Le serveur de production doit servir `/api` séparément (le proxy est réservé au dev).
Les scores restent en attente des observations de la station ; les écarts affichés
entre prévisions sont uniquement descriptifs.

## Page météo PWA (`meteo.html`)

Une seconde entrée Vite (`/meteo.html`) affiche les prévisions 48 h de `sta-01` à partir de
`GET /api/meteo`, en heure de `America/Toronto`, avec le détail de fiabilité au clic sur chaque
heure et une section séparée pour les sources non comparées. La page est installable sur Android
(`manifest.webmanifest`, icônes locales et `sw-meteo.js` en production, sans mise en cache de
`/api/`). En mode mock (`dev:mock`), elle est accessible sur `http://localhost:5173/meteo.html`.
