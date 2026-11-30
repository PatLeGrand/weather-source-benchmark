# Pièges méthodologiques et physiques

## 1. Paradoxe de la prévision « toujours sec » sur les précipitations
Dans un climat où il pleut 8 % des heures, un modèle fictif qui prévoit `0 mm` en permanence obtient un MAE très bas (souvent meilleur qu'un modèle physique légèrement décalé d'une heure qui subit une « double pénalité » : fausse alarme à $t$ et manqué à $t+1$).
- **Règle** : ne jamais classer les précipitations sur le MAE ou le RMSE seuls. Toujours évaluer POD, FAR, CSI, ETS par seuils ($\ge 0{,}2\text{ mm}$ [1 basculement d'auget de $0{,}254\text{ mm}$], $1\text{ mm}$, $5\text{ mm}$, $10\text{ mm}$) et vérifier le biais de fréquence (FBI).

## 2. Discontinuité $0^\circ / 360^\circ$ et calme sur le vent
- Une moyenne arithmétique entre $350^\circ$ et $10^\circ$ donne $180^\circ$ (sud au lieu de nord) et un écart linéaire donne $340^\circ$ au lieu de $20^\circ$.
- **Règle** : utiliser exclusivement la moyenne vectorielle $(u, v)$ pondérée par la vitesse à la normalisation (#56) et l'écart circulaire `((f - o + 180) % 360) - 180` au calcul des métriques (#61).
- Sous $0{,}5\text{ m/s}$ de vitesse vectorielle moyenne, la girouette n'a plus de sens physique : la direction normalisée est `NULL` avec flag `CALME` (jamais `0`, qui signifie plein nord).

## 3. Décalage des fenêtres d'accumulation
Les fournisseurs étiquettent une valeur horaire à `14:00 UTC` selon trois conventions différentes :
- cumul rétrospectif sur `]13:00, 14:00]` (`somme_heure_precedente`) ;
- cumul prospectif sur `]14:00, 15:00]` (`somme_heure_suivante`) ;
- cumul depuis le début du run (`cumul_depuis_debut_du_run`).
Un décalage d'une heure détruit les scores horaires de pluie et de rafales.
- **Règle** : la normalisation (#57) ramène tout à `]window_start, window_end]` avec `window_end = valid_time` en UTC. L'appariement (#60) des variables à fenêtre (`precipitation_1h`, `wind_gusts_10m`) exige l'égalité stricte `(window_start, window_end)` ; une prévision tri-horaire n'est jamais appariée à une observation horaire.

## 4. Biais de survie (données manquantes non aléatoires)
Si le fournisseur A tombe en panne ou dépasse son quota pendant un épisode d'orage violent alors que le fournisseur B continue d'émettre, calculer le MAE de chacun sur ses propres heures disponibles favorise artificiellement A (évalué uniquement par beau temps).
- **Règle** : toute comparaison entre fournisseurs se fait sur l'**intersection stricte** des `valid_time` présents chez tous les fournisseurs comparés et QC-valides à la station. Le taux de complétude (#63) est présenté à part.

## 5. Autocorrélation et illusion de taille d'échantillon
$N = 720$ heures sur un mois ne représente pas 720 tirages indépendants : lors d'un blocage anticyclonique ou d'une vague de chaleur mal prévue, l'erreur reste corrélée sur plusieurs jours. Un test de Student ou un bootstrap i.i.d. sous-estime la largeur de l'IC d'un facteur 3 à 5.
- **Règle** : bootstrap par blocs (blocs de 3 à 7 jours) et test de Diebold–Mariano avec variance HAC (Newey–West).

## 6. Fuite temporelle (data leakage) en post-traitement / ML
Un découpage aléatoire (train/test split ou k-fold aléatoire) place dans le jeu d'entraînement les heures $t-1$ et $t+1$ encadrant l'heure de test $t$. Par continuité météorologique, le modèle mémorise la trajectoire et affiche des performances illusoires.
- **Règle** : découpage strictement chronologique (fenêtre glissante ou extensible, avec purge d'un tampon égal à l'échéance maximale entre train et test).

## 7. Limites physiques de la station de référence (VEVOR YT60234)
- **Pluviomètre non chauffé** : par gel ($T \le +2\ ^\circ\text{C}$ à $H$ ou $T \le 0\ ^\circ\text{C}$ dans les 72 h précédentes), la neige ne bascule pas les augets puis fond d'un coup plus tard $\implies$ flag `PRECIP_SOLIDE_POSSIBLE` (exclu des scores).
- **Remise à zéro du compteur de pluie** : `dailyrainin` repart à zéro vers minuit local de la console ; seules les baisses confirmées autour de minuit local sont acceptées, toute autre baisse pose `COMPTEUR_ANORMAL` (exclu).
- **Plancher d'incertitude (`uncertainty_floor`)** : précision capteur ($\pm 1\ ^\circ\text{C}$ en température), abri non ventilé (surchauffe radiative par vent faible $\implies$ `RADIATION_ERROR`) et représentativité (point local vs maille de 1 à 25 km). Ne jamais interpréter un écart inférieur à `uncertainty_floor`.
- **Non-indépendance des sources** : plusieurs agrégateurs commerciaux redistribuent le même modèle global (ex. GFS ou IFS). Toujours vérifier `model_id` dans `provider_models`.
