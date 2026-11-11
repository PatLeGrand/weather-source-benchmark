# Infrastructure VPS (#64)

Cible : OVHcloud VPS-1 (Debian 12 ou Ubuntu 22.04+), décision dans [vps.md](vps.md). Tout est en UTC.
Les fichiers sont dans `deploy/vps/` ; les scripts s'exécutent **sur le VPS**, jamais sur un poste local.

## Ce que fait `provision.sh`
- Utilisateur non-root `wsb` (sudo sans mot de passe), connexion **par clé SSH seulement** ;
  `root` et le mot de passe SSH sont refusés (`/etc/ssh/sshd_config.d/00-wsb.conf`).
- Pare-feu `ufw` : entrant refusé sauf 22, 80, 443. `fail2ban` sur `sshd` (5 essais / 10 min → 1 h).
- Fuseau UTC et NTP (`chrony`).
- Docker + Compose (dépôt officiel) ; Postgres 16 (`compose.yaml`) sur le volume Docker dédié
  `wsb_pgdata`, lié à `127.0.0.1:5432` seulement (Docker contourne `ufw` : ne jamais publier ce port).
- Secrets : `/opt/wsb/.env` (0600) est généré sur le VPS avec un mot de passe aléatoire ; rien n'est
  dans le dépôt. Le ranger aussi dans le gestionnaire de mots de passe.

## Procédure
1. Commander le VPS (hors dépôt), noter l'IP, vérifier l'accès `ssh root@<ip>` ou l'utilisateur initial.
2. Rassembler les clés publiques de PatLeGrand et devzr24 dans un fichier `cles.pub` (une par ligne).
3. Copier `deploy/vps/` et `cles.pub` sur le VPS, puis :
   `sudo WSB_ADMIN_USER=wsb WSB_SSH_KEYS_FILE=./cles.pub ./provision.sh`
   (relançable sans danger ; les clés refusées ou absentes stoppent le script avant de toucher SSH).
4. **Sans fermer la session**, ouvrir `ssh wsb@<ip>` dans un second terminal.
5. Vérifier : `sudo ./check.sh` (code ≠ 0 si un contrôle échoue). Tester aussi de l'extérieur :
   `nmap -Pn -p 22,80,443,5432 <ip>` doit montrer 5432 filtré.

Astuce : `ssh -o IdentitiesOnly=yes -i <cle> wsb@<ip>` ; plus de 5 clés dans l'agent déclenchent fail2ban.

## Limites
- **Préparé, pas déployé** : aucun VPS n'a été utilisé ; la procédure reste à valider sur la vraie cible.
- Hors périmètre : Caddy et l'API (voir `deploy/README.md`), sauvegardes (#66), cron (#65), alertes (#67).
- Les rôles Postgres applicatifs (`wsb_app`) sont créés par les migrations ; `wsb` est le compte propriétaire.
