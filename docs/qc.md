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
- **`CLOCK_DRIFT`** (informatif, journée UTC, toutes les variables observées, #212) : horloge de
  la station suspecte. Pour une réponse WU `all/1day` par heure, écart = réception côté VPS −
  dernier `obsTimeUtc` ; drapeau si la médiane du jour (≥ 12 h mesurées) sort de
  [−seuil, 5 min + seuil], seuil `WSB_HORLOGE_SEUIL_S` (120 s par défaut). Rien n'est recalé :
  quelques minutes ne changent pas l'heure appariée. Alerte Discord sur 24 h glissantes. Limites :
  si WU date les relevés à leur réception, on mesure la latence de WU, pas la station ; une
  station hors ligne plus de 12 h sur 24 donne un grand écart positif (« en retard ? ») qui
  signale en fait la panne, déjà couverte par l'alerte « station muette ».
- **`SENSOR_DRIFT`** (exclu, sur `temperature_2m`, #170) : dérive du capteur face aux stations
  officielles voisines (#169). Chaque voisine est d'abord recentrée sur son décalage habituel
  (médiane de ses écarts par paire avec les autres voisines) : la référence ne saute pas quand
  une voisine manque. Chaque heure, écart station − médiane des voisines recentrées (au moins 2,
  sans flag ECCC) ; écart journalier = moyenne sur le jour UTC (au moins 18 h, dont 3 par quart
  de 6 h, pour que le biais diurne n'entre pas dans l'écart). Les heures à flag
  excluant sont écartées ; `RADIATION_ERROR` est gardé, car une dérive chaude le déclenche.

  | Paramètre | Valeur | Pourquoi |
  |---|---|---|
  | référence `mu` | médiane des écarts des 30 j précédant l'excursion (≥ 20 j valides, hors dérive) | absorbe le décalage normal du site et sa saison |
  | bruit `σ` | MAD × 1,4826, au moins 0,1 °C | robuste aux jours atypiques |
  | allocation `k` | plancher d'incertitude (#168) / 2 ≈ 0,8 °C | un décalage sous la moitié du plancher est indiscernable de l'incertitude acceptée |
  | seuil `h` | 5 σ, au moins le plancher (2k) | CUSUM classique : fausse alarme très rare, saut de 3 °C détecté en 1 à 2 jours ; un jour isolé ne déclenche ni ne clôt une dérive |

  CUSUM bilatéral : la dérive commence au premier jour de l'excursion qui déclenche l'alarme ;
  `mu` est alors figé et un second CUSUM détecte le retour. Toutes les mesures de T des jours
  en dérive sont flaggées. Un jour n'est évalué qu'après la fenêtre de collecte ECCC (48 h), et
  un retour en cours n'est flaggé que s'il est démenti : un flag posé n'est jamais contredit.
  Exclu des scores car la référence est indépendante des sources évaluées, à l'inverse de
  `RADIATION_ERROR`. Alerte Discord à la détection (`docs/alertes.md`). Limites :
  - une dérive plus lente qu'environ 0,05 °C/jour est absorbée par la référence glissante ;
  - un changement durable et légitime (capteur remplacé, station déplacée) reste en dérive
    jusqu'à décision humaine (#237) ;
  - cette décision se prend avec `wsb derive-rebaser --station sta-01 --variable temperature_2m
    --depuis AAAA-MM-JJ --motif "capteur remplacé"`, journalisée en ajout seul
    (`rebasages_derive`). L'épisode en cours est clos à ce jour UTC, et ses flags restent
    dans le journal. Ils n'excluent plus les heures à partir de ce jour, mais celles
    d'avant restent exclues. La surveillance repart avec une référence prise après cette
    date, donc après 20 jours valides ;
  - les décalages des voisines sont recalculés sur tout leur historique à chaque passage ;
  - après une dérive, la surveillance reprend une fois 20 jours normaux accumulés ;
  - sans plancher, ou avec moins de 2 voisines, rien n'est flaggé.
