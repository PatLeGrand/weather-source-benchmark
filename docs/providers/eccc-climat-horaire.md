# ECCC, climat horaire : stations voisines (#169)

Observations de trois stations officielles voisines de sta-01, pour contrôler la dérive du
capteur local (#170). Ce n'est pas une source de prévision.

- **Source** : collection `climate-hourly` de l'API OGC d'ECCC (`api.weather.gc.ca`), sans clé.
- **Licence** : Licence du gouvernement ouvert – Canada (stockage et redistribution permis,
  avec attribution à ECCC).
- **Pourquoi pas METAR** : même producteur que HRDPS et les normales, champ `UTC_DATE`
  explicite, stations climatologiques non aéroportuaires disponibles.
- **Stations** (`config/voisines.yaml`) : L'Assomption (31,8 km), Trois-Rivières (53,1 km),
  Montréal/Saint-Hubert (59,0 km).

## Collecte
- Job `voisines`, toutes les heures à hh:25 UTC ; une requête par station.
- Cadence horaire ; délai de publication d'environ 8 h (constaté le 2026-12-04). Chaque passage
  redemande donc les 48 dernières heures : le recouvrement est voulu et l'insertion idempotente.
- **Piège** : le filtre `datetime` porte sur `LOCAL_DATE` (heure normale locale, UTC−5, sans
  heure d'été), pas sur l'UTC : `LOCAL_DATE >= X` donne `UTC_DATE >= X + 5 h`. La borne
  envoyée est donc reculée de 8 h (plus grand décalage canadien) pour couvrir au moins les
  48 h UTC voulues. Seul `UTC_DATE` est lu.
- Réponse brute archivée telle quelle (source `eccc/climat-horaire`) avant tout parse.
  Réponse paginée, incomplète, d'une autre station ou mal formée : `PayloadError`, rien n'est
  inséré. Rejeu : `wsb normalize-voisines`.

## Variables (table `observations_external`)
| ECCC | Canonique | Note |
|---|---|---|
| TEMP, DEW_POINT_TEMP (°C), RELATIVE_HUMIDITY (%) | `temperature_2m`, `dew_point_2m`, `relative_humidity_2m` | instantanées |
| WIND_SPEED (km/h) | `wind_speed_10m` (m/s) | sans fenêtre : la période de moyenne ECCC varie de 1 à 10 min selon la station |
| WIND_DIRECTION (dizaines de degrés) | `wind_direction_10m` (°) | ×10 ; 36 devient 0° ; 0 = calme : aucune ligne |
| PRECIP_AMOUNT (mm) | `precipitation_1h` | fenêtre [H − 1 h, H], étiquetée H (hypothèse : cumul de l'heure qui se termine à H, à confirmer dans le dictionnaire ECCC avant tout score de précipitation) |

Exclue : STATION_PRESSURE (pression à la station, non réduite au niveau de la mer, alors que la
variable canonique est `pressure_msl`).

## Flags et valeurs manquantes
- Valeur nulle (flag M) : aucune ligne.
- Valeur présente avec flag ECCC : conservée, `qc_flags = ["ECCC_<FLAG>"]`.
- Hors de la plage valide de la variable : `HORS_PLAGE` en plus, valeur conservée.
- Table en ajout seul : la **première valeur reçue est conservée** ; une révision ultérieure
  d'ECCC n'écrase rien (le brut révisé reste dans l'archive).
