# Variables comparées (MVP)

Détail complet : [`config/variables.yaml`](../config/variables.yaml).

## La règle d'or
**Tout est en UTC, et une fenêtre est étiquetée par son heure de fin.**
« Pluie de 14:00 » = pluie tombée entre 13:00 (exclu) et 14:00 (inclus). Chaque fournisseur
est ramené à cette convention avant toute comparaison. L'heure de la station est l'heure de
**réception** par notre collecteur, pas l'horloge de la console.

## Les 8 variables comparées
| Code | Unité | Valeur station retenue pour l'heure H |
|---|---|---|
| `temperature_2m` · `relative_humidity_2m` · `dew_point_2m` · `pressure_msl` | °C · % · °C · hPa | mesure la plus proche de H (± 5 min, figée à H+5 min) |
| `wind_speed_10m` | m/s | moyenne des 10 dernières minutes |
| `wind_direction_10m` | ° | moyenne vectorielle des 10 dernières minutes |
| `wind_gusts_10m` | m/s | maximum de l'heure écoulée |
| `precipitation_1h` | mm | cumul de l'heure écoulée |

S'y ajoute le rayonnement solaire `shortwave_radiation` (W/m², moyenne des 10 dernières
minutes) : il sert seulement au contrôle de surchauffe de la température (`docs/qc.md`) et
n'est comparé à aucun fournisseur.

## Trois pièges
- **Pluie** : le cumul du jour de la console repart à zéro à minuit *local*. On additionne
  les hausses du compteur et on n'accepte une remise à zéro que vers minuit ; toute autre
  baisse du compteur exclut l'heure au lieu de créer de la pluie.
- **Neige** : le pluviomètre n'est pas chauffé, donc la pluie mesurée par temps froid est
  exclue. En pratique, on ne compare la pluie qu'à la saison chaude.
- **Pression** : la console la ramène au niveau de la mer selon un réglage manuel, qu'il
  faut calibrer une fois contre une station officielle voisine (#23).

Une valeur douteuse n'est jamais effacée : elle reçoit un flag et sort des scores.
Tant que la fiche d'un fournisseur (#24–#27) n'a pas confirmé la sémantique d'une
variable, cette variable n'est pas comparée pour ce fournisseur.
