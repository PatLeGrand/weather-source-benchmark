# Backlog — correspondance avec les issues GitHub

> Créé le 2026-10-28 : 21 épics + 50 stories, 5 milestones (un par phase), labels
> `type:` / `comp:` / `size:`. **La référence vivante est GitHub** (issues, milestones,
> kanban) ; ce fichier garde le raisonnement du découpage et la table de correspondance.
> Tableau des 71 issues : https://github.com/PatLeGrand/weather-source-benchmark/issues

## Hypothèses retenues (de la discussion du 2026-10-28)
- Équipe : **devzr24** + **PatLeGrand** ; station et Raspberry Pi chez PatLeGrand.
- Architecture v0.1 **validée** ; les 10 décisions du §17 sont acquises.
- Fournisseurs MVP : **Open-Meteo** (un « fournisseur virtuel » par modèle : GFS, ICON, GEM,
  ECMWF), **OpenWeatherMap**, **WeatherAPI.com**, **Environnement Canada (MSC GeoMet)**.
- Topologie : **Pi = point d'accès + collecteur station uniquement** ; **VPS = Postgres +
  pipeline + API d'ingestion**. Conséquence : tampon local sur le Pi et rejeu vers le VPS.
- Stories assignées à PatLeGrand uniquement quand elles exigent un accès physique
  (station, Pi, réseau domestique). Tout le reste : non assigné.

## Conventions

**Tailles** : S ≤ ½ journée · M = 1–2 jours · L = 3–5 jours. Au-delà, on découpe.

**Milestones** (= phases) :
`Phase 0 — Cadrage` · `Phase 1 — MVP ingestion` · `Phase 2 — Rigueur scientifique` ·
`Phase 3 — Échelle` · `Phase 4 — Avancé`

**Labels à créer** :
| Groupe | Labels |
|---|---|
| type | `type:epic` `type:story` `type:spike` (étude ou décision, livrable = un doc court) |
| composant | `comp:station` `comp:providers` `comp:db` `comp:pipeline` `comp:metrics` `comp:infra` `comp:docs` `comp:dev-tooling` |
| taille | `size:S` `size:M` `size:L` |
| spécial | `matériel` (accès physique requis) · `chemin-critique` (bloque l'ingestion) |

**Définition de « fini »** (commune à toutes les stories de code) : PR revue par l'autre
personne · ruff + mypy + pytest verts en CI · doc touchée si le comportement change ·
aucune clé dans le dépôt.

---

# Phase 0 — Cadrage (milestone 1)

## Épic E1 (#1) — Décisions et référentiel de cadrage
*Livrable de phase : doc d'architecture v1.0, registre des fournisseurs, dictionnaire de
variables, protocole Pi→VPS décidé.*

### P0-1 (#22) · Passer le document d'architecture en v1.0
`spike` `comp:docs` `size:S`
En tant qu'équipe, je veux un document d'architecture marqué « validé » et à jour des
décisions récentes, afin que toute story puisse s'y référer sans ambiguïté.
- [ ] §13.3 et §16 amendés : 4 fournisseurs, topologie Pi (collecte) / VPS (base + pipeline)
- [ ] Statut passé de « proposition » à « v1.0 validée le … » avec les deux noms
- [ ] `docs/architecture.md` et README reflètent la topologie et les 4 fournisseurs

### P0-2 (#23) · Saisir les métadonnées de la station
`story` `comp:station` `size:M` `matériel` — **PatLeGrand**
En tant qu'analyste, je veux les métadonnées complètes de la station, afin que les résultats
restent interprétables dans deux ans (§8.1).
- [ ] `config/stations/sta-01.yaml` : lat/lon (GPS, 5 décimales), altitude, hauteur de chaque
      capteur, type d'abri, classe de site OMM estimée (1–5), date de mise en service, fuseau
      de la console, serveur NTP configuré
- [ ] Précision constructeur par capteur recopiée (base du futur `uncertainty_floor`)
- [ ] 4 photos (N/E/S/O) + 1 photo de l'abri dans `docs/station/` (taille raisonnable)
- [ ] `docs/station.md` : section « Site » de 5 lignes qui renvoie au YAML

### P0-3 (#24) · Fiche fournisseur Open-Meteo
`spike` `comp:providers` `size:S`
En tant que développeur d'adaptateur, je veux une fiche factuelle et sourcée d'Open-Meteo,
afin d'écrire l'adaptateur et le registre sans relire la doc.
- [ ] `docs/providers/open-meteo.md` (≤ 1 page) : modèles exposés séparément (GFS, ICON, GEM,
      ECMWF, …), variables disponibles, résolution, échéance max, cadence des runs, champ
      donnant l'heure d'émission, quotas, licence et **droit de stocker/redistribuer**
- [ ] Sémantique des variables cumulées (pluie : fenêtre précédente ou suivante ?) vérifiée
      et notée explicitement
- [ ] Une URL par affirmation

### P0-4 (#25) · Fiche fournisseur OpenWeatherMap
`spike` `comp:providers` `size:S` — mêmes critères que #24, plus : quel produit (One Call 3.0 ?),
quota gratuit, modèle sous-jacent déclaré ou « propriétaire/inconnu ».

### P0-5 (#26) · Fiche fournisseur WeatherAPI.com
`spike` `comp:providers` `size:S` — mêmes critères que #24, plus : horizon en plan gratuit,
modèle sous-jacent déclaré ou « propriétaire/inconnu ».

### P0-6 (#27) · Fiche fournisseur Environnement Canada (MSC GeoMet)
`spike` `comp:providers` `size:M` — mêmes critères que #24, plus : quel service (OGC API,
WMS, GRIB2 datamart ?) est le plus simple pour obtenir une série horaire en un point ;
modèles GEM/HRDPS/RDPS ; cadence des runs ; pas de clé.

### P0-7 (#28) · Registre des fournisseurs v1
`story` `comp:providers` `size:S` — *dépend de #24 à #27*
En tant que pipeline, je veux un registre déclaratif des couples (fournisseur, modèle), afin
que l'ajout d'une source soit une ligne de configuration.
- [ ] `config/providers.yaml` : id, nom, modèle sous-jacent, URL de base, clé requise (nom de
      la variable d'environnement, jamais la valeur), quota/jour, cadence de snapshot
      recommandée, variables servies → variables canoniques, licence
- [ ] Open-Meteo apparaît comme N entrées (une par modèle)
- [ ] Un test charge le fichier et valide le schéma (Pydantic)

### P0-8 (#29) · Dictionnaire des variables canoniques et sémantique des fenêtres
`spike` `comp:pipeline` `size:M` `chemin-critique`
En tant qu'équipe, je veux une liste figée des variables du MVP avec leur sémantique exacte,
afin d'éviter le piège n°1 (§11.2) avant d'écrire une ligne de normalisation.
- [ ] `config/variables.yaml` : code, unité SI, `aggregation_type`
      (instant/sum/mean/max), plage physique valide, variable station source, variables
      fournisseur sources
- [ ] Convention écrite : fenêtres étiquetées par **heure de fin, UTC**
- [ ] Décision sur l'agrégation des observations (cadence ~78 s) vers le pas horaire : instant
      le plus proche de l'heure ronde (±5 min) pour les instantanées ; somme pour la pluie ;
      max pour la rafale
- [ ] Pluie station : règle de dérivation du cumul horaire depuis `rainin` / `dailyrainin`
      (remise à zéro à minuit **local** de la console !)
- [ ] `docs/variables.md` (½ page) pour l'équipe

### P0-9 (#30) · Décision : protocole de transfert Pi → VPS
`spike` `comp:infra` `size:S` `chemin-critique`
En tant que collecteur, je veux un canal fiable vers le VPS, afin qu'aucune mesure ne soit
perdue même si Internet coupe 24 h.
- [ ] Comparatif court (½ page) : HTTPS POST vers un endpoint d'ingestion avec jeton · SSH/rsync
      de fichiers · connexion Postgres directe. Recommandation attendue : **HTTPS + jeton +
      tampon SQLite local + idempotence par hash**
- [ ] Taille du tampon dimensionnée (≥ 7 jours de mesures)
- [ ] Décision consignée dans `docs/collecte.md`

### P0-10 (#31) · Décision : choix et commande du VPS
`spike` `comp:infra` `size:S`
- [ ] Comparatif de 2–3 offres (région proche, 2 vCPU / 4 Go / 40 Go suffisent au MVP), coût
      mensuel, sauvegardes/snapshots inclus ou non
- [ ] Choix du stockage hors site pour l'archive brute (object storage, autre VPS, disque
      chez l'un de vous)
- [ ] VPS commandé, accès SSH pour les deux membres

### P0-11 (#32) · Clés d'API et gestion des secrets
`story` `comp:infra` `size:S`
- [ ] Comptes créés : OpenWeatherMap, WeatherAPI.com (Open-Meteo et GeoMet : sans clé)
- [ ] `.env.example` listant chaque variable attendue, sans valeur
- [ ] Les clés réelles partagées entre vous par un canal hors dépôt (gestionnaire de mots de
      passe) ; procédure en 3 lignes dans `CONTRIBUTING.md`

### P0-12 (#33) · Conventions de travail d'équipe
`story` `comp:docs` `size:S`
- [ ] `CONTRIBUTING.md` (½ page) : branche par issue (`<n°>-slug`), PR obligatoire, revue par
      l'autre, commits en français, Definition of Done (ci-dessus), comment lancer tests/lint
- [ ] Projet GitHub (kanban) créé par PatLeGrand et issues versées (voir procédure en bas)

---

# Phase 1 — MVP ingestion (milestone 2)
*Critère de sortie : 30 jours consécutifs à > 98 % de complétude d'ingestion (station et
fournisseurs). Pas de dashboard, pas de score de confiance, pas d'agent.*

## Épic E2 (#2) — Socle du dépôt et outillage

### P1-1 (#34) · Initialiser le projet Python
`story` `comp:dev-tooling` `size:M`
- [ ] `uv` + `pyproject.toml`, Python 3.12, paquet `src/wsb/`, dépendances de base (SQLAlchemy 2,
      Alembic, Pydantic v2, httpx, tenacity, typer pour la CLI)
- [ ] ruff (lint + format), mypy strict, pytest, pre-commit configurés
- [ ] `make`/`uv run` cibles : `test`, `lint`, `typecheck`, `migrate`
- [ ] README : 5 lignes « démarrer en local »

### P1-2 (#35) · Intégration continue
`story` `comp:dev-tooling` `size:S` — *dépend de #34*
- [ ] GitHub Actions sur PR et `main` : ruff, mypy, pytest avec un Postgres de service
- [ ] Badge dans le README ; la branche `main` exige la CI verte

### P1-3 (#36) · CLAUDE.md v1 et hooks de protection
`story` `comp:dev-tooling` `size:S` — *dépend de #34*
- [ ] CLAUDE.md < 100 lignes : structure du dépôt, commandes, règles absolues (déjà là),
      convention de tests (toute métrique testée contre une valeur de référence)
- [ ] Hook `PostToolUse` : ruff + mypy après édition d'un `.py`
- [ ] Hook `PreToolUse` : bloque toute écriture/suppression sous `data/raw/`

### P1-4 (#37) · Docker Compose de développement
`story` `comp:infra` `size:S` — *dépend de #34*
- [ ] `compose.yaml` : Postgres 16 (volume nommé) + conteneur `app` ; `.env.example` consommé
- [ ] `uv run wsb --help` fonctionne dans le conteneur ; migrations appliquées au démarrage

## Épic E4 (#3) — Schéma de données

### P1-5 (#38) · Référentiel : tables lentes + seed depuis la config
`story` `comp:db` `size:M` — *dépend de #37, #28, #29, #23*
- [ ] Migration Alembic : `zones`, `locations`, `stations`, `sensors`, `providers`, `models`,
      `provider_models`, `variables`
- [ ] Commande `wsb seed` idempotente qui charge `config/*.yaml` dans ces tables
- [ ] Test : seed deux fois = même état

### P1-6 (#39) · Archive brute immuable
`story` `comp:db` `size:M` `chemin-critique` — *dépend de #38*
- [ ] Table `raw_payloads` (source, fetched_at UTC, url, http_status, sha256, chemin blob)
- [ ] Blobs gzip sous `data/raw/<source>/<AAAA>/<MM>/<JJ>/<sha256>.json.gz`
- [ ] Contrainte : le rôle applicatif n'a ni UPDATE ni DELETE sur la table ; trigger qui
      refuse toute modification
- [ ] Idempotence : réécrire le même payload (même sha256) ne crée pas de doublon

### P1-7 (#40) · Tables normalisées : observations, forecast_runs, forecasts
`story` `comp:db` `size:M` — *dépend de #38*
- [ ] Schéma §11.3 avec `lead_time_hours`, `window_start`, `window_end`, lien vers `payload_id`
- [ ] Clé unique `(provider, model, location, issued_at, valid_time, variable)` sur `forecasts`
- [ ] Append-only (même mécanisme que #39) ; index sur `valid_time`
- [ ] Table `qc_events` et `provider_incidents`

## Épic E3 (#4) — Collecte station (Raspberry Pi) — chemin critique

### P1-8 (#41) · Préparer le Raspberry Pi
`story` `comp:station` `size:M` `matériel` — **PatLeGrand**
- [ ] Raspberry Pi OS Lite 64 bits, SSH par clé pour les deux membres, hostname `wsb-pi`
- [ ] NTP vérifié (`timedatectl`), fuseau système UTC
- [ ] Mises à jour automatiques **sans redémarrage automatique** ; watchdog matériel activé
- [ ] Python 3.12 + uv installés ; `docs/collecte.md` section « Pi » (5 lignes)

### P1-9 (#42) · Point d'accès Wi-Fi et redirection DNS persistants
`story` `comp:station` `size:M` `matériel` `chemin-critique` — **PatLeGrand** — *dépend de #41*
- [ ] Hotspot `nmcli` démarré au boot ; `address=/wunderground.com/<ip-pi>` dans dnsmasq
- [ ] Port 80 ouvert sur l'interface du hotspot uniquement
- [ ] Console reconfigurée sur ce réseau ; `tools/capture_wu.py` reçoit des mesures
- [ ] Test : reboot du Pi → la station renvoie des mesures sans intervention en < 5 min

### P1-10 (#43) · Service `station-collector`
`story` `comp:station` `size:L` `chemin-critique` — *dépend de #29, #30*
En tant que plateforme, je veux capter chaque envoi de la console sans en perdre un, afin de
constituer la référence d'observation.
- [ ] Serveur HTTP (port 80) acceptant GET/POST sur `/weatherstation/updateweatherstation.php`
- [ ] Horodatage à la **réception UTC** ; `dateutc` conservé à titre de contrôle
- [ ] `PASSWORD`/`PASSKEY`/`KEY` masqués **avant** toute écriture
- [ ] Dédoublonnage sur (`ID`, `dateutc`, contenu) — les 3 envois identiques → 1 mesure
- [ ] Écriture dans un tampon SQLite local append-only (`received_at`, requête brute masquée,
      sha256, `sent_at` nul)
- [ ] Réponse `success` en < 100 ms même si le disque est lent (écriture avant réponse, mais
      jamais d'appel réseau sortant dans le chemin de réponse)
- [ ] Tests avec des requêtes réelles enregistrées (fixtures anonymisées de `capture-wu.log`)

### P1-11 (#44) · Expéditeur Pi → VPS avec rejeu
`story` `comp:station` `size:M` `chemin-critique` — *dépend de #43, #45*
- [ ] Boucle qui envoie par lots les lignes `sent_at IS NULL` vers l'endpoint d'ingestion
      (HTTPS, jeton), marque `sent_at` seulement après accusé
- [ ] Idempotence côté serveur par sha256 : renvoyer un lot déjà reçu est sans effet
- [ ] Backoff exponentiel, reprise après coupure ; test : couper Internet 1 h → rien de perdu
- [ ] Purge du tampon uniquement pour les lignes envoyées depuis > 30 jours

### P1-12 (#45) · Endpoint d'ingestion sur le VPS
`story` `comp:infra` `size:M` `chemin-critique` — *dépend de #39, #30*
- [ ] FastAPI minimal : `POST /ingest/station` (jeton en en-tête), écrit `raw_payloads`
- [ ] Réponse liste les sha256 acceptés / déjà connus
- [ ] Derrière TLS (Caddy ou Traefik) ; aucun autre endpoint exposé en phase 1
- [ ] Test d'intégration : un lot envoyé deux fois = une seule ligne

### P1-13 (#46) · Services systemd et robustesse sur le Pi
`story` `comp:station` `size:S` `matériel` — **PatLeGrand** — *dépend de #43, #44*
- [ ] Unités systemd `wsb-collector` et `wsb-shipper`, `Restart=always`, journaux via journald
- [ ] Test : `kill -9` du collecteur → redémarré en < 10 s ; reboot → tout revient seul
- [ ] Heartbeat : le shipper envoie aussi un « je suis vivant » toutes les 5 min

### P1-14 (#47) · Relais optionnel vers le vrai Weather Underground
`story` `comp:station` `size:S` — *dépend de #43* — priorité basse
- [ ] Option de config (désactivée par défaut) qui retransmet la requête à WU **après** la
      réponse à la console, en dehors du chemin critique ; échec silencieux journalisé

## Épic E6 (#5) — Collecte fournisseurs

### P1-15 (#48) · Skill `provider-adapter`
`story` `comp:dev-tooling` `size:M` — *dépend de #29*
- [ ] `.claude/skills/provider-adapter/` : SKILL.md, checklist (unités, fuseau, sémantique
      d'accumulation, quotas, retries, modèle sous-jacent, licence), gabarits `adapter.py` et
      `test_adapter.py`
- [ ] Testée en écrivant le premier adaptateur (#50)

### P1-16 (#49) · Contrat d'interface `ProviderAdapter` et modèles Pydantic
`story` `comp:providers` `size:M` — *dépend de #28, #29*
- [ ] `fetch(location) -> RawPayload` et `parse(RawPayload) -> list[ForecastPoint]`
      (`issued_at`, `valid_time`, `variable`, `value`, `window_start/end`, `model`)
- [ ] Validation Pydantic stricte : un champ manquant ou renommé lève une erreur bruyante
- [ ] Registre dynamique : `providers.yaml` → classe d'adaptateur

### P1-17 (#50) · Adaptateur Open-Meteo (multi-modèles)
`story` `comp:providers` `size:M` — *dépend de #48, #49, #24*
- [ ] Un appel par modèle (GFS, ICON, GEM, ECMWF) → `forecast_runs` distincts
- [ ] Heure d'émission réelle du run récupérée (pas `fetched_at`)
- [ ] Tests contractuels sur payload réel enregistré ; pluie vérifiée contre la convention

### P1-18 (#51) · Adaptateur OpenWeatherMap
`story` `comp:providers` `size:M` — *dépend de #48, #49, #25* — mêmes critères que #50 ;
respect du quota journalier.

### P1-19 (#52) · Adaptateur WeatherAPI.com
`story` `comp:providers` `size:M` — *dépend de #48, #49, #26* — mêmes critères que #50.

### P1-20 (#53) · Adaptateur Environnement Canada (GeoMet)
`story` `comp:providers` `size:L` — *dépend de #48, #49, #27* — mêmes critères que #50 ;
extraction ponctuelle depuis le service choisi en #27 ; modèle(s) GEM identifiés.

### P1-21 (#54) · Commande `wsb collect-providers`
`story` `comp:providers` `size:M` `chemin-critique` — *dépend de #39, #49, ≥ 1 adaptateur*
- [ ] Parcourt le registre, appelle chaque adaptateur pour chaque location, écrit le brut
- [ ] Retry/backoff `tenacity`, respect des quotas (compteur persistant par fournisseur/jour)
- [ ] Un échec d'un fournisseur n'empêche pas les autres ; incident journalisé dans
      `provider_incidents`
- [ ] Idempotent : relancer dans la même heure ne duplique rien

## Épic E7 (#6) — Normalisation et QC

### P1-22 (#55) · Bibliothèque de conversion d'unités
`story` `comp:pipeline` `size:S`
- [ ] °F→°C, inHg→hPa, mph→m/s, in→mm, direction 16 secteurs→degrés si besoin
- [ ] Tests par valeurs de référence **et** `hypothesis` (aller-retour, monotonie)

### P1-23 (#56) · Normalisation des observations station
`story` `comp:pipeline` `size:M` `chemin-critique` — *dépend de #40, #55, #29*
- [ ] Payload WU brut → lignes `observations` canoniques (SI, UTC, `payload_id`)
- [ ] Cumul horaire de pluie dérivé selon la règle de #29 ; remise à zéro minuit local gérée
- [ ] Pression station **et** pression niveau mer distinguées (ou l'une marquée absente)
- [ ] Rejouable : relancer sur le même brut = même résultat, zéro doublon

### P1-24 (#57) · Normalisation des prévisions fournisseurs
`story` `comp:pipeline` `size:M` `chemin-critique` — *dépend de #40, #49, #29*
- [ ] `ForecastPoint` → `forecasts` avec `lead_time_hours`, fenêtres ramenées à la convention
      « fin de fenêtre UTC »
- [ ] Test dédié au décalage d'une heure sur la pluie (fournisseur prospectif vs rétrospectif)
- [ ] Test sur une date de changement d'heure

### P1-25 (#58) · Moteur QC niveau 1
`story` `comp:pipeline` `size:M` — *dépend de #56*
- [ ] Contrôles : plage physique (depuis `variables.yaml`), saut maximal entre deux mesures,
      valeur figée (N heures identiques), trou de données
- [ ] Pose des flags dans `observations.qc_flags` + ligne dans `qc_events` ; **jamais de
      suppression**
- [ ] Seuils documentés dans `docs/qc.md` (½ page) ; tests sur cas synthétiques

### P1-26 (#59) · Job horaire de normalisation + QC
`story` `comp:pipeline` `size:S` — *dépend de #56, #57, #58*
- [ ] `wsb normalize` traite les payloads non encore normalisés, puis QC ; idempotent
- [ ] `wsb normalize --replay --since DATE` recalcule depuis le brut (tables dérivées purgées
      puis reconstruites, brut intact)

## Épic E8 (#7) — Appariement et métriques MVP

### P1-27 (#60) · Moteur d'appariement
`story` `comp:metrics` `size:L` — *dépend de #56, #57*
- [ ] Observation horaire ↔ toutes les prévisions visant le même `(location, variable,
      valid_time)` ; `lead_time_hours` et `lead_bin` (0–6, 6–24, 24–48, 48–72, 72+)
- [ ] Table `pairs` recalculable (`algorithm_version`), `qc_ok` hérité de l'observation
- [ ] Test bout-en-bout sur un jeu synthétique : nombre de paires et erreurs attendus connus

### P1-28 (#61) · Moteur de métriques MVP
`story` `comp:metrics` `size:M` — *dépend de #60*
- [ ] ME, MAE, RMSE, σ, MAE débiaisée par `(provider, model, variable, lead_bin, période)`
      avec N
- [ ] Erreur circulaire pour la direction du vent (sinon la métrique est fausse dès le MVP)
- [ ] `assets/cas_de_test.json` : valeurs de référence calculées à la main ; tests dessus
- [ ] Table `metric_aggregates` (sans IC pour l'instant, colonnes prévues)

### P1-29 (#62) · Rapport CLI
`story` `comp:metrics` `size:S` — *dépend de #61*
- [ ] `wsb report --variable temperature --since 30d` → tableau texte : fournisseur/modèle,
      lead_bin, N, MAE, ME, RMSE, période
- [ ] Bandeau obligatoire : « Sans intervalle de confiance : aucune conclusion de classement »
- [ ] Comparaison uniquement sur l'**intersection** des `valid_time` disponibles pour tous

### P1-30 (#63) · Complétude comme métrique
`story` `comp:metrics` `size:S` — *dépend de #56, #54*
- [ ] Vue/table journalière : % d'observations reçues vs attendues (≈ 1 108/jour à 78 s),
      % de snapshots fournisseurs réussis, dernière réception station
- [ ] `wsb status` l'affiche ; c'est la donnée du critère de sortie MVP

## Épic E9 (#8) — Infrastructure VPS, ordonnancement, exploitation

### P1-31 (#64) · Provisionner le VPS
`story` `comp:infra` `size:M` `chemin-critique` — *dépend de #31*
- [ ] Utilisateur non-root, SSH par clé, pare-feu (22, 80, 443), fail2ban, NTP, UTC
- [ ] Docker + Compose ; Postgres 16 sur volume dédié ; secrets via `.env` hors dépôt
- [ ] Procédure reproductible (script ou `docs/infra.md` ≤ 1 page)

### P1-32 (#65) · Ordonnancement cron
`story` `comp:infra` `size:S` — *dépend de #54, #59, #60*
- [ ] Snapshots fournisseurs selon la cadence du registre (ex. toutes les 6 h, décalées de la
      sortie des runs) ; normalisation/QC horaire ; appariement + métriques quotidiens
- [ ] Verrou anti-chevauchement ; chaque job écrit son statut (début, fin, succès) en base

### P1-33 (#66) · Sauvegardes et restauration
`story` `comp:infra` `size:M` `chemin-critique` — *dépend de #64*
- [ ] `pg_dump` quotidien chiffré + copie de `data/raw/` hors site (destination de #31)
- [ ] Rétention 30 jours ; **test de restauration réel** documenté et daté
- [ ] Alerte si une sauvegarde manque

### P1-34 (#67) · Monitoring de complétude et alertes
`story` `comp:infra` `size:M` `chemin-critique` — *dépend de #63, #65*
- [ ] Alertes : station muette > 15 min ; complétude < 95 % sur 24 h ; job en échec ;
      quota fournisseur > 80 % ; sauvegarde absente
- [ ] Canal à choisir (courriel, Telegram, Discord…) — décision dans la story
- [ ] Test : simuler chaque condition et recevoir l'alerte

### P1-35 (#68) · Runbook d'exploitation
`story` `comp:docs` `size:S` — *dépend de #46, #67*
- [ ] `docs/runbook.md` (1 page) : station muette · Pi redémarré · VPS indisponible · quota
      dépassé · restaurer une sauvegarde · rejouer la normalisation

### P1-36 (#69) · Suivi du critère de sortie MVP
`story` `comp:docs` `size:S` — *dépend de #63*
- [ ] Issue de suivi mise à jour chaque semaine : complétude des 7 derniers jours, incidents
- [ ] Fermée quand 30 jours consécutifs > 98 % sont atteints → ouverture de la phase 2

## Épic E10 (#9) — Documentation et méthodologie

### P1-37 (#70) · Skill `weather-verification`
`story` `comp:dev-tooling` `size:M`
- [ ] `.claude/skills/weather-verification/` : SKILL.md, `references/metriques.md`,
      `references/pieges.md`, `assets/cas_de_test.json` (partagé avec #61)
- [ ] Liste des erreurs interdites (MAE seul pour la pluie, écart linéaire sur la direction,
      conclusion sans IC, split aléatoire sur séries temporelles…)

### P1-38 (#71) · Docs d'équipe à jour
`story` `comp:docs` `size:S` — *en fin de phase*
- [ ] `docs/collecte.md` (1 page) : schéma Pi → VPS, tampon, rejeu
- [ ] README : état « phase 1 », liens vers les docs ; `docs/architecture.md` cohérent

---

# Phases 2 à 4 — épics seulement (à découper le moment venu)

| Milestone | Épic | Contenu | Prérequis |
|---|---|---|---|
| Phase 2 | E11 (#10) Baselines et skill scores | Persistance, climatologie (normales 1991–2020), skill score par cellule | ≥ 3 mois de paires |
| Phase 2 | E12 (#11) Précipitations : scores catégoriels | Seuils 0,2/1/5/10 mm, POD/FAR/CSI/ETS, Brier + diagramme de fiabilité si probabilité | E11 |
| Phase 2 | E13 (#12) Incertitude statistique | Bootstrap par blocs (IC 95 %), Diebold–Mariano HAC, correction FDR, stratifications (heure, saison, régime) | E11 |
| Phase 2 | E14 (#13) Plancher d'incertitude et dérive capteur | `uncertainty_floor` par station/variable, comparaison glissante aux stations voisines (METAR/ISD), CUSUM → `SENSOR_DRIFT`, flag `RADIATION_ERROR` | #23 |
| Phase 2 | E15 (#14) Scoring, sélection, journal des décisions | P(meilleur) bootstrap, hystérésis, fenêtre 90 j + cumul, statuts `selected/tied/insufficient_data`, `selections` versionné | E13, E14 |
| Phase 2 | E16 (#15) Dashboard Grafana | Grafana sur Postgres (lecture seule) : complétude, séries obs/prévisions, tableaux de métriques avec IC | E13 |
| Phase 3 | E17 (#16) Multi-stations et zones | Plusieurs stations, zones, couverture géographique, second capteur de température (redondance §9.4) | sortie phase 2 |
| Phase 3 | E18 (#17) Research Agent | Skill `weather-research`, agent mensuel offline, fiche fournisseur sourcée, statut `proposé` + validation humaine | E10 |
| Phase 3 | E19 (#18) API FastAPI de lecture | Scores, sélections, séries ; licence des fournisseurs vérifiée avant toute exposition | E15 |
| Phase 3 | E20 (#19) Prefect | Remplacer cron ; observabilité, reprises | #65 |
| Phase 4 | E21 (#20) Correction de biais (MOS) et blending | Régression puis gradient boosting ; fournisseur virtuel « ensemble » ; validation temporelle glissante | ≥ 1 an de données |
| Phase 4 | E22 (#21) Narration LLM des rapports | Texte à partir des métriques calculées, interdiction d'inventer un chiffre | E15 |

---

# Ordre suggéré de démarrage (deux personnes en parallèle)

| Semaine | PatLeGrand (matériel + code) | devzr24 (code) |
|---|---|---|
| 1 | #23 métadonnées station · #27 fiche GeoMet · #31 VPS | #22 doc v1.0 · #24/4/5 fiches · #29 variables · #30 protocole |
| 2 | #41 Pi · #42 hotspot/DNS · #32 clés | #34 projet · #35 CI · #36 CLAUDE.md · #37 compose |
| 3 | #64 VPS · #45 endpoint d'ingestion | #38/6/7 schéma · #55 unités |
| 4 | #43 collecteur · #44 expéditeur · #46 systemd | #48/16 contrat · #50 Open-Meteo |
| 5 | #66 sauvegardes · #51/19 adaptateurs | #56/24 normalisation · #58 QC · #54 collecte |
| 6 | #53 GeoMet · #67 monitoring | #60 appariement · #61 métriques · #62 rapport |

**Priorité absolue** : que les mesures de la station et les snapshots fournisseurs soient
archivés (brut) sur le VPS **avant la fin de la semaine 4**. Tout ce qui est après le brut
peut être rejoué ; le brut manqué est perdu.

---

# Procédure : créer le kanban (PatLeGrand, 2 minutes)

1. github.com → avatar → **Your projects** → **New project** → modèle **Board** →
   nom `weather-source-benchmark`.
2. Dans le projet : **⋯ → Settings → Manage access** → ajouter `devzr24` en **Admin**.
3. Toujours dans Settings : **Manage linked repositories** → lier `weather-source-benchmark`.
4. Renommer les colonnes : `Backlog` · `À faire` · `En cours` · `Revue` · `Fait`.
5. Donner le numéro du projet (visible dans l'URL) ; les issues sont versées avec
   `gh project item-add <n> --owner PatLeGrand --url <url-issue>` (71 fois, scriptable).

---

# Table de correspondance

| Identifiant | Issue |
|---|---|
| E1 | #1 |
| E2 | #2 |
| E4 | #3 |
| E3 | #4 |
| E6 | #5 |
| E7 | #6 |
| E8 | #7 |
| E9 | #8 |
| E10 | #9 |
| E11 | #10 |
| E12 | #11 |
| E13 | #12 |
| E14 | #13 |
| E15 | #14 |
| E16 | #15 |
| E17 | #16 |
| E18 | #17 |
| E19 | #18 |
| E20 | #19 |
| E21 | #20 |
| E22 | #21 |
| P0-1 | #22 |
| P0-2 | #23 |
| P0-3 | #24 |
| P0-4 | #25 |
| P0-5 | #26 |
| P0-6 | #27 |
| P0-7 | #28 |
| P0-8 | #29 |
| P0-9 | #30 |
| P0-10 | #31 |
| P0-11 | #32 |
| P0-12 | #33 |
| P1-1 | #34 |
| P1-2 | #35 |
| P1-3 | #36 |
| P1-4 | #37 |
| P1-5 | #38 |
| P1-6 | #39 |
| P1-7 | #40 |
| P1-8 | #41 |
| P1-9 | #42 |
| P1-10 | #43 |
| P1-11 | #44 |
| P1-12 | #45 |
| P1-13 | #46 |
| P1-14 | #47 |
| P1-15 | #48 |
| P1-16 | #49 |
| P1-17 | #50 |
| P1-18 | #51 |
| P1-19 | #52 |
| P1-20 | #53 |
| P1-21 | #54 |
| P1-22 | #55 |
| P1-23 | #56 |
| P1-24 | #57 |
| P1-25 | #58 |
| P1-26 | #59 |
| P1-27 | #60 |
| P1-28 | #61 |
| P1-29 | #62 |
| P1-30 | #63 |
| P1-31 | #64 |
| P1-32 | #65 |
| P1-33 | #66 |
| P1-34 | #67 |
| P1-35 | #68 |
| P1-36 | #69 |
| P1-37 | #70 |
| P1-38 | #71 |
