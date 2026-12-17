---
name: weather-verification
description: Appliquer la méthodologie scientifique de vérification météo (appariement, métriques continues, circulaires et catégorielles, baselines, intervalles de confiance bootstrap et erreurs interdites). À utiliser dès qu'on écrit, modifie ou relit du code d'appariement, de métriques, de scoring ou de rapport.
---

# Vérification météorologique (`weather-verification`)

Toute modification du moteur d'appariement (#60), du moteur de métriques (#61), des rapports (#62) ou de la sélection de fournisseurs doit respecter cette méthodologie et les règles absolues de `CLAUDE.md`.

## Principes directeurs

1. **Zéro LLM dans le calcul** : les erreurs, métriques, intervalles de confiance et classements sont calculés par du code déterministe pur, reproductible et versionné (`algorithm_version`).
2. **Deux horloges et UTC strict** : toute prévision porte `issued_at` (émission du run) et `valid_time` (validité). L'appariement joint observation et prévision sur `(location, variable, valid_time)` (ou égalité stricte `(window_start, window_end)` pour les variables de fenêtre, étiquetées par leur fin UTC). L'échéance `lead_time = valid_time − issued_at` ne sert qu'à stratifier (`0-6h`, `6-24h`, `24-48h`, `48-72h`, `72h+`).
3. **Filtrage QC sans suppression** : seules les observations sans flag QC excluant (`qc_ok = true`, hors période `SENSOR_DRIFT`) entrent dans les scores. En cas de calme (`vitesse vectorielle < 0,5 m/s`), la direction du vent est `NULL` (flag `CALME`) et exclue.
4. **Intersection temporelle** : comparer des fournisseurs uniquement sur l'intersection exacte des `valid_time` où tous les fournisseurs comparés et la station sont disponibles. Suivre la complétude séparément.
5. **Comparaison relative et plancher d'incertitude** : la station locale n'est pas une vérité absolue. Stocker `uncertainty_floor` par `(station, variable)` ; si l'écart entre deux fournisseurs est inférieur à ce plancher ou si l'IC à 95 % de la différence contient 0, conclure `tied` (« ex æquo » / « indiscernable »). Sous $N <$ `bootstrap.N_MIN` paires par cellule (50 depuis le 2026-12-17, 200 avant), conclure `insufficient_data`.

## Références et jeux d'essai

- Formules exactes (continues, circulaires, catégorielles, probabilistes, baselines, bootstrap, Diebold–Mariano) : voir [references/metriques.md](references/metriques.md).
- Pièges méthodologiques et physiques : voir [references/pieges.md](references/pieges.md).
- Valeurs de référence calculées à la main (partagées avec #61) : voir [assets/cas_de_test.json](assets/cas_de_test.json).
- Format de `assets/cas_de_test.json` : objet JSON `{ "version": 1, "convention_erreur": "f - o", "convention_sigma": "ddof=0", "cas": [ { "id", "description", "variable", "circulaire", "paires": [{"f", "o"}], "attendu": {"n", "erreurs", "me", "mae", "rmse", "sigma", "mae_debiaisee"} } ], "contingence": [ ... ] }` où chaque cas associe une liste de paires `(f, o)` aux métriques exactes attendues.

## Liste des erreurs interdites

- **Utiliser MAE ou RMSE seuls pour les précipitations** : la pluie étant intermittente et très asymétrique, le MAE récompense la prévision constante « 0 mm ». Utiliser les scores catégoriels par seuils (POD, FAR, CSI, ETS, FBI) et Brier Score.
- **Calculer un écart ou une moyenne linéaire sur la direction du vent** : interdit d'écrire `f - o` ou `mean(angles)`. Utiliser l'écart circulaire signé `((f - o + 180) % 360) - 180` dans $[-180^\circ, 180^\circ[$ et la moyenne vectorielle $(u, v)$.
- **Tirer une conclusion de classement sans intervalle de confiance (IC)** : en Phase 1 (sans IC), tout rapport doit afficher « Sans intervalle de confiance : aucune conclusion de classement ». En Phase 2+, exiger un IC à 95 % par bootstrap par blocs et un test Diebold–Mariano HAC.
- **Calculer un IC naïf (i.i.d.) sur des séries temporelles météo** : l'autocorrélation des erreurs rétrécit artificiellement l'IC d'un facteur 3 à 5. Utiliser un bootstrap par blocs (blocs de 1 à 7 jours) et la variance HAC (Newey–West).
- **Effectuer un split aléatoire (train/test ou validation croisée aléatoire) sur des séries temporelles** : fuite du futur par autocorrélation. Utiliser uniquement une validation temporelle glissante ou croissante.
- **Comparer des fournisseurs sur des échantillons disjoints** : un fournisseur en panne pendant une tempête aurait un meilleur score. Toujours restreindre à l'intersection des `valid_time`.
- **Mélanger les conventions de fenêtres d'accumulation** : comparer un cumul rétrospectif `]H-1h, H]` à un cumul prospectif `]H, H+1h]` ou tri-horaire décale la série. Tout ramener à `]window_start, window_end]` étiqueté par `window_end = valid_time` en UTC.
- **Publier un score normalisé arbitraire (0–100) comme « pourcentage de confiance »** : la confiance doit être la probabilité bootstrap $P(\text{meilleur})$ ou un IC explicite.
- **Ignorer les comparaisons multiples** : tester des dizaines de cellules `(fournisseur × variable × échéance)` sans contrôle du FDR (Benjamini–Hochberg) produit des faux positifs garantis.
- **Confondre deux fournisseurs servant le même modèle numérique sous-jacent** : toujours tracer et regrouper par `provider_model` / `model_id` (ex. deux API revendant GFS ne sont pas indépendantes).
