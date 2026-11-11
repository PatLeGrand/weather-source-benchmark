# Ordonnancement des jobs (#65)

Timers systemd du VPS (`deploy/vps/systemd/`), horaires en UTC. Chaque timer lance
`wsb job <nom>` via le service `wsb-job@.service`.

| Job | Quand (UTC) | Travail |
|---|---|---|
| `collecte` | toutes les heures, hh:10 | sources dues à cette heure seulement |
| `normalisation` | toutes les heures, hh:40 | normalisation et QC (#59) |
| `quotidien` | 01:20, rattrapé au démarrage | appariement (#60) puis métriques de la veille (#61) |

**Source due** : toutes les `cadence_snapshot_h` heures à partir de *premier run + délai de
publication* (registre). Sans délai déclaré (GeoMet) : 5 h. Sans run publié : 00 h. Exemple :
GFS (runs 0/6/12/18, délai 8 h, cadence 6 h) est collecté à 02, 08, 14 et 20 h UTC.
Une heure manquée (VPS arrêté) n'est pas rattrapée : la source attend sa prochaine heure due.

**Statut** : table `job_runs` (`job`, `started_at`, `finished_at`, `status`, `detail`).
`status` vaut `en_cours`, `succes`, `echec` ou `saute`. `saute` = verrou déjà pris par une
exécution du même job (verrou consultatif PostgreSQL). Une ligne restée `en_cours` signale un
processus tué. En échec, `detail` ne garde que le type d'erreur ; la trace est dans
`journalctl -u wsb-job@<nom>`. Les incidents d'un fournisseur ne font pas échouer la collecte :
ils restent dans `provider_incidents` et le bilan dans `detail`.

## Installation sur le VPS
Prérequis : compte système `wsb` (membre du rôle `wsb_app` en base), application installée dans
`/opt/wsb/app` (`uv sync --locked`), migrations appliquées, et `/etc/wsb/jobs.env`
(root:wsb, 0640) avec `DATABASE_URL`, `WSB_RAW_DIR` et les clés nommées par le registre.

```sh
sudo install -m 0644 deploy/vps/systemd/wsb-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wsb-collecte.timer wsb-normalisation.timer wsb-quotidien.timer
systemctl list-timers 'wsb-*'
```
Test manuel : `sudo systemctl start wsb-job@normalisation.service`.
