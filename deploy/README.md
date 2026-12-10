# Déployer la démo (#139)

`deploy/deploy.sh`, en root sur le VPS (`ubuntu@169.58.142.183`). Il part toujours d'un
**commit** (`git archive`), jamais d'une copie de travail. Depuis un clone propre, le front
étant construit depuis le même commit :

```bash
git fetch && git switch --detach origin/develop && c=$(git rev-parse --short HEAD)
git archive --format=tar.gz -o wsb-$c.tar.gz $c && git show $c:deploy/deploy.sh > deploy.sh
npm --prefix frontend ci && npm --prefix frontend run build && tar -C frontend/dist -czf front.tar.gz .
scp wsb-$c.tar.gz front.tar.gz deploy.sh ubuntu@169.58.142.183:/tmp/
ssh -t ubuntu@169.58.142.183 sudo bash /tmp/deploy.sh /tmp/wsb-$c.tar.gz --front /tmp/front.tar.gz
```

Le script suspend les timers, attend la fin des jobs, installe le code (`uv sync --locked`),
applique les migrations et `wsb seed`, installe les unités systemd, relance l'API, installe Caddy
(`Caddyfile.demo` validé avant installation), puis vérifie API et HTTPS. Les timers ne
reprennent qu'en cas de réussite ; sinon il affiche la commande pour les relancer.
`--front` est facultatif ; `--rafraichir` lance une collecte et la normalisation.
Domaine : `WSB_SITE` (défaut `<ip-avec-tirets>.sslip.io`), adresse : `WSB_IP`.
Accès : identifiant `demo`, mot de passe dans `/etc/wsb/demo-password` (créé s'il manque,
jamais affiché : `sudo cat` sur le VPS). Commit en place : `/opt/wsb/commit-deploye`.

## Droits PostgreSQL

| Compte | Fichier | Peut |
|---|---|---|
| propriétaire | `/etc/wsb/.env` | migrations (`alembic`), `wsb seed`, `wsb normalize --replay` |
| jobs et API (`wsb_app`) | `/etc/wsb/jobs.env` | lire le référentiel, ajouter à l'archive et aux tables dérivées ; jamais modifier le référentiel |
| Grafana (`wsb_grafana`, membre de `wsb_lecture`) | `/etc/wsb/grafana/db-password` | `SELECT` sur les vues du schéma `grafana` seulement ; aucun accès aux tables `public` |

Commande propriétaire, sans afficher de secret (l'URL ne passe que dans l'environnement) :
`sudo /opt/wsb/app/deploy/proprietaire.sh wsb seed` ou `… proprietaire.sh alembic upgrade head`.

Nouvelle variable dans `config/variables.yaml` (ex. `shortwave_radiation`, #171) : `deploy.sh`
l'ajoute en base (`wsb seed`). Les heures déjà normalisées ne la reçoivent que par
`wsb normalize --replay --since YYYY-MM-DD` (propriétaire).

# Grafana en lecture seule (#159)

Interne : aucune route Caddy, port sur `127.0.0.1:3001` (le 3000 de l'hôte est pris par une autre
application du VPS). Prérequis : migration 0012 appliquée.

```bash
# 1. Fichiers de provisioning et compose (à refaire si deploy/vps/ change)
sudo rm -rf /opt/wsb/grafana && sudo cp -r /opt/wsb/app/deploy/vps/grafana /opt/wsb/grafana
sudo chmod -R u=rwX,go=rX /opt/wsb/grafana   # lisible par l'uid 472 du conteneur
sudo install -m 644 /opt/wsb/app/deploy/vps/compose.yaml /opt/wsb/compose.yaml
# 2. Rôle wsb_grafana + secrets /etc/wsb/grafana/{db-password,admin-password} (jamais affichés).
#    Interrompu ? Le relancer : il resynchronise le mot de passe.
sudo /opt/wsb/app/deploy/vps/grafana-role.sh
# 3. Démarrage ; --force-recreate remonte le dossier recopié à l'étape 1
cd /opt/wsb && sudo docker compose --env-file /etc/wsb/.env up -d --force-recreate grafana
```

- **Accès** : `ssh -N -L 3000:127.0.0.1:3001 ubuntu@169.58.142.183`, puis http://localhost:3000
  (identifiant `admin`, mot de passe : `sudo cat /etc/wsb/grafana/admin-password`).
- **Secrets** : `/etc/wsb/grafana` (`500`, uid 472 = compte du conteneur) ne contient que ces deux
  fichiers (`400`, uid 472) ; seul ce dossier est monté, en lecture seule. `/etc/wsb/.env` n'est
  jamais exposé au conteneur.
- **Vérifier** : Connections > Data sources > `wsb` > « Save & test » doit répondre OK ; dans
  Explore, `SELECT count(*) FROM observations` (vue `grafana`) réussit et
  `SELECT 1 FROM public.observations` échoue (`permission denied`).
- **Arrêt** : `cd /opt/wsb && sudo docker compose --env-file /etc/wsb/.env stop grafana`.
- **Rotation** : `sudo rm /etc/wsb/grafana/db-password && sudo /opt/wsb/app/deploy/vps/grafana-role.sh`
  puis `docker compose … restart grafana`. Admin : changer le mot de passe dans l'interface ne
  suffit pas ; supprimer `admin-password`, relancer le script, supprimer le volume
  `wsb_grafana_data` (`docker volume rm`, Grafana arrêté) et redémarrer.
- **Tableaux de bord (#160)** : JSON de `deploy/vps/grafana/dashboards/`, non modifiables dans
  l'interface ; modifier le JSON (validé par `tests/test_grafana_dashboards.py`) et redéployer.
  « Séries » : observations vs prévisions par source et tranche d'horizon, en UTC ; gris = avant
  mise en service, orange = flag QC de normalisation (pas les `qc_events`). Le lieu des
  prévisions est celui de la station (#189). Limite : cumuls appariés sur `valid_time` seul.
  « Métriques » : MAE, RMSE, biais et IC 95 % lus tels quels dans `grafana.metriques`, filtrés
  par fenêtre (30j, 90j, cumul) et date de fin, strate et horizon. Tableau descriptif, pas un
  classement : ordre alphabétique, ne départage jamais deux sources, même à IC disjoints
  (échantillons propres à chaque source ; classement : `wsb report`) ;
  `insufficient_data` affiché tel quel avec N. Précipitations absentes (voir `wsb precip`).
  « Complétude » (#180) : station et chaque fournisseur/modèle sur 7 et 30 journées UTC closes
  (moyenne des % journaliers de `wsb status`) et pire jour sur 30, rouge sous 98 %. Rempli par
  le job `completude` (01:10 UTC, J-1 à J-9) ; une fois au déploiement, l'historique :
  `sudo /opt/wsb/app/deploy/proprietaire.sh wsb completude --since <mise en service>`.

# Station via Weather Underground (#151)

Renseigner `WU_API_KEY` et `WU_STATION_ID` dans `/etc/wsb/jobs.env` avec un éditeur
(fichier `root:root`, mode `600`) **avant le déploiement qui active le timer**, jamais
dans les arguments de commande ni les logs. Sinon le job échoue toutes les cinq
minutes et déclenche une alerte dédoublonnée.
`deploy.sh` installe et active automatiquement `wsb-station-wu.timer`. Il effectue une
lecture toutes les cinq minutes en UTC et un rattrapage dédoublonné jusqu’à sept jours
après une panne via `history/all`, au premier passage de chaque heure UTC. Le pire cas
est de 288 + 7 × 24 = 456 appels/jour et ≤ 8 appels/passage.
Vérifier avec `systemctl list-timers wsb-station-wu.timer` et
`journalctl -u wsb-job@station-wu -n 20` (journald borné). Pour une lecture manuelle,
lancer `wsb station-wu` dans l'environnement du service. Arrêter la planification avec
`systemctl disable --now wsb-station-wu.timer`.

L'alerte de silence WU requiert simultanément l'absence d'un HTTP 200 WU valide depuis
plus d'une heure et l'absence de réception poussée valide dans les quinze dernières minutes ([#129](https://github.com/PatLeGrand/weather-source-benchmark/issues/129)).

`wsb-voisines.timer` (hh:25 UTC, installé par `deploy.sh`) collecte les observations ECCC des
stations voisines (API publique, sans clé) : `journalctl -u wsb-job@voisines -n 20`.

`wsb-selections.timer` (lundi 05:30 UTC, installé par `deploy.sh`) journalise chaque semaine
les décisions de sélection (`selected` / `tied` / `insufficient_data`) des fenêtres 90 j et
cumul, sur la P(meilleur) calculée par le job quotidien. Une source retenue ne change qu'après
deux semaines consécutives (hystérésis) ; tout changement part sur Discord. Lecture :
`wsb report --variable temperature --since 30d` (bloc « Décisions de sélection » en fin de
rapport) ou `journalctl -u wsb-job@selections -n 20`.

`wsb ingestion-server` et `deploy/Caddyfile` (`/ingest/station`) sont conservés pour un
futur Pi mais non déployés, car `deploy.sh` installe `Caddyfile.demo` sans cette route.

# Ingestion station sur le VPS (Pi, non déployée)

Préparer Python et les dépendances (`uv sync --locked`), puis exporter `DATABASE_URL`
et `WSB_RAW_DIR=/srv/wsb/raw`. Appliquer les migrations avec un compte propriétaire :
`uv run alembic upgrade head`. Le service utilise un compte membre de `wsb_app`
(SELECT/INSERT seulement sur l'archive), avec accès en écriture au dossier des blobs.

1. Générer un jeton de 32 octets avec `python -c 'import secrets; print(secrets.token_hex(32))'`.
   Le conserver dans le gestionnaire de mots de passe et sur le Pi ; jamais dans le dépôt.
2. Calculer son SHA-256 sans l'inscrire dans l'historique du shell :
   `python -c 'import getpass, hashlib; print(hashlib.sha256(getpass.getpass("Jeton : ").encode()).hexdigest())'`.
3. Créer `/etc/wsb/station-tokens.json`, lisible seulement par le compte du service, au format
   `{"sta-01": ["<hash hexadécimal de 64 caractères>"]}`. Exporter
   `WSB_STATION_TOKENS_FILE=/etc/wsb/station-tokens.json`, puis lancer
   `uv run wsb ingestion-server`. Le serveur écoute sur **127.0.0.1:8000**.
4. Installer `deploy/Caddyfile`, fournir `WSB_INGEST_DOMAIN` à l'environnement de Caddy,
   pointer ce DNS vers le VPS et autoriser 80/443. Caddy obtient le certificat ; seul
   `POST /ingest/station` est relayé. Le port 8000 ne doit pas être exposé.

Rotation : ajouter le nouveau hash à la liste de la station, redémarrer l'API, changer
le jeton du Pi, puis retirer l'ancien hash et redémarrer. Le fichier n'est lu qu'au démarrage.
Aucun journal d'accès n'est activé dans l'API ni dans le Caddyfile fourni.

Le lot suit [le contrat de collecte](../docs/collecte.md) : au plus 500 enregistrements
et 1 000 000 octets, `Authorization: Bearer <jeton>`. Les identifiants de transit doivent
être des SHA-256 hexadécimaux ; une enveloppe sans identifiants exploitables est refusée
(400). Les autres erreurs de mesure sont archivées en quarantaine. Tout secret restant
est masqué avant archivage ; si le masquage est impossible, le lot est refusé sans acquittement.
Les lots sont limités à 60 par minute et par station, dans chaque processus API (429 et
`Retry-After: 60`) : utiliser un seul processus pour cette limite globale au MVP.

La réponse contient `acked` (tous les identifiants durables), `quarantined` (nouveaux
éléments mis en quarantaine), `accepted` (nouvelles archives) et `already_known` (rejeux).
L'ordre des listes est indépendant de celui du lot. Une erreur d'archivage renvoie 503,
sans acquittement : le Pi réessaie tout le lot. Un blob écrit avant une transaction
annulée reste orphelin et sera repris au rejeu, conformément à l'archive #39.

Validation du déploiement : `caddy validate --config deploy/Caddyfile --adapter caddyfile`,
puis vérifier HTTPS avec un jeton et un lot de test, et les réponses 404 de `/docs` et `/`.
Le provisionnement, les unités systemd et les sauvegardes relèvent de #64/#66.

# API de lecture (#18)

Lecture seule, sans clé : `uvicorn wsb.api:app --host 127.0.0.1 --port 8001` avec
`DATABASE_URL` exporté (idéalement un rôle limité à SELECT). En production :
`deploy/wsb-api.service` (compte `wsb`, `EnvironmentFile=/etc/wsb/jobs.env`) ; la copier
dans `/etc/systemd/system/`, puis `systemctl enable --now wsb-api`. Routes sous `/api`
(`sante`, `sources`, `lieux`, `variables`, `previsions`, `scores`), dates UTC suffixe `Z`.
`/docs` n'existe qu'avec `WSB_API_DOCS=1` (développement). CORS : `http://localhost:5173` seul.
`completude_24h` est un pourcentage (0–100) sur 24 h glissantes ; les appels sont comptés
par fournisseur, les incidents par modèle quand une erreur HTTP les y rattache.
