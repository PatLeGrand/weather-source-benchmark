# Tables normalisées

Migration `0004` (#40), appliquée avec `make migrate`. Les dates sont des `timestamptz` ;
les connexions `create_engine_utc` les lisent en UTC. Le référentiel vient de `wsb seed`.

- `observations` : station, variable canonique, `valid_time`, valeur dans l'unité canonique,
  `window_start/end`, flags QC initiaux et `payload_id` vers l'archive brute.
- `forecast_runs` : `provider_model_id` (source fournisseur/modèle du registre), lieu,
  `issued_at` réel, `fetched_at` et payload initial. Cela couvre aussi les modèles propriétaires
  dont le modèle numérique sous-jacent est inconnu.
- `forecasts` : run, variable, `valid_time`, valeur, fenêtres, `lead_time_hours`, probabilité
  facultative (fraction entre 0 et 1) et payload d'origine de chaque valeur.
- `qc_events` : station, variable, période, flag, détails JSON, version d'algorithme et
  observation facultative. Un trou de données peut être signalé sans observation.
- `provider_incidents` : fournisseur, date, type, message masqué, détails JSON ; lieu et
  payload facultatifs pour pouvoir signaler une panne avant réception d'une réponse.
- `provider_calls` (migration `0005`, #54) : un appel HTTP fournisseur par ligne, enregistré
  avant l'envoi ; compteur de quota persistant, compté par jour UTC.
- `payload_normalisations` (migration `0011`, #137) : une ligne par traitement d'un payload
  fournisseur (version du normaliseur, succès ou échec avec motif). Un payload traité n'est plus
  re-parsé ; `wsb normalize-forecasts --retraiter` ou une nouvelle version le re-parse.

Les fenêtres sont soit toutes deux absentes (instantané), soit strictement croissantes avec
`window_end = valid_time` (fin de fenêtre). Les valeurs non finies sont refusées ; les valeurs
hors plage physique restent stockables pour être signalées par QC.

Un run publié est unique par `(provider_model_id, location_id, issued_at)`. Ses prévisions
sont uniques par `(run_id, valid_time, variable_id)` : cela impose l'unicité fournisseur /
modèle / lieu / émission / validité / variable. Recollecter le même run ne crée pas une nouvelle
prévision ; plusieurs payloads peuvent compléter le run, chacun restant traçable.
Sans émission publiée, `issued_at` reste NULL : le snapshot est identifié par la source,
le lieu et `fetched_at`. Son échéance reste NULL. Sinon un trigger calcule les heures
fractionnaires depuis l'émission, refuse une échéance fournie incohérente ou une validité
antérieure à l'émission. Les deux tables de mesures ont un index sur `valid_time`.

Ces tables sont en **ajout seul** : triggers refusant UPDATE/DELETE/TRUNCATE et rôle
`wsb_app` limité à SELECT/INSERT, comme l'archive brute. Au rejeu, utiliser
`INSERT … ON CONFLICT DO NOTHING`, jamais un upsert qui modifie une ligne.
Le downgrade refuse toute table non vide.

Les contrôles QC ultérieurs ajoutent des événements : ils ne modifient pas `observations`.
Le moteur QC (#58) devra combiner les flags initiaux et les événements de sa version pour
filtrer les mesures. Le mécanisme de recalcul versionné (#59) reste à définir : il ne peut
pas purger ces tables avec le rôle applicatif. Cette migration ne normalise aucune donnée
(#56 et #57).

## Normalisation des observations (#56)
`wsb normalize-observations` (module `wsb.pipeline.observations`) transforme les envois
station archivés en lignes horaires selon `config/variables.yaml` : heure de réception UTC,
unités canoniques, `payload_id` du dernier échantillon utilisé. Une heure H n'est calculée
qu'une fois close (un envoi reçu à H + 45 min ou après) ; les envois sans horloge
synchronisée ou en quarantaine sont ignorés. Relancer ne crée aucun doublon.
Pression : seule `pressure_msl` (champ `baromin`) existe ; la pression station n'est pas
transmise par la console. Vent calme : pas de direction, un `qc_events` `CALME`.

## Appariement (#60)
`wsb pair` (module `wsb.pipeline.appariement`, `algorithm_version = "appariement-1"`) remplit
la table dérivée `pairs` (migration `0006`) : chaque observation est appariée à toutes les
prévisions de la location de sa station, même variable et même `valid_time` ; fenêtres égales
en plus pour les variables appariées par fenêtre. `error` = prévision − observation (écart
ramené dans [-180, 180[ pour la direction). `lead_bin` : `0-6`, `6-24`, `24-48`, `48-72`, `72+`
(borne basse incluse). Sans émission publiée, échéance et tranche restent NULL.
`qc_ok` = aucun flag excluant (flags initiaux + `qc_events` `qc-1`) **et** station en service
(#158) : `commissioned_on` renseignée et observation (début de fenêtre, sinon `valid_time`) à
partir de 00:00 UTC ce jour-là. Sans date, aucune paire de la station n'est exploitable
(`insufficient_data` dans `wsb report`). `qc_ok` est rafraîchi à chaque passage ; c'est la
seule colonne mise à jour. Relancer ne crée aucun doublon ; après avoir renseigné la date,
relancer `wsb pair`, puis les métriques sur toute la période concernée (le job quotidien ne
recalcule que les derniers jours).

## Métriques (#61, #143)
Le module `wsb.pipeline.metriques` (`algorithm_version = "metriques-2"`) agrège les paires
QC-valides (`qc_ok = true`, hors snapshots sans `lead_bin`) dans la table dérivée
`metric_aggregates` (migrations `0007`, `0013`) par `(provider_model_id, variable_id, lead_bin,
fenetre, period_start, period_end, strate_type, strate)` : `n`, `me`, `mae`, `rmse`, `sigma`
(`ddof=0`), `mae_debiaisee`, `statut` et l'IC 95 % de `me`, `mae` et `rmse`.
- `fenetre = jour` : une journée UTC, strate `toutes`, sans IC (`statut = sans_ic`).
- `30j`, `90j`, `cumul` (depuis la première paire exploitable) : calculées chaque jour jusqu'à
  J-1, stratifiées, avec IC bootstrap (ci-dessous). L'historique des fenêtres est conservé.
- Strates, en UTC : `heure` (tranches de 3 h, `00-03` … `21-24`), `saison` (`DJF`, `MAM`, `JJA`,
  `SON`), `precipitation` (`precipitant` si la station mesure ≥ 0,2 mm sur l'heure, sinon
  `sec`), `vent` (`fort` si le vent moyen mesuré ≥ 5,5 m/s, Beaufort 4, sinon `faible`). Le
  régime vient de l'observation QC-valide de la même station et heure ; sans elle, la paire
  n'entre dans aucune strate de ce régime.
- `statut = ok` seulement avec IC. Sous 50 paires ou 3 blocs : `insufficient_data`, sans IC.
  La vue `grafana.metriques` n'expose les scores que pour `ok`. Pas de conclusion saisonnière
  sous un an de données.
- Chaque score porte sur les paires de sa source, pas sur l'intersection des `valid_time` :
  la vue décrit une source, elle ne classe pas (classement : `wsb report`). Précipitations
  exclues de la vue : voir les scores catégoriels (`wsb precip`).

## Intervalles de confiance (#141)
`wsb.pipeline.bootstrap` (`bootstrap-cbb-1`) donne l'IC 95 % du biais, du MAE et du RMSE d'une
cellule, et la différence **appariée** entre deux sources sur leurs `valid_time` communs.
- Bootstrap circulaire par blocs ; l'unité tirée est le `valid_time` (tous runs et stations).
- Bloc : règle de Politis–White, jamais moins de 24 h, sur une grille horaire réelle (les trous
  restent vides). IC percentile, B = 1000 (200 au minimum), graine 141.
- Moins de 50 paires (`N_MIN`, 200 avant le 2026-12-17) ou de 3 blocs : `insufficient_data`,
  aucun IC.
- Différence : `tied` si l'IC contient 0 ou si l'écart est sous le plancher de la station.

`wsb report` affiche ces IC (`--replicats`, `--graine` ; `--replicats 0` = sans IC). Il lit le
plancher en base ; `--plancher` le remplace. Les IC par cellule et par strate
sont stockés dans `metric_aggregates` (#143) ; les différences entre sources ne le sont pas.
Chaque paire est aussi testée par **Diebold–Mariano** (#142) : variance HAC de Newey–West,
troncature = max(échéance haute de la tranche, 24 h, règle de Newey–West, bande d'Andrews),
correction de Harvey–Leybourne–Newbold, loi de Student. Les p-valeurs sont ajustées par
**Benjamini–Hochberg** sur les paires de chaque tranche. Verdict : un gagnant seulement si l'IC
du ΔMAE exclut 0 **et** la p ajustée (perte absolue) est sous 5 % ; sinon `tied`.

## P(meilleur) (#198)
`reliability_scores` (migration `0019`, dérivée, `p-meilleur-1`) : par variable, tranche
d'échéance et fenêtre (`90j`, `cumul`, finissant à J-1, calculées par le job quotidien), une
ligne par source avec `n`, `mae`, `p_meilleur`, bloc, B et graine.
- Toutes les sources sur les mêmes `(lieu, valid_time)` (intersection) et, à chaque réplicat
  du bootstrap par blocs, les mêmes poids. `p_meilleur` = part des réplicats où la source a le
  plus petit MAE ; ex æquo partagés, somme 1 par cellule.
- Sous 50 paires communes : `insufficient_data` ; une seule source : `source_unique`.
- Source **arrêtée** dans une tranche (dernière paire plus de 7 jours avant celle de la source la
  plus récente) : exclue de la tranche avant l'intersection, ici comme dans les sélections (MAE
  et pluie), et nommée dans le motif. Sinon elle réduit la comparaison à sa période d'activité.
- Pluie exclue (MAE inadapté). Aucun score composite ni 0–100 : la confiance est cette
  probabilité.

## Sélection de la pluie (#220)
`wsb precip --since 90d --selection` (`selection-pluie-ets-2`) : par station et tranche, sur
les `valid_time` communs à toutes les sources, au seuil de 0,2 mm/h (« il pleut »).
- Critère : **ETS** (plus grand = meilleur). Ni le MAE ni le Brier d'une prévision oui/non
  (taux d'erreur) ne conviennent, car ils récompensent une source qui ne prévoit jamais de pluie.
- P(meilleur) sur l'ETS, comme #198. Le premier est comparé à chaque autre source par
  différence appariée (bootstrap par blocs, mêmes poids). Les p-valeurs sont ajustées par
  Benjamini-Hochberg sur toutes les comparaisons.
- `selected` si l'IC du ΔETS exclut 0 et que la p BH est < 5 % contre chaque source, et la
  règle des jumelles (#210) s'applique. Sinon `tied`, ou `insufficient_data` sous 50 paires.
- Journalisé chaque semaine (#257) par le job des sélections, sur les mêmes périodes (90 j,
  cumul), stations regroupées et sans hystérésis. Le journal porte `score` (`mae` ou `ets`) et
  `seuil` (migration 0023) ; `wsb report --variable precipitation_1h` et `/api/selections`
  l'affichent avec l'ETS, le ΔETS au premier et son IC.

## API scores et décisions (#203)
Lecture seule, sans calcul. `GET /api/scores` : par variable, tranche et fenêtre (`30j`, `90j`,
`cumul`), dernière période de `metric_aggregates` (strate `toutes`, plus récente fin puis plus
récent début : deux périodes ne sont jamais mêlées ; une source calculée sur un autre début
en est absente) et, par source, MAE, RMSE
et biais avec IC 95 %, N et P(meilleur) (`reliability_scores`). Sans IC : IC `null`, pas de
P(meilleur), `classee: false`. `GET /api/selections` : dernière décision par cellule, dont
`insufficient_data`, avec `expiree` si `valide_jusqu_au` est passé. Filtres : `variable`,
`lead_bin`, `fenetre` ; `paires` compte les paires de la variable et de la tranche filtrées.
Contrat détaillé : docstring de `src/wsb/api/lecture.py`.
`GET /api/meteo?lieu=…&heures=…` (#266) compose la prévision de l'appli : source retenue si
`selected`, médiane des sources indiscernables si `tied`, médiane de toutes sinon (règle dans
`src/wsb/api/meteo.py`) ; OpenWeatherMap et WeatherAPI, sans heure d'émission, restent à part.

## Plancher d'incertitude (#168)
`uncertainty_floors` (migration `0014`, ajout seul) : un plancher par station et variable,
`racine(capteur² + représentativité²)` dans l'unité canonique. Valeurs par défaut et
justifications dans `config/planchers.yaml` ; la précision constructeur de la station
(`capteurs.<variable>.precision`) remplace la composante capteur. `wsb seed` ajoute une version
datée (`valid_from`, UTC) quand une valeur change, sans jamais modifier l'ancienne. Sur une
période qui couvre plusieurs versions, le rapport prend la plus grande ; la première vaut aussi
pour le passé. Pas de plancher pour la pluie (scores catégoriels).

## Journal des décisions (#200)
`selections` (migration `0018`, ajout seul) : une décision par cellule (variable, tranche
d'échéance, fenêtre `30j`/`90j`/`cumul`) et période. `status` : `selected` (source retenue et
sa P(meilleur)), `tied` (au moins deux sources indiscernables) ou `insufficient_data` ; aucune
source retenue dans les deux derniers cas. `candidats` (JSON) garde, par source, N, MAE, IC du
MAE et P(meilleur) ; plus `motif`, `algorithm_version`, `decide_le` et `valide_jusqu_au` (UTC).
Contrairement aux autres tables dérivées, rien n'est réécrit : un recalcul (autre période ou
autre version de l'algorithme) ajoute une décision,
la plus récente fait foi, les anciennes restent comparables. Une seule décision par cellule,
période et version d'algorithme (index unique `ux_selections_periode`, migration `0021`) : un
job rejoué ne double pas le journal. Écriture et lecture : `wsb.pipeline.selections`
(`journaliser`, `dernieres_decisions`). Calcul : job `selections` (`wsb.pipeline.selection_hebdo`).
S'il passe avant le job quotidien, il décide sur la dernière P(meilleur) d'au plus 3 jours et
signale les fenêtres absentes ; au-delà, il échoue. Une décision précédente expirée n'entre pas
dans l'hystérésis.

