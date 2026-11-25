# Station météo — collecte Weather Underground

La **VEVOR YT60234** envoie ses mesures de la console par Wi-Fi vers Weather Underground
(station **ISOREL43**). Les relevés sont disponibles jusqu’à toutes les **5 minutes**.
[Documentation de l’API PWS](https://www.wunderground.com/pws-api/observations/historical/1day-rapid)

Console → Wi-Fi → Weather Underground → `wsb station-wu` → archive brute → normalisation

Configurer `WU_API_KEY` et `WU_STATION_ID` dans `.env` (avec `UV_ENV_FILE=.env`)
ou dans `/etc/wsb/.env` sur le serveur. La clé ne doit jamais entrer dans le dépôt.
Lancer `uv run wsb station-wu --station sta-01` environ toutes les **10 minutes**, soit
environ **150 appels/jour**, pour un quota annoncé de **1 500 appels/jour**
([annonce WU pour les contributeurs](https://github.com/eclipse-archived/smarthome/issues/6669)).

Chaque réponse est archivée en octets bruts, y compris les erreurs HTTP, avec la clé
masquée dans l'URL. La collecte rattrape depuis la dernière réponse HTTP 200 jusqu'à hier
(date locale de la console), dans la limite des sept derniers jours, puis demande la
journée courante. Sans historique archivé, elle ne demande que la journée courante.
Une réponse identique est dédoublonnée. Les dates de réception sont en UTC.

L'API est demandée en unités américaines (°F, mph, pouces, inHg), converties en unités SI
lors de la normalisation. La précision de température est **±1 °C**. Un écart inférieur
entre fournisseurs ne permet pas de les départager.

## Plus tard : Raspberry Pi

Un Raspberry Pi pourra collecter directement les envois de la console par interception
DNS, sans dépendance au cloud. Si la console passe en HTTPS, la réception radio par
`rtl_433` à 915 MHz est une autre piste. Voir les issues
[#41](https://github.com/PatLeGrand/weather-source-benchmark/issues/41) et
[#42](https://github.com/PatLeGrand/weather-source-benchmark/issues/42).
