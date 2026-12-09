# Fiche fournisseur — WeatherAPI.com (#26)

Consultée le 2026-10-29. Chaque point renvoie à sa source. « Non documenté » = absent des pages citées.

## Accès
- Endpoint : `GET https://api.weatherapi.com/v1/forecast.json` (HTTP et HTTPS acceptés) — https://www.weatherapi.com/docs/request/
- Paramètres utiles — https://www.weatherapi.com/docs/request-parameters/ :
  - `key` : clé d'API. Variable d'environnement proposée : `WEATHERAPI_KEY`.
  - `q=lat,lon` en degrés décimaux (ex. `q=48.8567,2.3508`).
  - `days` de 1 à 14. Sans ce paramètre, seul le jour courant est renvoyé.
  - `dt` / `unixdt` (l'un ou l'autre) et `hour` (format 24 h) restreignent la sortie.
  - `aqi=no`, `alerts=no` ; `hour_fields=…` limite les champs de l'élément `hour`.
  - `tp=15` (pas de 15 min) : Enterprise seulement.

## Horizon, pas de temps, mise à jour
- **Plan gratuit : 3 jours** (14 au plus selon le plan) — https://www.weatherapi.com/pricing.aspx, https://www.weatherapi.com/docs/forecast-api/
- Pas horaire (élément `hour`, données « daily and hourly » en gratuit) ; 15 min en Enterprise — https://www.weatherapi.com/pricing.aspx
- Prévision mise à jour « every 4-6 hours in a day » ; temps réel toutes les 10–15 min — https://www.weatherapi.com/pricing.aspx

## Variables MVP (élément `hour`) — https://www.weatherapi.com/docs/forecast-api/
| Canonique | Champ | Unité | Description officielle |
|---|---|---|---|
| temperature_2m | `temp_c` | °C | Temperature in celsius |
| relative_humidity_2m | `humidity` | % | Humidity as percentage |
| dew_point_2m | `dewpoint_c` | °C | dew point in Celsius |
| pressure_msl | `pressure_mb` | mb = hPa | Pressure in millibars (niveau mer ou station : non précisé) |
| wind_speed_10m | `wind_kph` | km/h | « Maximum wind speed » : **écart avec le YAML** (`instant`). Possible max, donc non comparable à la moyenne 10 min station tant que ce n'est pas tranché |
| wind_direction_10m | `wind_degree` | ° | Wind direction in degrees |
| wind_gusts_10m | `gust_kph` | km/h | Wind gust (fenêtre non précisée) |
| precipitation_1h | `precip_mm` | mm | Precipitation amount in millimeters |

Hauteurs (2 m, 10 m) : non documentées (même page).

## Temps
- `time_epoch` (« Time as epoch ») et `time` (« Date and time », chaîne sans fuseau) — https://www.weatherapi.com/docs/forecast-api/
- `time` est en **heure locale du point** : dans l'exemple Swagger, `time = "2022-07-22 00:00"` et `time_epoch = 1658462400`, soit 04:00 UTC — https://app.swaggerhub.com/apis-docs/WeatherAPI.com/WeatherAPI/1.0.2
- **Utiliser `time_epoch` (UTC)**. Ignorer `time`, `localtime` et `date`.
- **Heure d'émission du run : non documentée.** La réponse ne contient que `current.last_updated(_epoch)`, l'heure de la dernière observation temps réel (« Local time when the real time data was updated »). Ce n'est pas l'heure d'un run — https://www.weatherapi.com/docs/realtime-api/. L’adaptateur rend issued_at=None ; aucune substitution par la collecte.

## Sémantique de `precip_mm` horaire
**Non documentée.** La description est « Precipitation amount in millimeters », sans indiquer si le cumul couvre l'heure précédente ou l'heure suivante — https://www.weatherapi.com/docs/forecast-api/. Le Swagger n'ajoute rien. On garde `semantique: inconnue`, `statut: a_confirmer` : pas de normalisation vers ]H−1h, H] ni de comparaison avant une vérification empirique (par exemple, comparer `precip_mm` horaire et `totalprecip_mm` journalier en heure locale, ou observer le décalage face à la station).

## Modèle sous-jacent
Mélange propriétaire : stations publiques et privées, et données brutes « ECMWF », « NOAA GFS2 », « JMA, etc. ». Le modèle utilisé pour un point donné n'est pas indiqué — https://www.weatherapi.com/pricing.aspx

Résolution spatiale : « 1 to 11 km resolution » (modèles globaux et haute résolution mélangés aux observations), sans détail par région — https://www.weatherapi.com/api

## Quota et essai — https://www.weatherapi.com/pricing.aspx
- Gratuit : **100 000 appels/mois**, sans carte bancaire. Au-delà du quota, plus de données jusqu'au 1er du mois, minuit UTC.
- **Il n'existe pas de plan « Pro ».** Les plans Starter et Pro+ ont chacun un essai de **7 jours**. L'inscription donne 7 jours de Business, puis le compte passe automatiquement au plan gratuit — https://www.weatherapi.com/signup.aspx

## Licence et conditions — https://www.weatherapi.com/terms
- **Stockage limité — gardé pour les tests.** Le cache des prévisions est de « maximum 24 hours ». Garder plus longtemps ou « storing data beyond your subscription term constitutes a breach ». Notre archive brute immuable des prévisions **contredit les CGU** : gardé pour les tests (décision de l'équipe) ; module isolé, retirable ; à trancher et signaler avant toute publication des résultats.
- **Attribution obligatoire en plan gratuit** : « for all uses of the data, you will credit WeatherAPI.com by name or brand logo ». La page des docs dit seulement « would appreciate » — https://www.weatherapi.com/docs/attribution/. Les CGU font foi.
- **Redistribution** : la revente est interdite. Les copies sont permises pour usage personnel ou commercial, y compris dans des applications en ligne. Le fournisseur revendique la propriété des « derivative works ». Publier les données brutes archivées : non autorisé explicitement.

## Pièges pour l'adaptateur
- **Gardé pour les tests** : la clause des CGU sur le cache de 24 h n'est pas tranchée (voir Licence) ; module isolé, retirable, à trancher avant toute publication.
- `time` est en heure locale sans fuseau : n'utiliser que `time_epoch` (voir Temps).
- `wind_kph` est décrit comme une vitesse « maximum » : ne pas le comparer à la moyenne 10 min avant d'avoir tranché (voir Variables MVP).
- `precip_mm` et `gust_kph` n'ont pas de fenêtre documentée : `semantique: inconnue`, `statut: a_confirmer`, donc non comparés (voir Sémantique de `precip_mm`).
- Pas d'heure de run : issued_at=None, collecte séparée en UTC (voir Temps). Le plan gratuit plafonne à 3 jours ; le comportement de `days` > 3 n'est pas documenté (voir Horizon).
- La clé passe dans l'URL (`key=`) : masquée (`key=***`) dans les logs et l'archive brute par le contrat commun (#82). Appeler en HTTPS seulement, même si HTTP est accepté.

## Adaptateur #52
Module isolé weatherapi.py, retirable avec sa seule ligne d’import. Fournisseur conservé pour les tests par décision utilisateur ; cache limité à 24 h, incompatibilité avec l’archive immuable non résolue. Valeurs natives, aucune conversion ni fenêtre de pluie inventée.
