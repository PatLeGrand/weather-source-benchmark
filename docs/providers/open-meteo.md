# Fiche fournisseur — Open-Meteo (#24)

Vérifié le 2026-10-29. Chaque modèle choisi via `models=` devient un fournisseur virtuel.

## Modèles (paramètre `models`)
Alias `ncep_`, `dwd_`, `cmc_` = même lecteur ([enum][src-enum], [GFS][src-gfs], [ICON][src-icon], [GEM][src-gem]).
« Seamless » fusionne tous les modèles d'un fournisseur ([gfs]).

| Fournisseur virtuel | `models` | Résolution, pas natif | Échéance | Runs | Src |
|---|---|---|---|---|---|
| GFS seamless | `gfs_seamless` | GFS 0,11° + HRRR 3 km | 16 j | 6 h | [gfs] |
| GFS global | `gfs_global` (`gfs025`, `gfs013` sont distincts) | 0,11°, 1 h puis 3 h après 120 h | 16 j | 6 h | [gfs] |
| ICON seamless | `icon_seamless` | global + EU + D2 | non documenté | non documenté | [dwd] |
| ICON global | `icon_global` | 0,1°, 1 h puis 3 h après 78 h | 7,5 j | 6 h | [dwd] |
| GEM seamless | `gem_seamless` | global + régional + HRDPS | non documenté | non documenté | [gem] |
| GEM global | `gem_global` | 0,15°, 3 h | 10 j | 12 h | [gem] |
| GEM régional | `gem_regional` | 10 km, 1 h | 3,5 j | 6 h | [gem] |
| GEM HRDPS | `gem_hrdps_continental` | 2,5 km, 1 h | 2 j | 6 h | [gem] |
| ECMWF IFS 0,25° | `ecmwf_ifs025` | 0,25°, 3 h puis 6 h après 144 h | 15 j | 6 h | [ecmwf] |
| ECMWF IFS HRES | `ecmwf_ifs` | 9 km, 1 h, 3 h après 90 h, 6 h après 144 h | 15 j | 6 h | [ecmwf] |

Pas de seamless ECMWF en prévision ([enum][src-enum]). `icon_eu` et `icon_d2` : Europe seulement ([dwd]).

## Variables MVP ([docs])
`temperature_2m` °C · `relative_humidity_2m` % · `dew_point_2m` °C · `pressure_msl` hPa · `wind_direction_10m` ° · `precipitation` mm.
`wind_speed_10m` et `wind_gusts_10m` : **km/h sans paramètre, m/s avec `wind_speed_unit=ms`**
(valeurs `kmh` par défaut, `ms`, `mph`, `kn`).
Le registre déclare bien `m/s`, comme la requête `wind_speed_unit=ms`.
Instantanées, sauf `precipitation` (somme, pluie + averses + neige) et `wind_gusts_10m` (max) sur l'heure précédente ([docs], [dwd]).
La disponibilité de chaque variable par modèle est à vérifier sur la page du modèle.

## Pluie et temps
- `precipitation` à T = somme de l'heure précédente ; rafale = max de l'heure précédente ([docs]).
  Déduction : fenêtre ]T−1h, T], conforme à notre convention ]H−1h, H] étiquetée H
  (variable canonique `precipitation_1h`).
- Pas natif > 1 h : la série horaire répartit le cumul **uniformément** sur les heures du pas,
  et la rafale du pas est **répétée** sur chaque heure ([code][src-interp]).
  Le pas natif est donné par `temporal_resolution_seconds` dans meta.json ([model-updates]).
- `timezone` = GMT par défaut. `timeformat=iso8601` donne `2022-07-01T00:00` sans offset ;
  `unixtime` donne des secondes UTC ([docs]). Vérifier `utc_offset_seconds == 0`.

## Heure d'émission du run
L'adaptateur utilise **Single Runs API** et épingle `run=YYYY-MM-DDTHH:MM` UTC
(initialisation du modèle, pas disponibilité). `issued_at` est relu depuis l'URL brute
archivée. Son modèle, ses unités et son compte d'heures sont contrôlés indépendamment
de la sélection actuelle : l'ordre des variables, les options non sémantiques, les cycles
retirés et les limites courantes par cycle ne changent pas le sens d'une archive.
Le `catalogue_variables` conserve les mappings connus même hors sélection actuelle.
Une nouvelle instance peut rejouer le parse sans état ni réseau.

Le dernier cycle retenu est ≤ collecte UTC − `delai_publication_h` du modèle.
Le 2026-11-04, les [métadonnées officielles][model-updates] archivées dans
`tests/fixtures/open_meteo_real/publication/` indiquaient les délais suivants entre
initialisation et disponibilité :

| Modèle | Délai observé (h) | Politique retenue (h) |
|---|---:|---:|
| GFS | 6,141 | 8 |
| ICON | 4,445 | 6 |
| GEM global | 5,989 | 8 |
| GEM régional | 4,336 | 6 |
| HRDPS | 5,105 | 7 |
| IFS 0,25° | 7,383 | 9 |
| IFS HRES | 5,954 | 8 |

Ces marges dépassent aussi les 10 minutes de cohérence recommandées par la documentation.
Elles restent une politique prudente fondée sur une observation, sans garantie universelle.
Les appels réels conservés dans `inclusive/` ont réussi à 17:12 UTC ce jour-là, pour des
runs âgés de 11,21 h (17,21 h pour GEM global) ; ils ne prouvent pas la disponibilité
exactement à la limite de chaque délai. Une erreur HTTP reste archivée et le parse échoue.
Aucun appel meta.json ni repli réseau n'est fait par `fetch` ou `parse`.

La requête fixe `forecast_hours=N+1` pour inclure la dernière échéance H+N du registre,
les variables sélectionnées, `timezone=GMT`, `timeformat=unixtime` et les unités explicites.
Les paramètres `start_hour`/`end_hour` sont refusés par l'API réelle (HTTP 400 constaté
le 2026-11-04). La grille relue est exactement `[run, run+count[` avec le `count` archivé,
entier positif ≤ maximum du modèle + 1 : les anciennes archives de N heures restent
rejouables avec leur dernière échéance H+(N−1), sans modifier leurs octets.

Les limites inclusives `echeances_par_cycle_h` du registre bornent IFS/IFS 0,25° à
144 h aux cycles 06/18 (360 h aux cycles 00/12), et ICON à 120 h aux cycles 06/18
(180 h aux cycles 00/12). Aucune règle par identifiant modèle n'est dans l'adaptateur.
La pluie et la rafale à H0 ne produisent jamais de point, même positives : leur fenêtre
précède le run. Les valeurs valides H1/H2 restent conservées pour un pas natif de 3 h.
Les `null` avant le premier pas natif sont les seules absences structurelles admises ;
les booléens, chaînes, NaN et infinis y restent refusés. Tout `null` instantané ou
intérieur est une erreur. Aucune valeur n'est remplacée par zéro.
Le registre borne la rafale IFS 0,25° à 90 h : les fixtures Single Runs présentent
ensuite des `null` intérieurs. Les autres variables gardent leur horizon complet.

## Runs passés
- **Single Runs API** `single-runs-api.open-meteo.com/v1/forecast?run=YYYY-MM-DDTHH:MM` (UTC) :
  sert à l'archivage d'un run identifié, alors que meta.json ne donne que le dernier run
  (pour la collecte courante). Disponible depuis le 2026-04-02, et depuis le 2024-03-14 pour
  IFS HRES ([single-runs]).
- **Previous Runs API** : `_previous_day1..7` (prévu 24×N h avant), sans choix du run, depuis 01/2024 ([previous-runs]).
- **Historical Forecast API** : premières heures de chaque run raccordées, pas d'archivage par run ([historical]).

## Quotas, clé, licence
- Gratuit pour le non-commercial : 600 appels/min, 5 000/h, 10 000/jour, 300 000/mois, par IP ([terms]).
- Plus de 10 variables ou plus de 2 semaines : appel fractionnaire (15 variables = 1,5) ([pricing]).
- Pas de clé ni d'inscription ([home]) ; clé seulement pour l'offre payante ([pricing]).
- Données sous CC BY 4.0 : copie, redistribution et adaptation permises, avec un lien
  « Weather data by Open-Meteo.com » là où elles sont affichées ([licence]).
- Stockage : non documenté ([terms], [licence]). Déduction : la CC BY 4.0 le permet.
- Licences amont : NOAA et CMC ont la leur, DWD et ECMWF sont en CC-BY ([licence]).
- Usage commercial : abonnement, publicité, recherche non divulguée en entreprise ([terms]).

## Pièges pour l'adaptateur
1. Pas natif > 1 h (`temporal_resolution_seconds > 3600`, ou pas de l'échéance > 1 h :
   3 h, dès 90 h pour IFS HRES, puis 6 h au-delà de 144 h pour les deux IFS) : pour les variables
   `appariement: fenetre` (pluie, rafale), ne jamais apparier à une observation horaire (règle du YAML).
   Constaté le 2026-10-29 : meta.json d'IFS HRES indique 3600, le pas par échéance vient donc de [ecmwf].
   Proposition : traiter de même les instantanées interpolées, à trancher dans #57.
2. Le run est épinglé par Single Runs ; ne pas revenir à Forecast live, qui raccorde des runs.
3. Déduction : `gfs_seamless` peut mélanger HRRR, qui couvre « une partie du Canada » ([gfs]).
   Préférer `gfs_global` pour avoir un fournisseur stable.
4. Passer `wind_speed_unit=ms`, `timezone=GMT`, `timeformat=unixtime`. Les coordonnées
   renvoyées sont celles de la maille, pas de la station ([dwd]).

[docs]: https://open-meteo.com/en/docs
[gfs]: https://open-meteo.com/en/docs/gfs-api
[dwd]: https://open-meteo.com/en/docs/dwd-api
[gem]: https://open-meteo.com/en/docs/gem-api
[ecmwf]: https://open-meteo.com/en/docs/ecmwf-api
[model-updates]: https://open-meteo.com/en/docs/model-updates
[single-runs]: https://open-meteo.com/en/docs/single-runs-api
[previous-runs]: https://open-meteo.com/en/docs/previous-runs-api
[historical]: https://open-meteo.com/en/docs/historical-forecast-api
[terms]: https://open-meteo.com/en/terms
[pricing]: https://open-meteo.com/en/pricing
[licence]: https://open-meteo.com/en/licence
[home]: https://open-meteo.com/
[m-gfs]: https://api.open-meteo.com/data/ncep_gfs013/static/meta.json
[m-icon]: https://api.open-meteo.com/data/dwd_icon/static/meta.json
[m-gemg]: https://api.open-meteo.com/data/cmc_gem_gdps_15km/static/meta.json
[m-gemold]: https://api.open-meteo.com/data/cmc_gem_gdps/static/meta.json
[m-gemr]: https://api.open-meteo.com/data/cmc_gem_rdps_10km/static/meta.json
[m-gemh]: https://api.open-meteo.com/data/cmc_gem_hrdps/static/meta.json
[m-ifs025]: https://api.open-meteo.com/data/ecmwf_ifs025/static/meta.json
[m-ifs]: https://api.open-meteo.com/data/ecmwf_ifs/static/meta.json
[src-enum]: https://github.com/open-meteo/open-meteo/blob/e29ee554151b43076ae32724028eea9cdefab7c4/Sources/App/Controllers/ForecastapiController.swift#L746-L900
[src-gfs]: https://github.com/open-meteo/open-meteo/blob/e29ee554151b43076ae32724028eea9cdefab7c4/Sources/App/Controllers/ForecastapiController.swift#L1371
[src-icon]: https://github.com/open-meteo/open-meteo/blob/e29ee554151b43076ae32724028eea9cdefab7c4/Sources/App/Controllers/ForecastapiController.swift#L1551
[src-gem]: https://github.com/open-meteo/open-meteo/blob/e29ee554151b43076ae32724028eea9cdefab7c4/Sources/App/Controllers/ForecastapiController.swift#L1682
[src-interp]: https://github.com/open-meteo/open-meteo/blob/e29ee554151b43076ae32724028eea9cdefab7c4/Sources/App/Helper/Interpolation.swift#L106-L115
[src-meta]: https://github.com/open-meteo/open-meteo/blob/e29ee554151b43076ae32724028eea9cdefab7c4/Sources/App/Helper/File/ModelMetaJson.swift
