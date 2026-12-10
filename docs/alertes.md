# Alertes de monitoring (#67)

**Canal : Discord**, par webhook (décision de l'équipe). Le job `alertes` tourne toutes les
5 min (`wsb-alertes.timer`, UTC) et poste une ligne par nouvelle condition, puis une ligne
« ✅ Rétabli » quand elle disparaît. Une condition qui persiste n'est pas renvoyée.

| Condition | Seuil |
|---|---|
| Station muette | aucune réception valide (hors quarantaine) depuis plus de 15 min |
| Complétude | < 95 % sur la journée UTC de la veille (`wsb status`), par station et par source/lieu |
| Job en échec | dernière exécution terminée d'un job en `echec` (`job_runs`) |
| Quota fournisseur | appels > 80 % du quota déclaré, par heure, jour ou mois UTC (`provider_calls`) |
| Dérive du capteur | heures `SENSOR_DRIFT` de moins de 7 jours ; une alerte par épisode, close par `wsb derive-rebaser` (`docs/qc.md`) |
| Horloge de la station | écart médian sur 24 h entre réception WU et dernier relevé hors de [−2 min, 5 min + 2 min] ; seuil `WSB_HORLOGE_SEUIL_S` (`docs/qc.md`, `CLOCK_DRIFT`) |
| Sauvegarde absente | témoin `/var/lib/wsb-backup/last-success` absent, illisible ou de plus de 26 h |

Historique : table `alerts` (un épisode par condition, soldé au rétablissement, jamais
supprimé). Si Discord refuse l'envoi, rien n'est enregistré, le job passe en `echec` et l'envoi
est retenté 5 min plus tard.

## Configuration sur le VPS
1. Discord : *Paramètres du salon → Intégrations → Webhooks → Nouveau webhook*, copier l'URL.
2. L'ajouter dans `/etc/wsb/jobs.env` (root:root, 0600) : `WSB_DISCORD_WEBHOOK_URL=<url>`.
   C'est un secret : jamais dans le dépôt ni dans un ticket. Fuite : supprimer le webhook et en
   recréer un.
3. Relancer `deploy/backup/install.sh` (le témoin devient lisible par le compte `wsb` à la
   sauvegarde suivante), puis installer et activer `wsb-alertes.timer` comme les autres
   timers (`docs/ordonnancement.md`).
