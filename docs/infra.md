# Infrastructure VPS (#64)

VPS validé le 2026-11-11 : `169.58.142.183`, Ubuntu 24.04, compte sudo `ubuntu` par clé.
Les scripts de `deploy/vps/` s'exécutent **sur le VPS**. L'hôte et PostgreSQL utilisent UTC.

## Configuration
- SSH par clé seulement, root refusé ; UFW autorise TCP 22/80/443 et fail2ban protège SSH.
- NTP : `systemd-timesyncd`. Docker/Compose officiels ; PostgreSQL 16.15 épinglé par digest,
  lié à `127.0.0.1:5432`, journaux bornés et volume externe `wsb_pgdata` dédié (`down -v` le conserve).
- Secrets dans `/etc/wsb/.env` (root:root, 0600 ; dossier 0700), hors dépôt. Les variables
  `POSTGRES_USER`, `POSTGRES_DB`, `POSTGRES_PASSWORD` sont générées seulement sans base existante.
  `OWM_API_KEY` et `WEATHERAPI_KEY` sont ajoutées par saisie privée, sans affichage. Sauvegarder les secrets
  dans le gestionnaire de mots de passe ; les clés météo sont destinées aux futurs services applicatifs.

## Procédure et relance
1. Tester une connexion par clé et `sudo -n true`. Rassembler les clés publiques des administrateurs
   dans `cles.pub`. Les clés fournies sont ajoutées sans retirer les clés déjà installées.
2. Copier tout `deploy/vps/` et `cles.pub` dans un dossier temporaire du VPS, puis exécuter :
   `sudo WSB_ADMIN_USER=ubuntu WSB_SSH_KEYS_FILE=./cles.pub ./provision.sh`.
3. Sans fermer la session, tester `ssh ubuntu@169.58.142.183`, puis `sudo ./check.sh` sur le VPS.
   Depuis l'extérieur, vérifier que 5432 est inaccessible. Ne pas afficher `docker compose config`
   sans `--quiet` : ses variables interpolées contiennent les secrets.
4. Pour gérer la base : `sudo docker compose --env-file /etc/wsb/.env --project-directory /opt/wsb ps`.
   Une base existante sans fichier de secrets provoque un arrêt : restaurer les secrets, jamais les régénérer.
   Un ancien `/opt/wsb/.env` doit être migré vers `/etc/wsb/.env` avant la première relance.

## Cloud-init et validation réelle
Le correctif ciblé `configure-cloud-init.py` retire le module `bootcmd` seulement si les trois commandes
fournisseur connues sont présentes (réactivation SSH root et `pkill` avant le lancement de SSH). Les autres
modules restent actifs ; aucun reset ni rejeu du premier démarrage. Un redémarrage applique ce correctif.
Vérifié : SSH/sudo, UFW/fail2ban, UTC/NTP, base saine, secrets inchangés à la relance, persistance après
redémarrage du conteneur et du VPS, HTTP 200 des deux API météo. Cloud-init termine sans erreur ; il reste
un avertissement fournisseur non bloquant sur `chpasswd.list`. La clé du second administrateur reste à ajouter.
Hors périmètre : Caddy/API, cron (#65), sauvegardes (#66), alertes (#67). Le volume n'est pas une sauvegarde.
