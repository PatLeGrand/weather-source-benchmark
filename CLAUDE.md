# Truthcast (dépôt weather-source-benchmark)

Plateforme qui détermine, par zone et par variable, quelle source de prévision météo est la
plus fiable face à des observations de stations locales.

- Architecture détaillée (référence de travail pour Claude) : `.claude/architecture-reference.md`
- Résumé destiné à l'équipe : `docs/architecture.md`

## Documentation pour l'équipe
L'équipe veut des documents **brefs et rapides à lire**. Les détails techniques restent dans
`.claude/` ; les docs dans `docs/` et le README tiennent sur une page.

## Règles absolues
- Tout en UTC.
- Archive brute immuable, jamais de suppression de données (flag QC à la place).
- Aucun LLM dans le calcul des erreurs, des scores ou la sélection des fournisseurs.
- Aucune conclusion de classement sans intervalle de confiance.
- Aucune clé d'API dans le dépôt.

## Workflow agentique (session principale = Opus, orchestrateur)
Agents dans `.claude/agents/`, tous en effort moyen.

1. **Analyser** la tâche, la découper en sous-tâches et classer chacune : *courante* ou *délicate*.
2. **Scout** (`scout`, Haiku) d'abord dès qu'il faut localiser du code ou de la doc.
3. **Courante** → `implementer` (Sonnet) avec un brief autonome : objectif, fichiers, contraintes,
   critère de fin. Sous-tâches indépendantes → agents en parallèle, jamais sur les mêmes fichiers.
4. **Délicate** → Opus la traite lui-même. Est délicat : statistiques et scores (IC, bootstrap,
   HAC), sélection des fournisseurs, schéma de base et migrations, QC et immutabilité de
   l'archive, gestion du temps/UTC, sécurité et secrets, toute décision d'architecture.
5. **Review** (`reviewer`, Sonnet) après chaque changement de code, y compris ceux d'Opus.
   `CHANGEMENTS REQUIS` → renvoyer à l'auteur, puis nouvelle review (2 tours max, ensuite
   Opus tranche et informe l'utilisateur).
6. Opus vérifie le résultat final et le résume ; il ne commit que sur demande.

Tâche triviale (une ligne, une question) : Opus la fait directement, sans délégation.

## Branches et PR
Skill `branches-pr` : une branche par feature tirée de `develop`, PR vers `develop` fusionnée
en squash, release `develop → main` en merge commit.
Skill `kanban` : l'orchestrateur déplace la carte de l'issue selon l'avancement et se
l'attribue dès qu'il code dessus.

## Structure et commandes
- `src/wsb/` : CLI, ingestion, fournisseurs, stations, archive et base.
- `tests/` : tests ; `migrations/` : Alembic ; `config/` : configuration.
- `docs/` : documentation courte ; `.claude/` : agents, skills et hooks.
- Installation : `uv sync --group dev`.
- Vérification : `make lint`, `make typecheck`, `make test`.
- Base locale : `make up`, `make migrate`, `make seed`.

## Tests et protections
Toute métrique est testée contre une valeur de référence connue.
Les hooks dans `.claude/hooks/` protègent `data/raw/` et les fichiers de secrets.
Le garde shell refuse conservativement toute référence explicite à ces chemins,
y compris en lecture ; utiliser l'outil Read pour consulter un fichier protégé.
Les changements de répertoire et expansions shell sont aussi refusés par prudence.
Après édition d'un `.py`, le hook lance `ruff check` et `mypy` sans modifier les fichiers.
Ces gardes sont une défense locale, pas une sandbox contre du code arbitraire.
