# Contrôle qualité niveau 1 (#58)

Le moteur QC (`wsb.pipeline.qc`, `algorithm_version = "qc-1"`) évalue les observations horaires
normalisées sans jamais supprimer ni modifier une valeur. Les tables `observations` et
`qc_events` sont en ajout seul (#40).

## Règle d'or : marquer, ne jamais effacer
- Les flags initiaux calculés à la normalisation (`INCOMPLETE`, `COMPTEUR_ANORMAL`,
  `HORS_PLAGE`) sont enregistrés dans `observations.qc_flags`.
- Les contrôles de série et d'audit écrivent dans `qc_events` (station, variable,
  `observation_id` facultatif, fenêtre UTC, `flag`, `details` JSON, `algorithm_version`).
- `flags_observation` combine `observations.qc_flags` et les `qc_events` de la version active ;
  `observation_valide` exclut toute mesure portant au moins un flag non informatif.

## Contrôles et seuils par variable (unités canoniques, UTC)

| Variable | Unité | Plage valide (`HORS_PLAGE`) | Saut horaire max (`SAUT`, `\|v(H) − v(H−1h)\| > seuil`) | Valeur figée (`VALEUR_FIGEE`) |
|---|---|---|---|---|
| `temperature_2m` | °C | `[-50, 45]` | `> 10 °C` | 6 h consécutives égales |
| `relative_humidity_2m` | % | `[1, 100]` | `> 50 %` | 6 h consécutives égales |
| `dew_point_2m` | °C | `[-60, 35]` | `> 10 °C` | 6 h consécutives égales |
| `pressure_msl` | hPa | `[870, 1085]` | `> 10 hPa` | 6 h consécutives égales |
| `wind_speed_10m` | m/s | `[0, 75]` | `> 20 m/s` | 6 h consécutives égales (`0` exempté) |
| `wind_direction_10m` | ° | `[0, 360[` | — (écart circulaire ≤ 180°) | 6 h consécutives égales |
| `wind_gusts_10m` | m/s | `[0, 100]` | `> 30 m/s` | 6 h consécutives égales (`0` exempté) |
| `precipitation_1h` | mm | `[0, 200]` | `> 100 mm` | 12 h consécutives égales (`0` exempté) |
| `shortwave_radiation` | W/m² | `[0, 1600]` | — (un nuage suffit) | 6 h consécutives égales (`0` exempté) |

## Autres contrôles niveau 1
- **`TROU`** (exclu) : écart `> 1 h` entre deux observations successives d'une même variable ;
  `qc_events` avec `observation_id = NULL` couvrant `[t_précédent + 1h, t_suivant − 1h]`.
- **`PRECIP_SOLIDE_POSSIBLE`** (exclu, sur `precipitation_1h`) : `temperature_2m ≤ +2 °C` à `H`
  ou `≤ 0 °C` dans `[H − 72 h, H]` (auget non chauffé).
- **`INCOMPLETE`**, **`COMPTEUR_ANORMAL`**, **`CALME`** (exclus) : posés à la dérivation (#56).
- **`RADIATION_ERROR`** (informatif, sur `temperature_2m`, #171) : surchauffe probable de
  l'abri au soleil ; n'exclut pas des scores.
  L'heure `H` est flaggée si les trois conditions sont réunies (bornes incluses) :

  | Condition | Seuil | Pourquoi |
  |---|---|---|
  | rayonnement à `H` (moyenne 10 min) | `≥ 600 W/m²` | soleil franc ; l'erreur d'un abri non ventilé dépasse alors le degré |
  | vent à `H` (moyenne 10 min) | `≤ 2 m/s` | sous ~2 m/s la ventilation naturelle de l'abri ne suffit plus |
  | température station − référence | `≥ +3 °C` | au-delà de l'erreur usuelle d'un modèle (~1,5–2 °C) et du plancher d'incertitude de T |

  Référence = médiane des prévisions de T d'au moins 2 modèles, chacun par son dernier run
  récupéré avant `H` (et moins de 48 h avant). Les stations voisines (#169) prendront la
  priorité dès qu'elles existeront ; sans référence, l'heure n'est jamais flaggée. Rayonnement
  ou vent manquants ou eux-mêmes flaggés : pas de flag. Limites :
  - un consensus de modèles trop froid par beau temps calme peut produire un faux positif,
    d'où un seuil de biais élevé ; deux sources servant le même modèle (ex. GEM via deux
    fournisseurs) comptent pour deux ;
  - la référence vient des sources évaluées, d'où un flag informatif : retirer ces heures
    avantagerait les sources proches de la médiane et pourrait inverser le classement. Il ne
    pourra exclure qu'avec une référence indépendante (stations voisines, #169) ;
  - seules les heures normalisées après le déploiement ont un rayonnement, sauf rejeu.
- **`PLUIE_INCOHERENTE`** (informatif) : écart entre `rainin` et `P(H)` ; n'exclut pas des scores.
