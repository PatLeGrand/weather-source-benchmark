# Ingestion station sur le VPS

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
