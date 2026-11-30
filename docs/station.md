# Station météo — collecte Weather Underground

La **VEVOR YT60234** envoie ses mesures de la console par Wi-Fi vers Weather Underground (station
**ISOREL43**). Les relevés sont disponibles jusqu’à toutes les **5 minutes**.

Console → Wi-Fi → Weather Underground → `wsb station-wu` → archive brute → normalisation

Configurer `WU_API_KEY` et `WU_STATION_ID` dans `.env` (avec `UV_ENV_FILE=.env`) ou dans
`/etc/wsb/.env` sur le serveur. La clé ne doit jamais entrer dans le dépôt. Lancer
`uv run wsb station-wu --station sta-01` environ toutes les **10 minutes**, soit environ
**150 appels/jour**, pour un quota annoncé de **1 500 appels/jour**.

Chaque réponse est archivée telle quelle (erreurs HTTP comprises), clé masquée dans l'URL. Chaque
jour écoulé (au plus les 7 derniers) est clos une fois par `history/all`, ce qui rattrape aussi une
coupure ; un jour sans donnée (204) est clos, un jour en échec (5xx) est redemandé au passage
suivant.

La normalisation date chaque relevé par `obsTimeUtc` (UTC), ignore un relevé de moins de 5 min
(intervalle peut-être ouvert) et garde la première version archivée d'un même relevé. Seuils de
complétude : 1 relevé sur 10 min (chacun est déjà une moyenne 5 min), 9 sur 1 h. Un relevé arrivé
par `history/all` après le calcul de son heure est ignoré (insertion `ON CONFLICT DO NOTHING`,
archive immuable) : l'heure reste `INCOMPLETE`.

L'API est demandée en unités américaines (°F, mph, pouces, inHg), converties en unités SI lors de
la normalisation. La précision de température est **±1 °C**. Un écart inférieur entre fournisseurs
ne permet pas de les départager.

## Plus tard : Raspberry Pi

Un Raspberry Pi pourra collecter directement les envois de la console par interception DNS, sans
dépendance au cloud. Si la console passe en HTTPS, la réception radio par `rtl_433` à 915 MHz est
une autre piste. Voir les issues
[#41](https://github.com/PatLeGrand/weather-source-benchmark/issues/41) et
[#42](https://github.com/PatLeGrand/weather-source-benchmark/issues/42).
