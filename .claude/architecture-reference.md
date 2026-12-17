# Plateforme de comparaison et sélection de sources météorologiques
## Document d'architecture — v1.0 (validée)

> Statut : **v1.0 validée le 2026-11-11 (UTC) par Patrick et Zohra**.
> Le développement est en cours ; la sortie MVP reste à démontrer.

---

# 1. Analyse du problème

## 1.1 De quoi s'agit-il réellement ?

Ce projet n'est pas d'abord un projet d'IA. C'est un projet de **vérification de
prévisions** (*forecast verification*), une discipline scientifique établie et normalisée
par l'OMM/WMO. Le cœur du travail est :

1. capturer des prévisions **au moment où elles sont émises**,
2. capturer des observations,
3. les apparier correctement dans le temps,
4. calculer des erreurs,
5. décider si une différence d'erreur entre deux fournisseurs est **réelle ou du bruit**.

L'étape 5 est celle que la plupart des projets amateurs ratent. Et les étapes 1 et 3 sont
celles où l'on perd irrémédiablement des données.

## 1.2 Les trois vérités inconfortables

**(A) Une prévision non archivée est perdue pour toujours.**
La quasi-totalité des APIs météo ne renvoient que la prévision *actuelle*. Il n'existe pas
de « rejeu ». Si vous ne stockez pas aujourd'hui la prévision émise aujourd'hui pour
après-demain, vous ne pourrez jamais l'évaluer. **Conséquence architecturale majeure : la
boucle d'archivage doit être le tout premier composant construit, et le plus fiable de tout
le système.** Les analyses, le dashboard, les agents peuvent attendre 6 mois. Pas l'ingestion.

**(B) Les fournisseurs ne sont pas indépendants.**
Open-Meteo, WeatherAPI, OpenWeather, Weatherbit, Tomorrow.io… servent en grande partie les
mêmes modèles sous-jacents (ECMWF IFS, NOAA GFS, DWD ICON, Météo-France ARPEGE/AROME).
Comparer 5 fournisseurs qui redistribuent tous GFS revient à comparer 5 emballages du même
produit. **Il faut donc modéliser explicitement le couple (fournisseur, modèle sous-jacent)**
et non le fournisseur seul, sinon les conclusions seront scientifiquement creuses.

**(C) Votre station n'est pas la vérité.**
Elle a une incertitude propre (capteur + exposition + représentativité). Si l'écart entre
deux fournisseurs est plus petit que l'incertitude de votre référence, **il n'est pas
mesurable**. Cette notion de « plancher d'incertitude » doit être un objet de première
classe dans le système (§9).

## 1.3 Ce que le système doit produire

Une réponse à la question : *« pour la zone Z, la variable V et l'horizon H, quel fournisseur
minimise l'erreur, avec quel degré de certitude statistique, sur quelle période et sur
combien d'observations ? »*

Toute sortie qui ne précise pas **N (taille d'échantillon), la période, l'horizon et
l'intervalle de confiance** est une sortie non scientifique.

---

# 2. Architecture globale proposée

## 2.1 Décision structurante n°1 : où met-on l'IA ?

| Option | Description | Avantages | Inconvénients |
|---|---|---|---|
| **A. Pipeline agentique au runtime** | Un orchestrateur LLM décide à chaque cycle quoi collecter, quoi analyser, comment scorer | « Moderne », flexible, s'adapte seul | Non déterministe, non reproductible scientifiquement, coûteux (appels LLM 24/7), difficile à tester, échoue silencieusement, aucune garantie que la collecte de 3 h du matin ait eu lieu |
| **B. Pipeline déterministe + agents au *développement*** | Le runtime est un DAG classique (cron → collecte → QC → appariement → métriques). Les agents servent à *construire* et à *rechercher*, pas à exécuter | Reproductible, testable, bon marché, fiable, résultats défendables | Moins spectaculaire ; l'ajout d'un fournisseur demande un humain dans la boucle |
| **C. Hybride** | Pipeline déterministe + un agent offline périodique (veille fournisseurs) + narration LLM des rapports | Le meilleur des deux : l'IA est là où elle apporte vraiment | Deux paradigmes à maîtriser |

**Recommandation : option C.**
*Pourquoi :* la valeur du projet est la **crédibilité des chiffres**. Un LLM dans le chemin
critique détruit la reproductibilité (même entrée → sortie différente) et ajoute un mode de
panne là où on veut du 99,9 % d'uptime d'ingestion. En revanche, la veille de fournisseurs
(lire des docs d'API hétérogènes, comparer des offres) est une tâche ouverte, non
structurée : c'est exactement là qu'un agent excelle.

**Règle du projet à graver : aucun LLM ne calcule, ne classe, n'impute ou ne sélectionne. Un
LLM peut lire, rechercher, proposer du code, et raconter un résultat déjà calculé.**

## 2.2 Vue en couches

```
┌──────────────────────────────────────────────────────────────────────┐
│  L6  SERVING        API FastAPI (lecture) · Dashboard · Rapports     │
├──────────────────────────────────────────────────────────────────────┤
│  L5  DÉCISION       Scoring de fiabilité → Sélection par (zone,      │
│                     variable, horizon) → Journal des décisions       │
├──────────────────────────────────────────────────────────────────────┤
│  L4  MÉTRIQUES      MAE / RMSE / biais / scores catégoriels /        │
│                     skill scores / bootstrap / tests de significativité│
├──────────────────────────────────────────────────────────────────────┤
│  L3  APPARIEMENT    Jointure obs ↔ prévision sur (lieu, variable,    │
│                     valid_time) + calcul du lead_time                │
├──────────────────────────────────────────────────────────────────────┤
│  L2  QUALITÉ (QC)   Contrôles déterministes, flags, jamais de        │
│                     suppression · détection de dérive capteur        │
├──────────────────────────────────────────────────────────────────────┤
│  L1  NORMALISATION  Unités SI, UTC, variables canoniques,            │
│                     sémantique des fenêtres d'accumulation           │
├──────────────────────────────────────────────────────────────────────┤
│  L0  INGESTION      Adaptateurs station + adaptateurs fournisseurs   │
│                     → ARCHIVE BRUTE IMMUABLE (payloads horodatés)    │
└──────────────────────────────────────────────────────────────────────┘
        ▲ ordonnanceur (cron/Prefect)      ▲ monitoring / alertes
```

**Principe clé : L0 écrit une archive brute immuable.** Toutes les couches supérieures sont
des transformations *rejouables*. Si votre logique de QC ou de métrique est fausse au mois 8,
vous recalculez tout depuis L0. Si vous n'avez pas gardé le brut, vous avez perdu 8 mois.

## 2.3 Flux temporel

- **À chaque envoi de la console** (intervalle à mesurer) : réception de l'envoi Weather
  Underground intercepté localement (§13.3), pas de lecture du cloud.
- **Toutes les 1–6 h** : snapshot des prévisions de chaque fournisseur (un « run » d'émission).
- **Toutes les heures** : normalisation + QC des nouvelles données.
- **Une fois par jour** : appariement des observations désormais disponibles avec toutes les
  prévisions qui les visaient ; calcul des erreurs.
- **Une fois par semaine** : agrégation des métriques, recalcul des scores et des sélections,
  écriture au journal des décisions.
- **Une fois par mois** (agent) : veille fournisseurs, rapport soumis à validation humaine.

---

# 3. Composants nécessaires

| # | Composant | Nature | Rôle |
|---|---|---|---|
| C1 | `station-collector` | Service | Reçoit l'envoi WU intercepté de la console (§13.3), écrit le brut |
| C2 | `provider-collector` | Service + adaptateurs | Un adaptateur par fournisseur, interface commune, écrit le brut |
| C3 | `raw-archive` | Stockage | Payloads JSON gzip, partitionnés par date/source, immuables, hash de contenu |
| C4 | `normalizer` | Bibliothèque | Unités → SI, temps → UTC, mapping vers variables canoniques |
| C5 | `qc-engine` | Bibliothèque | Contrôles déterministes, pose des flags |
| C6 | `pairing-engine` | Bibliothèque | Construit les paires (obs, prévision, lead_time) |
| C7 | `metrics-engine` | Bibliothèque | Scores continus, catégoriels, circulaires + IC bootstrap |
| C8 | `scoring-selector` | Bibliothèque | Agrège, teste la significativité, sélectionne, journalise |
| C9 | `scheduler` | Infra | Déclenche, réessaie, alerte en cas d'échec |
| C10 | `provider-registry` | Données + code | Catalogue fournisseurs / modèles / limites / coûts / licences |
| C11 | `monitoring` | Infra | Complétude d'ingestion, latences, quotas, santé de la station |
| C12 | `api` | Service | Lecture seule : scores, sélections, séries |
| C13 | `dashboard` | UI | Visualisation (phase 2+) |
| C14 | `research-agent` | Agent (offline) | Veille fournisseurs, rapports sourcés |

Notez que **11 composants sur 14 sont du logiciel classique**. C'est normal et c'est sain.

---

# 4. Rôle de l'IA / du LLM

## 4.1 Où le LLM apporte une valeur réelle

| Usage | Pourquoi le LLM est le bon outil | Garde-fou |
|---|---|---|
| **Veille fournisseurs** | Lire des docs d'API hétérogènes, comparer des offres, extraire limites/coûts/couverture : tâche non structurée, en texte libre | Chaque affirmation cite une URL ; la sortie est une *proposition* revue par un humain |
| **Génération d'adaptateurs** | Écrire un client Python conforme à un contrat d'interface à partir d'une doc | Tests contractuels obligatoires avec fixtures réelles |
| **Narration de rapports** | Transformer un tableau de métriques déjà calculé en texte lisible | Interdiction de produire un chiffre absent de l'entrée |
| **Triage d'anomalies** | Proposer des hypothèses sur une anomalie *détectée par un algorithme* | Ne détecte pas, n'exclut aucune donnée |
| **Assistance au développement** | Claude Code lui-même : refactor, tests, revue | — |

## 4.2 Où le LLM est explicitement interdit

- Calculer une erreur, une moyenne, un score.
- Décider quel fournisseur est le meilleur.
- Imputer une donnée manquante.
- Déclarer une donnée « aberrante ».
- Produire un pourcentage de confiance.
- Convertir des unités.

*Raison :* toutes ces opérations ont une définition mathématique exacte. Un LLM y introduit
une erreur non bornée et non reproductible, pour un coût supérieur.

---

# 5. Rôle des statistiques et du machine learning

## 5.1 Phase 1 — statistiques descriptives uniquement (pas de ML)

Pour une variable continue (température, pression, humidité, vitesse du vent), sur un
ensemble de paires (prévision *f*, observation *o*) :

| Métrique | Formule | Ce qu'elle dit |
|---|---|---|
| **ME (biais moyen)** | `mean(f − o)` | Erreur systématique. Corrigeable ! |
| **MAE** | `mean(abs(f − o))` | Erreur typique. Robuste. **Métrique primaire recommandée.** |
| **RMSE** | `sqrt(mean((f − o)²))` | Pénalise les grosses erreurs. Sensible aux extrêmes |
| **MAE débiaisée** | `mean(abs(f − o − ME))` | Erreur *après* correction du biais → potentiel réel du modèle |
| **σ de l'erreur** | `std(f − o)` | Dispersion |
| **Skill Score** | `1 − MAE_modèle / MAE_référence` | > 0 : meilleur que la référence |

**Références (baselines) obligatoires** — sans elles, un score n'a pas de sens :
- **Persistance** : « demain = aujourd'hui à la même heure ».
- **Climatologie** : moyenne historique pour ce jour/heure.

Un fournisseur qui ne bat pas la persistance à 6 h d'échéance doit être signalé comme tel.

**Précipitations : ne jamais utiliser MAE/RMSE seuls.** La pluie est intermittente et à
distribution très asymétrique ; le MAE récompense le fournisseur qui prévoit toujours 0 mm.
Il faut des scores catégoriels sur des seuils (≥ 0,2 / 1 / 5 / 10 mm) via la table de
contingence :

- **POD** (probabilité de détection), **FAR** (taux de fausses alarmes), **CSI**,
  **ETS** (Equitable Threat Score, corrigé du hasard), **biais de fréquence**.
- Si le fournisseur donne une **probabilité** de pluie : **Brier Score**, **Brier Skill
  Score**, et un **diagramme de fiabilité** (quand il annonce 70 %, pleut-il 70 % du temps ?).

**Direction du vent : erreur circulaire.** L'écart entre 350° et 10° est de 20°, pas 340°.
Utiliser `((f − o + 180) mod 360) − 180`. Alternative supérieure : erreur vectorielle sur les
composantes (u, v).

**Stratifications systématiques** (un fournisseur n'est pas bon partout ni tout le temps) :
échéance (0–6 h, 6–24 h, 24–48 h, 48–72 h, 72 h+), heure UTC par tranches de 3 h (l’heure locale
sauterait d’une heure au changement d’heure), saison/mois, régime météo
(ciel clair / couvert / précipitant / vent fort), intensité de l'événement.

## 5.2 Significativité — le point critique

Dire « le fournisseur A a un MAE de 1,12 °C et B de 1,18 °C, donc A gagne » est **faux** si
la différence n'est pas statistiquement séparée.

Deux difficultés :

1. **Autocorrélation.** Les erreurs successives sont fortement corrélées (une journée de
   canicule mal prévue = 24 erreurs non indépendantes). Un intervalle de confiance naïf sera
   3 à 5 fois trop étroit → utiliser un **bootstrap par blocs** (blocs de 1 à 7 jours).
2. **Comparaisons multiples.** 6 fournisseurs × 8 variables × 5 échéances = 240 tests ; à
   5 %, une douzaine de « découvertes » sont du pur hasard → contrôle du FDR
   (Benjamini–Hochberg) ou intervalles simultanés.

Test recommandé pour comparer deux fournisseurs : **Diebold–Mariano** avec correction
d'autocorrélation (HAC / Newey–West) sur la série des différences de perte.

**Règle de sortie : si l'IC à 95 % de la différence contient 0, le système répond
« ex æquo » et ne désigne pas de gagnant.**

## 5.3 Où le ML devient légitime (phase 4, pas avant)

Le ML demande beaucoup de données. Avec 1 station et 6 mois d'historique, il sur-apprendra.
Une fois 1–2 ans accumulés :

1. **Correction de biais / MOS** — régression (linéaire, puis gradient boosting) qui apprend
   `erreur ≈ f(heure, saison, nébulosité, vent, échéance)`. Souvent le plus gros gain du
   projet, avant même le choix du fournisseur.
2. **Sélection conditionnelle au régime** — un classifieur qui prédit *quel fournisseur sera
   le meilleur demain* selon les conditions.
3. **Blending / ensemble** — l'enseignement constant de la littérature :
   **une moyenne pondérée de plusieurs fournisseurs bat presque toujours le meilleur
   fournisseur seul.** Prévoyez l'architecture pour produire aussi un « fournisseur virtuel
   ensemble », pas seulement pour élire un gagnant.
4. **Détection d'anomalies capteur** — mais commencez par des règles déterministes, elles
   couvrent 90 % des cas.

---

# 6. Rôle des agents — évaluation critique

Vous avez demandé une évaluation honnête plutôt qu'une création automatique. Verdict agent
par agent.

## 6.1 Orchestrateur / agent principal — **NON au runtime**

Un orchestrateur doit : déclencher à heure fixe, réessayer avec backoff, garantir
l'idempotence, alerter en cas d'échec, être observable. Ce sont exactement les propriétés
d'un ordonnanceur classique (cron, systemd timers, Prefect, Airflow), qui les offre avec des
garanties fortes, un coût nul et une testabilité totale. Un LLM ferait la même chose plus
lentement, plus cher, et pourrait « décider » de sauter une collecte — perte de données
irrécupérable (§1.2-A).

**Ce qui joue le rôle d'orchestrateur :** (a) le DAG de l'ordonnanceur au runtime, (b) *vous
+ la session principale Claude Code* au développement.

## 6.2 Data Agent — **NON au runtime, OUI au développement**

Normaliser des unités, aligner des timestamps, détecter des trous, appliquer des contrôles de
plausibilité : chacune de ces opérations a une définition exacte, doit être identique à chaque
exécution et doit être couverte par des tests unitaires. Un agent y ajouterait de la
variabilité là où on exige de l'invariance.

**En revanche**, un *subagent de développement* qui écrit un nouvel adaptateur fournisseur à
partir d'une doc d'API est utile et sûr (le résultat est du code, revu et testé).

## 6.3 Research Agent — **OUI, l'agent le plus justifié du projet**

La tâche est réellement ouverte : parcourir le web, lire des documentations hétérogènes,
comparer des offres, repérer des changements de tarification ou de politique d'usage. Aucun
algorithme ne fait cela.

**Contrat de sortie strict :**
- format structuré (fiche fournisseur : modèles servis, variables, résolution, échéances,
  latence de mise à jour, quotas, prix, droits de stockage/redistribution, couverture) ;
- **une URL source par affirmation factuelle** ;
- statut `proposé` — l'intégration exige une validation humaine et un adaptateur testé.

## 6.4 Analysis Agent — **à couper en deux**

- **Calcul des métriques → NON (bibliothèque déterministe).** C'est le cœur scientifique ; il
  doit être reproductible et testé contre des cas de référence connus.
- **Interprétation / narration → OUI, optionnel.** Une fois le rapport chiffré produit, un LLM
  peut écrire « le fournisseur B présente un biais chaud de +0,7 °C la nuit en été, ce qui
  suggère un traitement insuffisant du refroidissement radiatif ». Valeur réelle, sans risque,
  à condition qu'il n'invente aucun chiffre.

## 6.5 QA / Review Agent — **OUI pour le code, NON pour les données**

- **Revue de code → OUI**, mais c'est déjà intégré à Claude Code (`/code-review`,
  `/security-review`). Inutile de construire un agent maison.
- **Qualité des données → NON, c'est un *service* de QC déterministe** avec des seuils
  documentés (§9). Un LLM qui déciderait qu'une valeur est aberrante introduirait un biais
  invisible et non auditable dans le jeu de données de référence. Inacceptable.

## 6.6 Récapitulatif

| Agent proposé | Verdict | Remplacé par |
|---|---|---|
| Orchestrateur | ✗ runtime | Ordonnanceur (cron/Prefect) + vous dans Claude Code |
| Data Agent | ✗ runtime / ✓ dev | Services ETL testés ; subagent d'écriture d'adaptateurs |
| Research Agent | ✓ | — (le vrai cas d'usage agentique) |
| Analysis Agent | ✗ calcul / ✓ narration | Bibliothèque stats ; narrateur optionnel |
| QA Agent | ✓ code / ✗ données | `/code-review` intégré ; moteur QC déterministe |

**Total : 1 agent runtime (offline, mensuel) + 2 usages agentiques au développement.**
C'est peu, et c'est le bon dimensionnement.

---

# 7. Rôle des skills

## 7.1 Critère de décision : skill ou CLAUDE.md ?

- **CLAUDE.md** est chargé **à chaque conversation** → il consomme du contexte en permanence.
  Il doit contenir uniquement ce qui est **court et toujours vrai** (conventions, commandes,
  interdits).
- **Une skill** est chargée **à la demande**, peut être longue, et peut embarquer des fichiers
  (templates, checklists, scripts, données de référence).

Règle : *règle courte et permanente → CLAUDE.md ; procédure longue et occasionnelle → skill.*

## 7.2 Skills recommandées (3, pas 7)

### `weather-verification` — priorité haute
- **Objectif** : encapsuler la méthodologie scientifique de vérification.
- **Quand** : dès qu'on écrit ou modifie du code de métrique, d'appariement ou de scoring.
- **Contenu** : définitions exactes des métriques ; pourquoi MAE plutôt que RMSE ici ; pièges
  (précipitations, direction circulaire, fenêtres d'accumulation) ; baselines obligatoires ;
  bootstrap par blocs ; correction des comparaisons multiples ; conventions OMM ; **liste des
  erreurs interdites**.
- **Fichiers** : `SKILL.md`, `references/metriques.md`, `references/pieges.md`,
  `assets/cas_de_test.json` (valeurs de référence pour tester le moteur).
- **Pourquoi pas dans CLAUDE.md** : plusieurs milliers de mots de contenu scientifique dense,
  inutile 80 % du temps, et elle embarque des fichiers de test.

### `provider-adapter` — priorité haute
- **Objectif** : rendre l'ajout d'un fournisseur mécanique et sûr.
- **Quand** : à chaque intégration d'une nouvelle source.
- **Contenu** : le contrat d'interface ; la checklist (unités, fuseau, sémantique
  d'accumulation, quotas, retries, mapping vers les variables canoniques, identification du
  modèle sous-jacent, vérification des conditions d'utilisation) ; le gabarit de tests
  contractuels ; la procédure d'enregistrement au registre.
- **Fichiers** : `SKILL.md`, `templates/adapter.py.tmpl`, `templates/test_adapter.py.tmpl`,
  `references/checklist.md`.
- **Pourquoi pas dans CLAUDE.md** : c'est une procédure avec des gabarits de fichiers,
  utilisée peut-être une fois par mois.

### `weather-research` — priorité moyenne
- **Objectif** : cadrer le Research Agent.
- **Quand** : veille fournisseurs, évaluation d'une nouvelle source.
- **Contenu** : où chercher, quoi extraire, format de la fiche fournisseur, **exigence de
  citation systématique**, questions juridiques à vérifier (droit de stocker et de
  redistribuer), comment identifier le modèle sous-jacent réel.
- **Fichiers** : `SKILL.md`, `templates/fiche-fournisseur.md`.

## 7.3 Skills à **ne pas** créer

| Proposée | Verdict | Raison |
|---|---|---|
| `data-engineering` | ✗ | Trop générique. Les 5 règles utiles (tout en UTC, brut immuable, idempotence, pas de suppression) tiennent dans CLAUDE.md |
| `backend-development` | ✗ | Connaissance générale du modèle ; les conventions du projet vont dans CLAUDE.md |
| `frontend-development` | ✗ | Idem, et le dashboard n'existe qu'en phase 2+ |
| `testing` | ✗ | Les conventions pytest tiennent en 4 lignes de CLAUDE.md |
| `code-review` | ✗ | Déjà fourni nativement par Claude Code |
| `statistical-analysis` | ✗ | Redondant avec `weather-verification`, qui est plus précis donc plus utile |

Une skill générique dilue plus qu'elle n'aide : elle occupe du contexte pour redire ce que le
modèle sait déjà.

---

# 8. Données nécessaires

## 8.1 Depuis la station

Température (°C), humidité relative (%), pression (station **et** ramenée au niveau de la mer
— deux variables distinctes !), vent moyen + rafale (m/s), direction (°), précipitations (mm
cumulés sur un intervalle), éventuellement rayonnement solaire (W/m²), UV, point de rosée.

**Et surtout les métadonnées, aussi importantes que les mesures :** marque/modèle de station,
précision constructeur par capteur, hauteur de chaque capteur, type d'abri anti-radiation
(ventilé ou non), coordonnées GPS précises + altitude, photos des 4 orientations,
classification de site OMM (classe 1 à 5), date de mise en service, historique des
calibrations et interventions, fuseau du datalogger, synchronisation NTP.

Sans ces métadonnées, vos résultats ne seront pas interprétables dans 2 ans.

## 8.2 Depuis les fournisseurs

Prévisions horaires par variable, avec **l'heure d'émission** et **l'heure de validité**,
l'échéance maximale, le modèle sous-jacent si disponible, la résolution de grille, et le
payload brut complet.

## 8.3 Données externes utiles

- **Stations officielles voisines** (METAR aéroports, réseau SYNOP, Meteostat/NOAA ISD) :
  indispensables pour détecter la dérive de *votre* capteur (§9). Mis en œuvre (#169) :
  3 stations ECCC (climat horaire OGC, pas METAR), `config/voisines.yaml`, table
  `observations_external`, job `voisines` ; fiche `docs/providers/eccc-climat-horaire.md`.
- **Climatologie** (normales 1991–2020) : pour la baseline climatologique.
- Réanalyse **ERA5** (accessible gratuitement via Open-Meteo Historical) : référence
  indépendante de contrôle.

---

# 9. La « vérité terrain » n'en est pas une — traitement architectural

C'est le point de rigueur qui distinguera ce projet d'un projet amateur.

## 9.1 Décomposition de l'incertitude de référence

```
erreur_observée = erreur_du_modèle
                + erreur_de_capteur          (précision, dérive, résolution)
                + erreur_d'exposition        (soleil, bâtiments, sol, hauteur)
                + erreur_de_représentativité (point vs maille de 1–25 km)
```

Seul le premier terme vous intéresse. Les trois autres forment un **plancher d'incertitude**.
Ordre de grandeur réaliste pour une station amateur bien installée : 0,5–1,0 °C en
température, davantage en vent (facilement 1–2 m/s d'écart de représentativité), et énormément
en précipitations convectives (un orage peut donner 20 mm chez vous et 0 mm à 800 m).

**Règle architecturale n°1 : le système stocke un `uncertainty_floor` par station et par
variable, et refuse de déclarer un gagnant lorsque l'écart entre deux fournisseurs est
inférieur à ce plancher.** Il affiche « indiscernable ».

## 9.2 Mesures concrètes intégrées à l'architecture

| Risque | Réponse architecturale |
|---|---|
| Précision du capteur | Table `sensors` avec précision constructeur ; propagée dans les IC |
| Calibration / dérive | Comparaison glissante (30 j) avec 2–3 stations officielles voisines → détection de rupture (CUSUM/changepoint) → alerte `SENSOR_DRIFT` (#170 : `qc.py`, CUSUM bilatéral, k = plancher / 2, h = max(5σ, plancher), flag excluant, seuils dans `docs/qc.md`) |
| Emplacement / exposition | Classification OMM stockée ; biais diurne mesuré et documenté ; ne jamais « corriger » silencieusement |
| Surchauffe par ensoleillement | Détection : biais chaud corrélé au rayonnement et au vent faible → flag `RADIATION_ERROR` sur les heures concernées (#171 : `qc.py`, seuils dans `docs/qc.md`, référence = médiane des modèles en attendant les voisines de #169, donc informatif : n'exclut pas des scores) |
| Panne capteur | Détection de valeurs figées (ex. humidité constante 6 h), de trous, de valeurs hors plage |
| Données aberrantes | Contrôles déterministes en escalier (plage → variation → cohérence interne T/Td/HR → cohérence spatiale) — **flag, jamais suppression** |
| Représentativité | Reconnue explicitement ; comparaisons faites **entre fournisseurs sur la même référence** — le biais de représentativité est en grande partie commun et s'annule dans la comparaison relative |

## 9.3 L'argument qui rend le projet valide malgré tout

Vous ne mesurez pas l'erreur *absolue* d'un modèle météo (cela demanderait une station de
référence certifiée). Vous mesurez **l'erreur relative entre fournisseurs face à une même
référence, au même endroit, aux mêmes instants**. Le biais de votre station affecte tous les
fournisseurs de la même manière et se simplifie largement dans la comparaison. C'est ce qui
rend la question *« lequel est le meilleur ici ? »* légitime, alors que la question *« quelle
est l'erreur vraie du modèle ? »* ne l'est pas.

**Ce cadrage doit apparaître dans la documentation et dans l'UI.** Ne jamais publier un MAE
absolu sans avertissement.

## 9.4 Redondance recommandée

Si le budget le permet : **deux capteurs de température** (abris différents, dont un ventilé)
sur le même site. L'écart entre les deux vous donne une mesure *empirique* de votre
incertitude, au lieu d'une estimation. C'est probablement le meilleur euro dépensé du projet.

---

# 10. Séparation explicite IA / logiciel classique

| Fonction | A. Code | B. Stats | C. ML | D. LLM | E. Agents | F. Planifié |
|---|:--:|:--:|:--:|:--:|:--:|:--:|
| Lecture station | ● | | | | | ● |
| Appels API fournisseurs | ● | | | | | ● |
| Archivage brut, hachage | ● | | | | | ● |
| Conversion d'unités | ● | | | | | |
| Alignement temporel / UTC | ● | | | | | |
| Contrôles QC (plage, variation, figé) | ● | | | | | ● |
| Détection de trous | ● | | | | | ● |
| Détection de dérive capteur | ● | ● | ○ | | | ● |
| Appariement obs ↔ prévision | ● | | | | | ● |
| MAE / RMSE / biais | | ● | | | | ● |
| Scores catégoriels pluie | | ● | | | | ● |
| Intervalles de confiance (bootstrap) | | ● | | | | ● |
| Tests de significativité | | ● | | | | ● |
| Score de fiabilité | ● | ● | | | | ● |
| Sélection du fournisseur | ● | ● | | | | ● |
| Correction de biais (MOS) | | ● | ● | | | ● |
| Sélection conditionnelle au régime | | | ● | | | |
| Blending multi-sources | | ● | ● | | | |
| Veille / découverte fournisseurs | | | | ● | ● | ● |
| Écriture d'adaptateurs | ○ | | | ● | ● | |
| Narration des rapports | | | | ● | | ○ |
| Revue de code, tests | ○ | | | ● | ● | ● |
| Alertes monitoring | ● | | | | | ● |
| API / dashboard | ● | | | | | |

● principal ○ secondaire

**Constat : le LLM et les agents n'apparaissent que dans les dernières lignes — recherche,
développement, communication. Jamais dans la chaîne de mesure.** C'est la marque d'une
architecture saine.

---

# 11. Modèle de données conceptuel

## 11.1 Le concept central : deux horloges

C'est le point que vous avez identifié comme essentiel, et vous avez raison.

Toute prévision porte **deux instants** :

- **`issued_at`** — quand le fournisseur a émis la prévision (le « run »).
- **`valid_time`** — l'instant que la prévision décrit.
- **`lead_time = valid_time − issued_at`** — l'échéance, qui est *la* dimension d'analyse.

Une observation ne porte qu'un instant : `valid_time`.

**L'appariement est donc :**

```sql
observation.valid_time == forecast.valid_time
AND observation.station → forecast.location
AND même variable canonique
```

Le `lead_time` n'intervient pas dans la jointure — il sert à **stratifier** les résultats.

*Exemple concret :* le 1er mars à 06:00 UTC, le fournisseur A prévoit 27,3 °C pour le 3 mars
à 14:00 UTC → `lead_time` = 56 h. Le 3 mars à 14:00, la station mesure 26,1 °C. La paire est
créée : erreur = +1,2 °C, tranche d'échéance « 48–72 h ». La même observation du 3 mars 14:00
est appariée avec **toutes** les prévisions qui la visaient : celle émise 56 h avant, celle
émise 32 h avant, celle émise 8 h avant, etc. **Une observation génère typiquement 20 à 60
paires par fournisseur.** C'est voulu : c'est ainsi qu'on mesure la dégradation avec
l'échéance.

## 11.2 Le piège n°1 : la sémantique des variables

Il existe deux natures de variables, à ne jamais mélanger :

- **Instantanées** (température, pression, humidité, direction du vent) → « valeur à 14:00 ».
- **Cumulées/moyennées sur un intervalle** (précipitations, rayonnement, rafale max) →
  « cumul entre 13:00 et 14:00 » **ou** « entre 14:00 et 15:00 » selon le fournisseur.

Un fournisseur qui étiquette « 14:00 » un cumul *rétrospectif* (13→14) et un autre un cumul
*prospectif* (14→15) créeront un décalage d'une heure qui invalidera silencieusement toute
l'analyse des précipitations. **Le modèle de données doit donc porter, pour chaque variable et
chaque fournisseur, `aggregation_type` (instant/somme/moyenne/max) et `window_start` /
`window_end` explicites**, et la normalisation doit tout ramener à une convention unique
(recommandation : **fenêtre étiquetée par son heure de fin, en UTC**).

C'est, d'expérience, la première cause de résultats faux dans ce type de projet.

## 11.3 Schéma conceptuel

**Référentiel (données lentes)**
- `zones` — id, nom, périmètre, type (ville, bassin, région)
- `locations` — id, nom, lat, lon, altitude, zone_id
- `stations` — id, location_id, marque, modèle, classe OMM, date de service, notes de siting
- `sensors` — id, station_id, variable, précision, hauteur, type d'abri, calibrations
- `providers` — id, nom, url, licence, quotas, coût, conditions de stockage
- `models` — id, nom (IFS, GFS, ICON, AROME…), producteur, résolution, cadence de run
- `provider_models` — quel fournisseur sert quel modèle sur quelle zone *(essentiel, §1.2-B)*
- `variables` — code canonique, unité SI, `aggregation_type`, plage physique valide

**Données brutes (immuables, append-only)**
- `raw_payloads` — id, source, fetched_at, url, http_status, sha256, chemin du blob gzip

**Données normalisées**
- `observations` — station_id, variable_id, valid_time (UTC), value, window_start/end,
  qc_flags initiaux, payload_id
- `forecast_runs` — id, provider_model_id (source du registre, jointure vers fournisseur et
  modèle), location_id, issued_at nullable, fetched_at, payload_id initial
- `forecasts` — run_id, variable_id, valid_time, lead_time_hours, value, window_start,
  window_end, payload_id, [probabilité si applicable]
  *(clé unique : provider, model, location, issued_at, valid_time, variable)*
- `observations_external` — mêmes champs, pour les stations officielles voisines
- `payload_normalisations` (#137, ajout seul) — payload_id, version_normaliseur, traite_le,
  resultat (succes/echec), nb_runs, nb_previsions, motif : un payload journalisé pour la
  version courante n'est plus re-parsé (sauf `--retraiter`) ; `raw_payloads` reste intact

**Données dérivées (recalculables)**
- `pairs` — forecast_id, observation_id, variable, lead_time_hours, error, abs_error,
  squared_error, valid_time, regime_tag, qc_ok
- `metric_aggregates` — (zone, variable, provider, model, lead_bin, période, strate) → n, MAE,
  RMSE, ME, MAE_débiaisée, skill_score, IC_bas, IC_haut
- `categorical_metrics` — idem pour la pluie : seuil, POD, FAR, CSI, ETS, Brier
- `reliability_scores` (#198, `0019`) — par (variable, lead_bin, fenêtre `90j`/`cumul`, fin de
  période, source) : P(meilleur) bootstrap sur l'intersection des `valid_time`, MAE, N, bloc,
  B, graine, statut (`ok`, `insufficient_data`, `source_unique`). **Aucun score composite ni
  normalisé** (§12.2) ; pluie exclue (MAE inadapté)
- `selections` (journal des décisions) — zone, variable, lead_bin, provider retenu, confiance,
  méthode, `algorithm_version`, décidé_le, valide_jusqu'au, motif, alternatives, `status`
- `provider_incidents` — pannes, changements d'API, dépassements de quota
- `qc_events` — flags, alertes de dérive, périodes exclues

**Principes transverses :**
1. Tout en **UTC**, sans exception.
2. `raw_payloads`, `observations`, `forecasts` sont **append-only**. Jamais d'UPDATE.
   Mécanisme (#39) : trigger `ajout_seul()` sur UPDATE/DELETE/TRUNCATE, et rôle `wsb_app`
   limité à SELECT + INSERT ; les tables normalisées (#40) réutilisent les deux.
   Implémentation #40 : `forecast_runs`, `qc_events` et `provider_incidents` sont aussi en
   ajout seul. Le QC ultérieur ajoute des événements sans réécrire les flags initiaux.
   Sans heure d'émission publiée, on garde un snapshot (`fetched_at`) et une échéance NULL.
   Détails et contraintes : `docs/donnees.md`. Le rejeu #59 devra respecter ces protections.
3. Les tables dérivées sont **entièrement recalculables** et versionnées par
   `algorithm_version` — indispensable pour comparer d'anciennes décisions.
4. Les données QC-rejetées ne sont **pas supprimées** : elles sont exclues par filtre.
5. **Aucun secret dans l'archive** (#82) — seule exception au brut intégral, la même pour la
   station (`PASSWORD`, §13.3) et pour tous les fournisseurs :
   - le paramètre d'authentification est déclaré par fournisseur (`providers.yaml`,
     `cle.parametre`) et remplacé par `***`, **par nom exact**, avant hash, archivage et logs
     (`ProviderAdapter._get`) ; le `sha256` porte sur l'URL masquée, donc reste stable ;
   - appels portant une clé : HTTPS obligatoire, redirections jamais suivies ; les logs
     `httpx`/`httpcore` sous WARNING sont coupés (ils contiennent l'URL réelle) ;
   - garde à l'écriture : l'archive (#39, `wsb.archive.archiver_payload`) appelle
     `check_archivable` avant tout INSERT et toute écriture de blob ; elle
     refuse un paramètre d'auth non masqué (nom comparé sans casse, séparateurs `&` et `;`,
     y compris dans le chemin), une URL HTTP, avec identifiants (même vides) ou fragment,
     et toute clé de l'environnement retrouvée dans l'URL ou le corps ;
   - limites : la recherche de la clé ne marche que si l'archiveur a les variables de clé
     dans son environnement ; elle couvre, sans casse, la clé brute, encodée URL (`%xx`
     de toute casse) et échappée JSON, pas une clé transformée autrement (base64…) ; une
     réponse qui contient la clé n'est pas archivée (perte assumée plutôt que fuite) ; une
     clé bordée d'espaces dans `env` est refusée à l'appel.

## 11.4 Ordre de grandeur du volume

1 station, 5 fournisseurs, 8 variables, prévisions horaires à 72 h, 4 snapshots/jour :
`72 × 8 × 4 × 5 ≈ 11 500 lignes/jour` → **~4 M lignes/an**. PostgreSQL traite cela sans
effort. À 100 stations → ~400 M lignes/an → passage au partitionnement / TimescaleDB.
**Conclusion : ne sur-dimensionnez pas le stockage au départ.**

---

# 12. Méthodologie de comparaison et scoring de fiabilité

## 12.1 Construction du score, étape par étape

1. **Filtrer** : ne garder que les paires dont l'observation est QC-valide et dont la période
   n'est pas marquée `SENSOR_DRIFT`.
2. **Exiger un N minimum** : pas de score publié sous `bootstrap.N_MIN` paires par cellule
   (zone × variable × lead_bin), et pas de conclusion saisonnière sous 1 an de données.
   `N_MIN` est passé de 200 à 50 le 2026-12-17 (décision de l'utilisateur, ~3 semaines de
   données) : décisions plus tôt, IC plus larges ; IC 95 % et P(meilleur) toujours exigés.
3. **Calculer** les métriques primaires par cellule.
4. **Comparer aux baselines** (persistance, climatologie) → skill score.
5. **Bootstrap par blocs** (1000 rééchantillonnages, blocs de 3–7 jours) → IC à 95 %.
6. **Tester** les paires de fournisseurs (Diebold–Mariano HAC) avec correction FDR.
7. **Classer** : le gagnant n'est déclaré que si son IC est séparé de celui du second **et**
   que l'écart dépasse le `uncertainty_floor` de la station.
8. **Journaliser** la décision avec toutes ses conditions.

## 12.2 Construire une « confiance » honnête

Votre exemple cible (« Température : Provider A — confiance 91 % ») est atteignable, **à
condition de définir ce que 91 % signifie**. Trois définitions possibles :

| Définition | Calcul | Avis |
|---|---|---|
| **P(A est réellement le meilleur)** | Fraction des rééchantillonnages bootstrap où A obtient le plus petit MAE | ✅ **Recommandée** : directement calculable, interprétable, honnête |
| Précision de l'estimation | 1 − (largeur d'IC / MAE) | ✗ Mesure la taille d'échantillon, pas la supériorité |
| Score normalisé | MAE transformé en 0–100 | ✗ **À proscrire** : arbitraire, non probabiliste — exactement la « fausse confiance » à éviter |

**Recommandation : définition 1.** Sortie type :

```
Zone A — Température, échéance 24–48 h
  Fournisseur retenu : Provider A
  P(meilleur) = 91 %       [bootstrap par blocs, 1000 tirages]
  MAE = 1,12 °C            IC95 % [1,04 – 1,21]
  Second : Provider C, MAE = 1,19 °C   IC95 % [1,11 – 1,28]
  Skill vs persistance : +38 %
  Basé sur 1 847 paires · 2026-03-01 → 2026-09-01 · station STA-01 (classe OMM 3)
  ⚠ Plancher d'incertitude station ≈ 0,6 °C : les écarts < 0,6 °C ne sont pas concluants.
```

Chaque affirmation est traçable. Aucun chiffre n'est inventé.

## 12.3 Stabilité des décisions

Un classement recalculé chaque semaine oscillera si deux fournisseurs sont proches. Ajouter :
- **une hystérésis** : ne changer le fournisseur retenu que si le challenger est
  significativement meilleur pendant 2 périodes consécutives ;
- **une fenêtre glissante** (ex. 90 jours) **et** un cumul depuis l'origine, affichés
  séparément ;
- **une pondération saisonnière** : ne pas comparer un score d'hiver à un score d'été.

## 12.4 Statut « ex æquo »

Un système honnête doit pouvoir répondre : *« pour le vent en zone A, aucun fournisseur ne se
distingue statistiquement ; 3 candidats sont indiscernables. »* Prévoir ce statut dès le
départ : `selections.status ∈ {selected, tied, insufficient_data}`.

Sources jumelles (#210, §15.1, `selection-2`) : deux sources du même modèle sous-jacent
(`provider_models.model_id`, connu) font des erreurs quasi identiques et restent
indiscernables entre elles. Si toutes les sources indiscernables du premier sont ses jumelles
et qu'au moins une source d'un autre modèle est départagée, la cellule est `selected` (meilleure
jumelle retenue, motif explicite). Les jumelles ne sont ni un consensus ni une égalité entre
modèles. Limites connues : la P(meilleur) se répartit entre jumelles ; la famille BH compte les
paires jumelles (plus prudent). Scores : regroupés par modèle à la lecture (API `modeles`,
rapport), sans fusion des erreurs de deux sources.

---

# 13. Stack technique recommandée

## 13.1 Options

| | Option A — Python + PostgreSQL | Option B — Python + DuckDB/Parquet | Option C — TypeScript full-stack |
|---|---|---|---|
| Stockage | Postgres (+ TimescaleDB si besoin) | Fichiers Parquet + DuckDB | Postgres |
| Forces | Intégrité relationnelle, transactions, écosystème scientifique | Excellent en analytique, zéro serveur, très rapide | Un seul langage front/back |
| Faiblesses | Un serveur à opérer | Pas de contraintes d'intégrité, écritures concurrentes délicates | Écosystème stats/ML pauvre |
| Adapté à | Ce projet | Une phase analytique ultérieure | Non |

**Recommandation : option A**, avec DuckDB en complément pour l'exploration analytique.
*Pourquoi :* à ce volume (§11.4), la scalabilité n'est pas le problème — **l'intégrité des
relations l'est** (un `forecast` orphelin ou une clé unique manquante crée des doublons qui
faussent les moyennes). Et tout l'outillage statistique/ML est en Python.

## 13.2 Stack détaillée

- **Langage** : Python 3.12+ (typage strict, `mypy`)
- **Base** : PostgreSQL 16 ; TimescaleDB **seulement** au-delà de ~50 M de lignes
- **ORM / migrations** : SQLAlchemy 2.0 + Alembic
- **Contrats de données** : Pydantic v2 (validation des payloads fournisseurs à l'entrée)
- **HTTP** : `httpx` + `tenacity` (retry, backoff, respect des quotas)
- **Traitement** : Polars (ou pandas) ; NumPy
- **Statistiques** : SciPy, statsmodels (HAC / Newey–West), `arch` (bootstrap par blocs)
- **ML (phase 4)** : scikit-learn, LightGBM
- **Ordonnancement** : phase 1 → cron / Docker + supervision ; phase 3 → **Prefect**
  (observabilité, reprises, UI). *Airflow est surdimensionné ici.*
- **API** : FastAPI
- **Dashboard** : phase 2 → **Grafana** branché sur Postgres (zéro code) ; phase 4 → Next.js
  seulement si un besoin public apparaît
- **Tests** : pytest, base de test jetable, fixtures de payloads réels enregistrés,
  `hypothesis` pour les conversions d'unités
- **Qualité** : ruff (lint + format), mypy, pre-commit
- **Déploiement** : Docker Compose. **Point d'attention Windows** : la fiabilité 24/7 de
  l'ingestion est critique ; une VM Linux, un Raspberry Pi 5 ou un petit VPS est nettement
  préférable à un PC Windows de bureau (mise en veille, redémarrages Windows Update). C'est
  une vraie décision à prendre tôt.
- **Sauvegardes** : `pg_dump` quotidien + archive brute répliquée hors site. **Vos données
  sont irremplaçables** (§1.2-A) — la sauvegarde n'est pas optionnelle.

## 13.3 Matériel — station retenue : VEVOR YT60234

Station installée : **VEVOR YT60234** — console Wi-Fi 2,4 GHz + capteur extérieur 7-en-1
(température, humidité, vent moyen/rafale, direction sur 16 secteurs, pluie, UV, luminosité),
liaison radio 915 MHz, une émission toutes les 20 s, alimentation solaire + NiMH.

Elle **ne respecte pas** le critère initial « API locale » : la console n'exporte que vers
Weather Underground et/ou Weathercloud. D'où le mode de collecte ci-dessous.

Précision constructeur (à reporter dans `sensors` ; base du `uncertainty_floor`, §9.1) :

| Variable | Précision |
|---|---|
| Température | ±1 °C (10–50 °C) · ±1,5 °C (−20–10 °C) · ±2 °C ailleurs |
| Humidité | ±5 % (40–80 %) · ±8 % ailleurs |
| Pression | ±5 hPa (700–1100 hPa) |
| Vent | ±0,5 m/s sous 5 m/s · ±10 % au-delà |
| Pluie | ±7 % |

Conséquence : le plancher d'incertitude en température est d'**au moins ~1 °C** ; beaucoup
d'écarts entre fournisseurs seront « ex æquo » (§12.4). Un second capteur de température
dans un abri ventilé (§9.4) reste fortement recommandé.

**Topologie cible :** le Raspberry Pi assure uniquement la collecte station, son tampon
et sa transmission au VPS. Le VPS héberge PostgreSQL, l’archive brute, la collecte
des prévisions, le pipeline et l’API prévue ; aucun pipeline analytique sur le Pi.

### Collecte : interception de l'envoi Weather Underground (décision)

La console envoie ses mesures en HTTP GET selon le protocole PWS de Weather Underground
(généralement `/weatherstation/updateweatherstation.php?ID=…&PASSWORD=…&tempf=…`).
Une entrée DNS locale (routeur ou Pi-hole) fait pointer le nom d'hôte WU vers la machine du
`station-collector`, qui :

1. reçoit la requête (port 80) ;
2. **archive la requête brute** en L0 avec l'heure de réception UTC (serveur synchronisé NTP) ;
3. répond `success` à la console ;
4. relaie éventuellement la requête vers le vrai WU (optionnel, désactivable).

Le champ `PASSWORD` (clé de station WU) est **masqué avant archivage** — seule exception au
brut intégral, pour qu'aucun secret ne se retrouve dans l'archive.

À vérifier sur place avant d'écrire le collecteur (capture `tcpdump` ou journal DNS) :
- nom d'hôte exact contacté et **HTTP en clair** (si HTTPS, l'interception ne marche pas) ;
- intervalle réel d'envoi ;
- liste des paramètres et unités (impériales dans le protocole WU → conversion SI dans le
  `normalizer`) ;
- présence et fiabilité de `dateutc` (contrôle de l'horloge console ; la référence reste
  l'heure de réception).

**Vérifié le 2026-10-21** (console sur un point d'accès local, `tools/capture_wu.py`) :
- hôte `rtupdate.wunderground.com`, **HTTP en clair**, GET
  `/weatherstation/updateweatherstation.php` → l'interception fonctionne ;
- une nouvelle mesure toutes les **~78 s**, chacune envoyée **3 fois à 6 s d'intervalle**
  (même `dateutc`) → dédoublonner sur (`ID`, `dateutc`, contenu) ;
- paramètres : `ID`, `PASSWORD`, `dateutc`, `baromin`, `tempf`, `humidity`, `dewptf`, `rainin`,
  `dailyrainin`, `winddir`, `windspeedmph`, `windgustmph`, `UV`, `solarRadiation` (unités
  impériales) ;
- `dateutc` sans zéro de remplissage (`17:0:36`) et **en avance d'1 h** sur l'UTC réel lors
  du test (heure d'été activée sur la console ?) → l'heure de réception reste la référence ;
- la console se resynchronise via NTP sur `time.windows.com` (réglable).

**Plan B** : récepteur SDR 915 MHz + `rtl_433` pour lire directement le capteur, si la console
passe en HTTPS ou si l'interception échoue (décodage de ce capteur à confirmer).

---

# 14. Organisation Claude Code

| Élément | Rôle | Usage recommandé ici |
|---|---|---|
| **CLAUDE.md** | Contexte chargé à chaque session | **Court** (< 100 lignes) : structure du repo, commandes (test/lint/migration), règles absolues : *tout en UTC · brut immuable · aucun LLM dans le calcul · pas de suppression de données · toute métrique testée contre une valeur de référence* |
| **Skills** | Procédures profondes chargées à la demande | Les 3 de §7.2 |
| **Subagents** | Contexte isolé pour une tâche longue | `research-agent` (veille fournisseurs) ; `Explore` pour naviguer dans le code ; `/code-review` natif pour la revue |
| **Hooks** | Automatismes déclenchés par le harnais, pas par le modèle | `PostToolUse` sur Edit/Write de `*.py` → ruff + mypy ; `PreToolUse` → **bloquer toute écriture/suppression dans `data/raw/`** (protection de l'archive) ; `Stop` → lancer pytest |
| **MCP** | Connecteurs vers systèmes externes | Un serveur **Postgres en lecture seule** pour interroger les données depuis la conversation (très utile) ; éventuellement un MCP de documentation. Rester sobre : chaque MCP consomme du contexte |
| **Tests** | Filet de sécurité | Trois niveaux : (1) unitaires purs sur métriques/conversions avec valeurs de référence ; (2) contractuels par adaptateur sur payloads enregistrés ; (3) intégration bout-en-bout sur un jeu synthétique dont la bonne réponse est connue |

**Combinaison type :** CLAUDE.md donne les règles permanentes → une skill se déclenche quand
vous touchez au moteur de métriques → un hook lance les tests à l'enregistrement → un subagent
part en veille fournisseurs → le MCP Postgres vous laisse vérifier les données réelles sans
quitter la conversation.

---

# 15. Risques

## 15.1 Risques scientifiques

| Risque | Gravité | Mitigation |
|---|---|---|
| **Fournisseurs non indépendants (même modèle)** | Élevée | Table `provider_models` ; regrouper les résultats par modèle sous-jacent autant que par fournisseur |
| **Décalage de fenêtre d'accumulation (pluie)** | Élevée | Sémantique explicite par variable/fournisseur ; test d'intégration dédié ; validation par corrélation croisée décalée lors de l'intégration |
| **Erreur de représentativité > écart entre fournisseurs** | Élevée | `uncertainty_floor`, statut « indiscernable » |
| **Conclusions sur un échantillon trop court** | Moyenne | N minimum, IC obligatoires, pas de conclusion annuelle avant 12 mois |
| **Comparaisons multiples → faux gagnants** | Moyenne | Correction FDR |
| **Données manquantes non aléatoires** (un fournisseur tombe pendant les tempêtes → paraît meilleur) | Moyenne | Comparer uniquement sur l'**intersection** des valid_times disponibles pour tous ; suivre le taux de complétude comme une métrique à part entière |
| **Dérive du capteur non détectée** | Moyenne | Comparaison continue aux stations voisines |
| **Sur-apprentissage du ML** | Moyenne (ph. 4) | Validation temporelle glissante, jamais de split aléatoire sur des séries temporelles |
| **Instabilité du classement** | Faible | Hystérésis |

## 15.2 Risques techniques et juridiques

| Risque | Mitigation |
|---|---|
| **Perte d'ingestion silencieuse** | Monitoring de complétude + alerte si < 95 % de l'attendu sur 24 h. **Le risque n°1 du projet.** |
| Quotas / coûts d'API | Registre des quotas, compteur d'appels, backoff, budget par fournisseur |
| Changement d'API silencieux | Validation Pydantic stricte → échec bruyant plutôt que valeur nulle silencieuse |
| **Conditions d'utilisation** : droit de stocker ? de redistribuer ? usage commercial ? | À vérifier **avant** intégration (skill `weather-research`) — bloquant pour une API publique en phase 4 |
| Fuseaux / heure d'été | UTC partout, tests dédiés sur les dates de changement d'heure |
| Horloge de la station | NTP obligatoire ; contrôle de dérive |
| **Interception station cassée** (firmware passé en HTTPS, changement d'hôte, DNS local perdu) | Monitoring de complétude ; plan B SDR + `rtl_433` (§13.3) |
| Collecteur station en panne | La console ne réémet pas les envois manqués → perte définitive ; le collecteur doit être le service le plus disponible |
| Perte de données | Sauvegardes + réplication hors site |
| Complexité croissante | Adaptateurs derrière une interface unique ; toute logique spécifique confinée à l'adaptateur ; le cœur ne connaît que des variables canoniques |

---

# 16. Roadmap

## Phase 0 — Cadrage (1–2 semaines, jalon historique)
- ~~Choix et commande de la station~~ — fait : VEVOR YT60234 installée (§13.3).
- ~~Vérifier l'interception de l'envoi WU~~ — fait le 2026-10-21 (§13.3).
- Saisir les métadonnées de la station (§8.1).
- Quatre fournisseurs retenus : **Open-Meteo (multi-modèles), OpenWeatherMap,
  WeatherAPI et Environnement Canada (GeoMet)** ; registre dans `config/providers.yaml`.
- Validation de ce document.
- **Livrable** : registre des fournisseurs + schéma de données figé.

## Phase 1 — MVP : *acquérir avant tout* (semaines 2–6) — la phase la plus importante
- Schéma Postgres + migrations.
- Collecteur station sur Pi + adaptateurs des quatre fournisseurs sur VPS.
- PostgreSQL, archive et pipeline sur VPS ; API prévue sur VPS.
- Archive brute + normalisation + QC de base.
- Ordonnancement + monitoring de complétude + **sauvegardes**.
- Moteur d'appariement.
- MAE / RMSE / biais par variable et par tranche d'échéance, en sortie CLI.
- Tests unitaires sur métriques et conversions.
- **Pas de** dashboard, pas d'agent, pas de ML, pas de score de confiance.
- **Critère de sortie : 30 jours consécutifs à > 98 % de complétude d'ingestion.**

## Phase 2 — Rigueur scientifique (mois 2–4)
- Baselines persistance + climatologie, skill scores.
- Scores catégoriels pluie + Brier / diagramme de fiabilité.
- Erreur circulaire pour la direction du vent.
- Bootstrap par blocs, IC, Diebold–Mariano, correction FDR.
- Stratifications (heure, saison, régime).
- `uncertainty_floor` + comparaison aux stations voisines (détection de dérive).
- Scoring de fiabilité + sélection + **journal des décisions** + statut « ex æquo ».
- Dashboard Grafana.
- **Critère de sortie : une conclusion défendable avec IC sur ≥ 3 mois.**

## Phase 3 — Passage à l'échelle (mois 4–8)
- Multi-stations, zones, notion de couverture géographique.
- Registre de fournisseurs dynamique + **Research Agent** (veille mensuelle, sortie sourcée et
  validée par vous).
- Détection d'anomalies automatisée, alerting.
- API FastAPI en lecture.
- Prefect à la place de cron.
- **Critère de sortie : ajouter un fournisseur = écrire un adaptateur + une ligne de registre.**

## Phase 4 — Avancé (mois 8+, nécessite ≥ 1 an de données)
- Correction de biais / MOS.
- Sélection conditionnelle au régime météo.
- **Blending multi-sources** (probablement le meilleur résultat du projet).
- Narration LLM des rapports.
- API publique (sous réserve des conditions d'utilisation des fournisseurs).

---

# 17. Décisions à valider avant implémentation

1. **Runtime déterministe**, agents cantonnés à la recherche et au développement. (§2.1)
2. **Python + PostgreSQL**, Docker, sur une machine Linux allumée en permanence. (§13)
3. **Modélisation explicite du modèle sous-jacent**, pas seulement du fournisseur. (§1.2-B)
4. **Confiance = P(meilleur) par bootstrap**, jamais un score normalisé arbitraire. (§12.2)
5. **`uncertainty_floor` et statut « indiscernable »** comme objets de première classe. (§9.1)
6. **3 skills**, pas 7. (§7)
7. **1 agent runtime** (veille, offline, mensuel). (§6)
8. **Priorité absolue de la phase 1 : la fiabilité de l'ingestion**, pas les fonctionnalités.
9. Matériel : **VEVOR YT60234** installée, collectée par **interception locale de son envoi
   Weather Underground** ; redondance de température si le budget le permet. (§13.3)
10. Convention : **fenêtres d'accumulation étiquetées par l'heure de fin, en UTC.** (§11.2)

---

*Fin du document. En attente de validation ou d'amendements avant toute implémentation.*
