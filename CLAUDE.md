# weather-source-benchmark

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

## État
Phase 0 — cadrage. Pas encore de code.
