# Fiche fournisseur — OpenWeatherMap (#25)

Consultée le 2026-10-29. Chaque point renvoie à sa source. « Non documenté » veut dire que le point
est absent des pages citées.

## Quel produit pour le MVP
| Produit | Pas / échéance | Accès | Mise à jour | Source |
|---|---|---|---|---|
| 5 day / 3 hour (`/data/2.5/forecast`) | 3 h / 5 j | plan Free, sans paiement | 2 h (Free) | https://openweathermap.org/forecast5, https://openweathermap.org/full-price |
| One Call 3.0 / 4.0 (4.0 conseillée) | 1 h / 48 h | abonnement « One Call API », 1 000 appels/j gratuits | 10 min | https://openweathermap.org/api/one-call-3, https://openweathermap.org/api/one-call-4 |
| Hourly 4 days (`pro.…/forecast/hourly`) | 1 h / 96 pas | Free étudiant ou plan payant dès Developer | non documenté | https://openweathermap.org/api/hourly-forecast, https://openweathermap.org/price |

**Recommandation : 5 day / 3 hour.** Le plan Free standard n'inclut pas de produit horaire. Parmi
les prévisions, il n'inclut que le 3-hour forecast (https://openweathermap.org/price). One Call
exigerait une carte bancaire selon la communauté, ce qui n'est pas documenté officiellement
(https://community.home-assistant.io/t/openweathermap-version-3-0/717870).

## Produit recommandé : `GET https://api.openweathermap.org/data/2.5/forecast`
Paramètres `lat`, `lon`, `appid`, `units=metric`, et `cnt` (optionnel, défaut et maximum non
documentés). `list.dt` est en Unix UTC et `list.dt_txt` en ISO UTC. Résolution spatiale : non
documentée. https://openweathermap.org/forecast5

| Canonique | Champ OWM (`units=metric`) | Source |
|---|---|---|
| temperature_2m | `list.main.temp`, °C | https://openweathermap.org/forecast5 |
| relative_humidity_2m | `list.main.humidity`, % | https://openweathermap.org/forecast5 |
| dew_point_2m | **absent** de ce produit | https://openweathermap.org/forecast5 |
| pressure_msl | `list.main.sea_level`, hPa | https://openweathermap.org/forecast5 |
| wind_speed_10m | `list.wind.speed`, m/s | https://openweathermap.org/forecast5 |
| wind_direction_10m | `list.wind.deg`, degrés météo | https://openweathermap.org/forecast5 |
| wind_gusts_10m | `list.wind.gust`, m/s, fenêtre non documentée | https://openweathermap.org/forecast5 |
| precipitation_1h | `list.rain.3h` + `list.snow.3h`, mm sur 3 h | https://openweathermap.org/forecast5 |

La hauteur des valeurs (2 m, 10 m) et leur caractère instantané ne sont pas documentés.

## Écarts avec config/variables.yaml
Le YAML suit One Call : `temp`, `wind_speed`, `wind_deg`, `pressure`, `dew_point`, `wind_gust`,
`rain.1h`/`snow.1h`, au pas de 1 h. Le produit recommandé utilise d'autres champs :
`list.main.temp`, `list.wind.*`, `main.sea_level` et `rain.3h`. Il n'a pas de `dew_point` et son
pas est de 3 h. Le choix du produit change donc à la fois le mapping et la sémantique. La décision
revient à #28.

## Heure d'émission du run
Non fournie en JSON : seuls `dt` et `dt_txt` existent. En XML, `meta.lastupdate` est marqué
« Prototype parameter ». https://openweathermap.org/forecast5
C'est la même chose pour One Call (https://openweathermap.org/api/one-call-3). Il faut donc stocker
notre propre `fetched_at`.

## Sémantique de la pluie
- **5 day / 3 hour :** « Rain volume for last 3 hours ». Le cumul porte sur ]dt−3h, dt], étiqueté
  dt, en UTC (https://openweathermap.org/forecast5). On ne peut pas le comparer à une fenêtre
  station de 1 h : il faudrait le répartir sur trois heures, et on ignore comment la pluie se
  distribue dans ces trois heures. Il faudrait des fenêtres station de 3 h, ce qui reste à décider.
- **One Call 3.0 / 4.0 :** seulement « Precipitation, mm/h ». Le sens de la fenêtre (heure
  précédente ou suivante) et la nature de la valeur (taux ou cumul) sont **non documentés**.
  https://openweathermap.org/api/one-call-3, https://openweathermap.org/api/one-call-4
- **Hourly 4 days :** « Rain volume for last hour ». https://openweathermap.org/api/hourly-forecast

## Modèle, quota, clé
- **Modèle :** propriétaire, « OpenWeather Model » ou OWHL™ (https://openweathermap.org/api/one-call-3,
  https://openweathermap.org/api/one-call-4). La FAQ cite GFS et ECMWF parmi les sources
  (https://openweathermap.org/faq). Le modèle de `/2.5/forecast` n'est pas documenté.
- **Quota :** le plan Free donne 60 appels/min et 1 000 000 appels/mois. One Call donne 1 000
  appels/jour gratuits, puis 0,0015 USD par appel (https://openweathermap.org/full-price).
  La limite par défaut est de 2 000/jour et se règle dans le compte (https://openweathermap.org/faq).
- **Carte bancaire pour One Call :** une carte serait exigée d'après la communauté. Ce n'est pas
  documenté sur les pages officielles consultées
  (https://community.home-assistant.io/t/openweathermap-version-3-0/717870).
- **Clé :** variable proposée `OWM_API_KEY`. La clé est active jusqu'à 2 h après l'inscription.
  https://openweathermap.org/faq
- **Clé dans l'URL (`appid=`) :** masquée (`appid=***`) dans les logs et l'archive brute par
  le contrat commun (#82).

## Licence et archivage
- **Licence :** ODbL pour tous les plans, Free compris. Attribution visible obligatoire :
  « Weather data © OpenWeather ». https://openweathermap.org/full-price
- **Share-alike :** un jeu de données dérivé des données stockées et distribué hors de
  l'organisation doit rester sous ODbL. Aucune clause explicite sur le cache ou l'archivage
  interne : **non documenté** (https://openweathermap.org/full-price, https://openweathermap.org/faq).
- **CC BY-SA :** jamais mentionnée dans les pages consultées.

## Pièges pour l'adaptateur
1. Kelvin par défaut : toujours passer `units=metric`. https://openweathermap.org/forecast5
2. `rain` et `snow` sont absents quand le phénomène n'a pas lieu : les traiter comme 0, puis
   additionner pluie et neige. https://openweathermap.org/forecast5
3. Pas de 3 h : pas d'appariement horaire pour la pluie, et la rafale reste en
   `semantique: inconnue`. https://openweathermap.org/forecast5
4. Pas d'heure de run, et rafraîchissement toutes les 2 h sur le plan Free : plusieurs appels
   peuvent renvoyer la même prévision. On dédoublonne par contenu à la normalisation ; l'archive
   brute reste intacte. https://openweathermap.org/full-price
5. One Call 4.0 : chaque page `next`/`prev` compte comme un appel. https://openweathermap.org/api/one-call-4

## Adaptateur
`src/wsb/providers/openweathermap.py` : un appel par lieu (`lat`, `lon`, `units=metric` du registre),
corps archivé tel quel, erreurs HTTP comprises. Pas de `cnt` ; le quota relève du collecteur.
- `issued_at` vaut `None` : pas d'heure de run, jamais `fetched_at`.
- Relecture : l'URL archivée doit porter `units=metric` (le corps n'a pas d'unités) ; 40 pas
  de 3 h UTC consécutifs, `dt_txt` cohérent avec `dt`, `cod == "200"`, `cnt == len(list)`.
- `precipitation_1h` : `rain.3h` + `snow.3h`, objet absent = 0, au `dt` fourni, sans répartition
  horaire (normalisation #57). Tout écart lève `PayloadError`, sans extraction partielle.
