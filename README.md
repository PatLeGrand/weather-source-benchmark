# weather-source-benchmark

Plateforme de comparaison et de sélection de sources météorologiques.

**Objectif** : déterminer, pour une zone géographique donnée et pour chaque variable
météorologique, quelle source de prévision est la plus fiable — sur la base de mesures,
et non de réputation.

Le principe : une ou plusieurs stations locales fournissent des observations de référence ;
les prévisions de plusieurs fournisseurs sont archivées **au moment de leur émission** puis
appariées avec les observations correspondantes ; les erreurs sont accumulées et analysées
statistiquement.

## État du projet

**Phase 0 — cadrage.** Aucune implémentation à ce stade.

Le document d'architecture est le point d'entrée :

📄 **[docs/00-architecture.md](docs/00-architecture.md)**

Il couvre l'analyse du problème, l'architecture en couches, le modèle de données, la
méthodologie statistique, les limites de la « vérité terrain », l'organisation Claude Code
et la roadmap.

## Principes directeurs

1. **L'ingestion prime sur tout.** Une prévision non archivée est perdue définitivement :
   les APIs ne permettent pas de rejeu.
2. **Aucun LLM dans la chaîne de mesure.** Un LLM peut chercher, lire, proposer du code et
   raconter un résultat déjà calculé — il ne calcule pas, ne classe pas, ne sélectionne pas.
3. **Pas de conclusion sans intervalle de confiance.** Toute sortie précise N, la période,
   l'horizon et l'incertitude ; en l'absence de séparation statistique, le système répond
   « ex æquo ».
4. **La station n'est pas la vérité.** Un plancher d'incertitude est modélisé
   explicitement ; les écarts inférieurs à ce plancher sont déclarés indiscernables.
5. **Tout en UTC, archive brute immuable, données dérivées recalculables.**
