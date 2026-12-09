# Sauvegardes et restauration (#66)

Chaque nuit à 03:00 UTC, `wsb-backup` fait un `pg_dump` (plus les rôles) et l'envoie avec
l'archive brute dans un dépôt `restic` chiffré sur Backblaze B2 (décision #31, [vps.md](vps.md)).
L'archive brute est seulement lue : le service la monte en lecture seule. Fichiers : `deploy/backup/`.

## Clé B2 sans suppression
La clé du VPS a `listBuckets, listFiles, readFiles, writeFiles`, **jamais `deleteFiles`**. restic passe
à rclone `--b2-hard-delete` par défaut ; nos scripts le retirent. Ses verrous sont alors masqués
(*hide*) et non supprimés. Un VPS compromis ne peut que masquer des fichiers, et une version masquée
reste récupérable pendant 30 jours. Règle de cycle de vie du bucket : `daysFromHidingToDeleting: 30`.
En cas de compromission, depuis le poste admin et dans ces 30 jours : révoquer la clé du VPS, puis
supprimer les marqueurs de masquage et les versions récentes suspectes (console B2, « Show versions »).
Le contrôle ci-dessous est local : la fraîcheur des instantanés vue depuis B2 relève de #67.

## Mise en place (une fois, sur le VPS)
1. B2 : créer le bucket privé avec la règle ci-dessus, puis la clé restreinte à ce bucket.
   Ranger l'identifiant, la clé et le mot de passe restic dans le gestionnaire de mots de passe.
2. Créer `/etc/wsb/backup.conf` d'après `deploy/backup/backup.conf.example`, puis
   `/etc/wsb/restic-password`. Les deux en root:root, 0600 ; jamais dans le dépôt.
3. Copier `deploy/backup/` sur le VPS et lancer `sudo ./install.sh` (restic, rclone, scripts dans
   `/usr/local/sbin`, minuteries systemd).
4. Initialiser le dépôt : `sudo sh -c 'set -a; . /etc/wsb/backup.conf; restic -o rclone.args="serve restic --stdio" init'`.
5. Premier essai : `sudo systemctl start wsb-backup && journalctl -u wsb-backup -n 20`.

## Rétention : 30 jours, depuis le poste admin
Une fois par mois, avec la clé B2 complète, qui ne va jamais sur le VPS :
`restic forget --host wsb-vps --tag nightly --keep-within 30d --prune`.
Seuls des instantanés sont oubliés. Le dernier contient toute l'archive brute, qui n'est jamais
supprimée. Sur le VPS, seul le dernier dump est gardé, dans `/var/backups/wsb`.

## Sauvegarde manquante
`wsb-backup` horodate chaque réussite dans `/var/lib/wsb-backup/last-success`. À 06:00 UTC,
`wsb-backup-check` échoue (code 1) si la dernière sauvegarde date de plus de 26 h
(`SAUVEGARDE MANQUANTE`), ou si `/var/lib/wsb-backup/last-restore-test` est absent ou date de plus
de 35 j (`TEST DE RESTAURATION MANQUANT` — lancer un premier `sudo wsb-restore-test` après
installation). `systemctl --failed` le montre. Vérifier à la main : `sudo wsb-backup-check`.
Ce signal sera repris par les alertes (#67).

## Restauration
- **Test (sans risque)** : `sudo wsb-restore-test`. Le script restaure le dernier instantané dans
  `/var/tmp`, puis dans un Postgres jetable. Il compte les lignes par table et les compare à la base
  vivante, puis vérifie le SHA-256 de chaque fichier brut restauré. Il finit par une ligne `RÉSULTAT`
  et efface la copie restaurée. Il faut autant d'espace libre que la sauvegarde : au-delà de quelques
  mois d'archive, le lancer sur une machine vierge (restic, rclone, Docker, même configuration).
- **Réelle** : `restic restore latest --host wsb-vps --tag nightly --target /` remet le dump et
  l'archive brute en place. Ensuite, avec `/etc/wsb/.env` restauré et la base démarrée (`provision.sh`),
  dans un shell root (`sudo -i`), avec `c="docker compose --env-file /etc/wsb/.env --project-directory /opt/wsb exec -T db"` :
  `$c sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < /var/backups/wsb/globals.sql`, puis
  `$c sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < /var/backups/wsb/wsb.dump`.
  Les erreurs « role already exists » sont attendues. Les observations de la station se rejouent
  depuis le Pi ([vps.md](vps.md)).

- **Test automatique (#213)** : `wsb-restore-test.timer` lance ce test le 1er de chaque mois à
  05:00 UTC. Au démarrage, le script nettoie d'éventuels conteneurs `wsb-restore-test-*` et
  dossiers `wsb-restore.*` laissés par un arrêt brutal précédent. Il écrit
  `/var/lib/wsb-backup/last-restore-test` (ligne `RÉSULTAT`) s'il réussit ; sinon alerte Discord.
  Il échoue si l'instantané a plus de 30 h, si la révision Alembic diffère, si une table manque,
  si une table principale s'écarte de plus de 5 % de la base vivante (`raw_payloads` et
  `selections` ne doivent jamais avoir plus de lignes que la production), ou si le nombre de
  fichiers bruts restaurés dépasse l'archive vivante ou tombe sous 95 % de celle-ci.

## Journal des tests de restauration
Coller la ligne `RÉSULTAT`. Les écarts de lignes viennent de l'ingestion écrite depuis l'instantané.

| Date (UTC) | Machine | Durée | Tables / fichiers bruts | Manifeste | Écarts | Par |
|---|---|---|---|---|---|---|
| à faire | | | | | | |
