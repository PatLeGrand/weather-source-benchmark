# Fiche fournisseur — Environnement Canada, MSC GeoMet (#27)

Vérifié le 2026-11-04. « Constaté » = requête faite ce jour-là ; « non documenté » = absent des pages citées.
Point de test : Montréal (45,50 ; −73,57).

## Service : WMS `GetFeatureInfo`, retenu pour le MVP sous réserve de #53 (piège 4)
| Service | Série horaire en un point | Verdict |
|---|---|---|
| **GeoMet WMS `GetFeatureInfo`** `https://geo.weather.gc.ca/geomet` | Une valeur par requête (1 couche × 1 échéance), JSON | **Retenu** (sous réserve de #53) |
| Datamart GRIB2 `dd.weather.gc.ca` | Fichier grille entier par variable × échéance (0,3 à 3 Mo) | Repli / archive |
| OGC API `api.weather.gc.ca` | Pas de collection GDPS/RDPS/HRDPS brute ; `raster-drill` réservé à GeoMet-Climate | Non |
| WCS `GetCoverage` | Erreur serveur sur un sous-ensemble ponctuel | Non |

Sources : WMS « queries with time ranges or multiple time values are not currently supported » ([wms]) ;
OGC API constaté ([ogc-coll], [ogc-drill]) ; WCS constaté (`msImageCreate(): … out of memory`).

Requête type (constaté, réponse 200 en ~0,15 s) :
```
SERVICE=WMS&VERSION=1.3.0&REQUEST=GetFeatureInfo&CRS=EPSG:4326&STYLES=
&BBOX=45.0,-74.07,46.0,-73.07&WIDTH=101&HEIGHT=101&I=50&J=50&INFO_FORMAT=application/json
&LAYERS=RDPS_10km_AirTemp_2m&QUERY_LAYERS=RDPS_10km_AirTemp_2m
&TIME=2026-11-04T18:00:00Z&DIM_REFERENCE_TIME=2026-11-04T06:00:00Z
```
Réponse : `properties.value`, `time`, `dim_reference_time`. Constaté : `WIDTH=HEIGHT=1` → HTTP 500 ;
plusieurs couches dans `LAYERS` refusées ; une plage dans `TIME` refusée.

## Modèles (= 3 fournisseurs virtuels)
| Fournisseur | Résolution | Runs (UTC) | Échéance, pas | Dispo. constatée, heures UTC (run 06Z / 00Z) | Src |
|---|---|---|---|---|---|
| GDPS | 15 km, 0,15° | 00, 12 | 240 h ; 1 h jusqu'à 84 h, puis 3 h | 00Z : Datamart ~03:50 → ~04:47 ; WMS ~06:30 depuis le 2026-12-01 | [gdps], [gdps-dm] |
| RDPS | 10 km, Amérique du Nord | 00, 06, 12, 18 | 84 h, 1 h | 06Z : 08:40 → 09:04 | [rdps], [rdps-dm] |
| HRDPS continental | 2,5 km, « most of Canada » | 00, 06, 12, 18 | 48 h, 1 h | 06Z : 09:00 → 09:16 | [hrdps], [hrdps-dm] |

Runs et pas confirmés par les dimensions `time` / `reference_time` de GetCapabilities ([cap]).
`time` et `dim_reference_time` sont en UTC (format ISO 8601 suffixé `Z`, constaté).
Le RDPS « is now a component of the Global Deterministic Prediction System (GDPS) » ([rdps]) : il reste
un produit distinct (couches, fichiers). Ce sont les mêmes modèles GEM qu'Open-Meteo `gem_*`
(voir `open-meteo.md`) : déduction, la comparaison des deux mesure l'effet de la chaîne Open-Meteo.

## Variables MVP (couches WMS, constatées dans [cap])
| Canonique | GDPS / RDPS (`{M}_{res}_…`) | HRDPS (`HRDPS.CONTINENTAL_…`) | Unité | Sémantique |
|---|---|---|---|---|
| temperature_2m | `AirTemp_2m` | `TT` | °C | instant |
| relative_humidity_2m | `RelativeHumidity_2m` | `HR` | % | instant |
| dew_point_2m | `DewPoint_2m` | `TD` | °C | instant |
| pressure_msl | `Pressure_MSL` | `PN-SLP` (`PN` = contour, renvoie vide) | **Pa** | instant |
| wind_speed_10m | `WindSpeed_10m` | `WSPD` | m/s | instant (GRIB modèle 4.0) |
| wind_direction_10m | `WindDir_10m` | `WD` | ° vrai | instant |
| wind_gusts_10m | `WindGust_10m` | `HRDPS-WEonG_2.5km_WindGust` (post-traité) | m/s | voir ci-dessous |
| precipitation_1h | `Precip-Accum1h` | `PR` (cumul depuis le run) | mm | voir ci-dessous |

Sémantique vérifiée dans l'en-tête GRIB2 des fichiers Datamart du run 2026-11-04T06Z, échéance 12 h ([rdps-dm], [hrdps-dm]).
Elle vaut pour les fichiers GRIB ; pour une couche WMS, elle n'est démontrée que si la couche sert ce même champ :
- `WindSpeed`, `WIND`, `WindGust`, `GUST` : modèle de produit 4.0 = valeur **instantanée** à l'échéance.
  `GUST` est le champ GRIB du HRDPS ; la couche WMS `HRDPS-WEonG_2.5km_WindGust` est un produit post-traité
  (WEonG) dont la sémantique reste **non démontrée**.
- `WindGust-Max`, `GUST-Max` : modèle 4.8, statistique max, mais **durée 0** : fenêtre non documentée.
- `Precip-Accum1h`, `APCP-Accum1h` : modèle 4.8, cumul **1 h se terminant à l'échéance** → `somme_heure_precedente`.
- `Precip-Accum`, `APCP` : cumul de 12 h à l'échéance 12 h → `cumul_depuis_debut_du_run`.

## Heure d'émission du run
**Explicite** : `dim_reference_time` dans chaque réponse et `DIM_REFERENCE_TIME` en paramètre ([wms]).
Sans ce paramètre, le serveur prend « the nearest past model run » ([wms]) : toujours le passer.
Runs passés servis par le WMS (constaté) : ~36 h (RDPS/HRDPS : 7 runs ; GDPS : 4 runs) ([cap]).
Le Datamart garde 30 jours ([dm]).

## Quotas, clé, licence
- Accès « anonymous and free of charge », pas de clé ([geomet]) : rien à masquer pour #82.
- Politique d'usage ([policy]) : au-delà de 86 400 requêtes/jour (~1/s), contacter le MSC, sinon accès
  limité ou révoqué ; « meaningful HTTP User-Agent » ; pas de `Cache-Control: no-cache` ;
  « For local archives, use Datamart rather than GeoMet ».
- Déduction : 1 point, 8 variables, tous les runs ≈ 8 × (4 × 85 + 4 × 49 + 2 × 137) ≈ 6 500 requêtes/jour.
- Licence ECCC Data Servers End-use Licence ([licence]) : copie, publication, redistribution et usage
  commercial permis, « as is ». Attribution : « Data Source: Environment and Climate Change Canada ».
  Stockage : non mentionné séparément ; déduction, couvert par le droit de copie.

## Écarts avec `config/variables.yaml` (à reprendre dans #28 / #57)
1. `precipitation_1h` : le YAML prévoit `cumul_depuis_debut_du_run`. GDPS et RDPS offrent `Precip-Accum1h`
   (`somme_heure_precedente`) : plus simple, pas de différenciation. HRDPS n'a que `PR` en WMS → différencier
   en posant C(run) = 0 : P(H) = C(H) − C(H−1h), avec C(H−1h) = 0 pour la 1re échéance. Sans cela, la 1re heure
   de chaque run est perdue ou fausse (biais sur les courtes échéances). À reprendre dans #57.
2. `pressure_msl` : unité source **Pa**, absente des codes d'unité du YAML.
3. `wind_gusts_10m` : `WindGust` est instantané, la station donne un max sur ]H−1h, H]. Non comparables tels quels
   (le max horaire est toujours ≥ l'instantané : EC paraîtrait sous-estimer) → `semantique: inconnue`, exclu de
   la comparaison, comme dans le registre (#28). Idem pour la couche HRDPS WEonG, non démontrée.

## Pièges pour l'adaptateur
1. Toujours passer `TIME` **et** `DIM_REFERENCE_TIME` ; vérifier qu'ils reviennent identiques.
2. Pas de 3 h du GDPS au-delà de 84 h : pas de pluie horaire à apparier au-delà.
3. Les coordonnées renvoyées sont celles du pixel demandé, pas de la maille ; nearest ou interpolation : non documenté ([wms]).
4. Tension avec la politique d'usage (archives → Datamart) : à trancher dans #53 (WMS ponctuel archivé en brut,
   ou GRIB2 Datamart découpé localement, ~0,3 à 3 Mo par variable × échéance).
5. Collecter après la fin du run (dispo. ci-dessus) ; ne pas lister les répertoires Datamart pour la détecter,
   utiliser AMQP ([policy]).

[geomet]: https://eccc-msc.github.io/open-data/msc-geomet/readme_en/
[wms]: https://eccc-msc.github.io/open-data/msc-geomet/wms_en/
[cap]: https://geo.weather.gc.ca/geomet?service=WMS&version=1.3.0&request=GetCapabilities
[ogc-coll]: https://api.weather.gc.ca/collections
[ogc-drill]: https://api.weather.gc.ca/processes/raster-drill
[policy]: https://eccc-msc.github.io/open-data/usage-policy/readme_en/
[dm]: https://eccc-msc.github.io/open-data/msc-datamart/readme_en/
[licence]: https://eccc-msc.github.io/open-data/licence/readme_en/
[gdps]: https://eccc-msc.github.io/open-data/msc-data/nwp_gdps/readme_gdps_en/
[gdps-dm]: https://eccc-msc.github.io/open-data/msc-data/nwp_gdps/readme_gdps-datamart_en/
[rdps]: https://eccc-msc.github.io/open-data/msc-data/nwp_rdps/readme_rdps_en/
[rdps-dm]: https://eccc-msc.github.io/open-data/msc-data/nwp_rdps/readme_rdps-datamart_en/
[hrdps]: https://eccc-msc.github.io/open-data/msc-data/nwp_hrdps/readme_hrdps_en/
[hrdps-dm]: https://eccc-msc.github.io/open-data/msc-data/nwp_hrdps/readme_hrdps-datamart_en/

## Adaptateur #53
WMS ponctuel retenu pour le MVP ; chaque réponse HTTP est archivée sans enveloppe.
Sélection prudente du cycle : `delai_publication_h` du registre (GDPS : 7 h), 4 h sinon.
Depuis le 2026-12-01, le WMS ne sert le run GDPS qu'environ 6 h 30 après son heure : à 5 h,
`NoMatch (time)` sur toutes les couches sauf la pluie (7 variables perdues à chaque run).
Direction GDPS/RDPS titrée « [deg true] » : acceptée comme `deg` (refusée avant 2026-12-17).
Chaque couche et échéance native fait un appel ; pluie GDPS limitée à 84 h.
Le run est relu depuis `dim_reference_time`, vérifié contre la requête archivée.
La politique recommande Datamart pour les archives : cette tension reste une limite du MVP.
