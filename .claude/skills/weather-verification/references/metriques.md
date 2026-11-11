# Définition des métriques de vérification

Conventions générales sur $N$ paires valides $(\text{prévision } f_i, \text{observation } o_i)_{i=1..N}$ :
- L'erreur est toujours orientée **prévision moins observation** : $e_i = f_i - o_i$ (un biais positif signifie que le modèle surestime).
- Aucune métrique agrégée n'est calculée si $N = 0$.

## 1. Variables continues (MVP — #61)

Variables concernées : `temperature_2m`, `relative_humidity_2m`, `dew_point_2m`, `pressure_msl`, `wind_speed_10m`, `wind_gusts_10m` (et erreurs quantitatives de `precipitation_1h` en complément des scores catégoriels).

| Métrique | Symbole / Colonne | Formule exacte | Rôle |
|---|---|---|---|
| **Effectif** | $N$ (`n`) | $\text{len}(e)$ | Nombre de paires QC-valides dans la cellule |
| **Biais moyen (Mean Error)** | $\text{ME}$ (`me`) | $\frac{1}{N} \sum_{i=1}^N e_i$ | Erreur systématique signée (corrigeable) |
| **Erreur absolue moyenne** | $\text{MAE}$ (`mae`) | $\frac{1}{N} \sum_{i=1}^N |e_i|$ | **Métrique primaire** (robuste aux extrêmes) |
| **Erreur quadratique moyenne** | $\text{RMSE}$ (`rmse`) | $\sqrt{\frac{1}{N} \sum_{i=1}^N e_i^2}$ | Pénalise fortement les grosses erreurs |
| **Écart-type de l'erreur** | $\sigma$ (`sigma`) | $\sqrt{\frac{1}{N} \sum_{i=1}^N (e_i - \text{ME})^2}$ | Dispersion autour du biais ($\text{ddof}=0$, vérifie $\text{RMSE}^2 = \text{ME}^2 + \sigma^2$) |
| **MAE débiaisée (centrée)** | $\text{MAE}_{\text{déb}}$ (`mae_debiaisee`) | $\frac{1}{N} \sum_{i=1}^N |e_i - \text{ME}|$ | Potentiel intrinsèque du modèle après retrait du biais constant |

## 2. Direction du vent : erreur circulaire (MVP — #61)

Variable concernée : `wind_direction_10m` (en degrés $[0^\circ, 360^\circ[$, $360^\circ$ normalisé en $0^\circ$).
Les heures où la station est calme (`vitesse vectorielle < 0,5 m/s`, direction `NULL`, flag `CALME`) sont exclues avant appariement.

Pour chaque paire $(f_i, o_i)$, l'**écart angulaire signé** $e_i \in [-180^\circ, 180^\circ[$ est :
$$e_i = ((f_i - o_i + 180) \bmod 360) - 180$$
où $\bmod$ est le modulo positif (opérateur `%` en Python : `((f - o + 180.0) % 360.0) - 180.0`).
- Exemple : $f = 10^\circ, o = 350^\circ \implies e = +20^\circ$ (et non $-340^\circ$).
- Exemple : $f = 350^\circ, o = 10^\circ \implies e = -20^\circ$.
- Cas limite antipodal : un écart de $180^\circ$ donne $-180^\circ$ ($|-180^\circ| = 180^\circ$).

Une fois les $e_i$ circulaires calculés dans $[-180^\circ, 180^\circ[$, les agrégats $\text{ME}$, $\text{MAE}$, $\text{RMSE}$, $\sigma$ et $\text{MAE}_{\text{déb}}$ s'appliquent directement sur la série des $e_i$.

## 3. Références (baselines) et Skill Score (Phase 2)

Un score absolu dépend de la difficulté météo de la période. Toujours rapporter aux deux baselines :
- **Persistance** : $\hat{f}_{\text{pers}}(t + \Delta t) = o(t)$ (ou valeur à la même heure la veille pour $\Delta t \ge 24\text{ h}$).
- **Climatologie** : moyenne historique pour ce jour de l'année et cette heure UTC.

$$\text{Skill Score (SS)} = 1 - \frac{\text{MAE}_{\text{modèle}}}{\text{MAE}_{\text{référence}}}$$
- $\text{SS} = 1$ : prévision parfaite ; $\text{SS} = 0$ : équivalent à la référence ; $\text{SS} < 0$ : pire que la référence (doit être signalé explicitement dès qu'un modèle ne bat pas la persistance à 6 h).

## 4. Précipitations : scores catégoriels et probabilistes (Phase 2)

Pour un seuil fixé $s \in \{0{,}2\ ;\ 1\ ;\ 5\ ;\ 10\}\text{ mm/h}$, on définit l'événement binaire $F_i = \mathbb{I}(f_i \ge s)$ et $O_i = \mathbb{I}(o_i \ge s)$, puis la table de contingence sur $N = H + M + FA + CN$ paires :
- $H$ (*Hits*) : $f_i \ge s \land o_i \ge s$
- $M$ (*Misses*) : $f_i < s \land o_i \ge s$
- $FA$ (*False Alarms*) : $f_i \ge s \land o_i < s$
- $CN$ (*Correct Negatives*) : $f_i < s \land o_i < s$

| Métrique | Formule | Interprétation |
|---|---|---|
| **POD** (Probability of Detection) | $\frac{H}{H + M}$ | Fraction des pluies observées qui ont été prévues ($[0, 1]$) |
| **FAR** (False Alarm Ratio) | $\frac{FA}{H + FA}$ | Fraction des pluies prévues qui ne sont pas tombées ($[0, 1]$, optimal $= 0$) |
| **FBI** (Frequency Bias Index) | $\frac{H + FA}{H + M}$ | $>1$ : sur-prévoit la fréquence de pluie ; $<1$ : sous-prévoit |
| **CSI** (Critical Success Index) | $\frac{H}{H + M + FA}$ | Score d'intersection sans les vrais négatifs ($[0, 1]$) |
| **ETS** (Equitable Threat Score) | $\frac{H - H_e}{H + M + FA - H_e}$ avec $H_e = \frac{(H + M)(H + FA)}{N}$ | CSI corrigé des succès dus au hasard ($[-1/3, 1]$, $0$ = hasard) |

Lorsque le fournisseur fournit une probabilité $p_i \in [0, 1]$ pour l'événement $o_i \in \{0, 1\}$ :
- **Brier Score** : $\text{BS} = \frac{1}{N} \sum_{i=1}^N (p_i - o_i)^2$ (optimal $= 0$).
- **Brier Skill Score** : $\text{BSS} = 1 - \frac{\text{BS}}{\text{BS}_{\text{clim}}}$ où $\text{BS}_{\text{clim}} = \bar{o}(1 - \bar{o})$ avec $\bar{o} = \frac{1}{N}\sum o_i$.

## 5. Significativité statistique et sélection (Phase 2)

- **Bootstrap par blocs mobiles** (*moving block bootstrap*) : $B = 1000$ tirages avec blocs contigus de longueur $L \in [3, 7]\text{ jours}$ pour préserver l'autocorrélation temporelle. Fournit l'IC à 95 % (percentiles $2{,}5\,\%$ et $97{,}5\,\%$) et la probabilité de supériorité $P(A \text{ meilleur}) = \frac{1}{B}\sum_{b=1}^B \mathbb{I}(\text{MAE}_A^{(b)} < \text{MAE}_B^{(b)})$.
- **Test de Diebold–Mariano (HAC)** : sur la série des différences de perte $d_t = |e_{A,t}| - |e_{B,t}|$, tester $H_0: \mathbb{E}[d_t] = 0$ avec l'estimateur de variance Newey–West (troncature adaptée à l'horizon).
- **Comparaisons multiples** : appliquer la procédure de Benjamini–Hochberg (contrôle du FDR à $\alpha = 0{,}05$) sur l'ensemble des p-valeurs de la grille `(fournisseur × variable × lead_bin)`.
- **Règle de décision** : un fournisseur gagnant n'est déclaré (`status = selected`) que si $N \ge 200$, l'IC à 95 % de la différence avec le second ne contient pas $0$, l'écart dépasse `uncertainty_floor`, et l'avantage persiste sur 2 périodes consécutives (hystérésis). Sinon `tied` ou `insufficient_data`.
