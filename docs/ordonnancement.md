# Ordonnancement des jobs (#65)

Timers systemd du VPS (`deploy/vps/systemd/`), horaires en UTC. Chaque timer lance
`wsb job <nom>` via le service `wsb-job@.service`.

| Job | Quand (UTC) | Travail |
|---|---|---|
| `collecte` | toutes les heures, hh:10 | sources dues à cette heure seulement |
| `normalisation` | toutes les heures, hh:40 | normalisation et QC (#59) |
| `quotidien` | 04:20, rattrapé au démarrage | appariement (#60), métriques de J-1 à J-3 (#61), fenêtres 30 j, 90 j et cumul stratifiées avec IC (#143) |
| `alertes` | toutes les 5 min | alertes Discord (`docs/alertes.md`, #67) |
| `voisines` | toutes les heures, hh:25 | observations ECCC des stations voisines, fenêtre 48 h (`docs/providers/eccc-climat-horaire.md`, #169) |
| `selections` | lundi 05:30, rattrapé au démarrage | décisions de sélection 90 j et cumul avec hystérésis, journalisées ; changement de source signalé sur Discord (#201, #202) |

04:20 laisse passer les derniers runs 18Z de la veille (ECMWF : 18 h + 9 h = 03:00, collecté à
03:10, normalisé à 03:40). Recalculer trois jours absorbe les données tardives.

**Source due** : toutes les `cadence_snapshot_h` heures à partir de *premier run + délai de
publication* (registre). Sans délai déclaré (RDPS, HRDPS) : 5 h ; GDPS : 8 h. Sans run publié : 00 h. La cadence
doit diviser 24 ou en être un multiple (vérifié au chargement du registre). Exemple :
GFS (runs 0/6/12/18, délai 8 h, cadence 6 h) est collecté à 02, 08, 14 et 20 h UTC.
Une heure manquée (VPS arrêté) n'est pas rattrapée : la source attend sa prochaine heure due.

**Statut** : table `job_runs` (`job`, `started_at`, `finished_at`, `status`, `detail`).
`status` vaut `en_cours`, `succes`, `echec` ou `saute`. `saute` = verrou déjà pris par une
exécution du même job (verrou consultatif PostgreSQL). Une ligne restée `en_cours` sans
exécution active vient d'un processus tué : le lancement suivant du job la passe en `echec`
(« processus interrompu »). En échec, `detail` ne garde que le type d'erreur ; la trace est dans
`journalctl -u wsb-job@<nom>`. Les incidents d'un fournisseur ne font pas échouer la collecte :
ils restent dans `provider_incidents` et le bilan dans `detail`.

## Installation sur le VPS
Prérequis : application installée dans `/opt/wsb/app` (`uv sync --locked`), migrations
appliquées, rôle de base membre de `wsb_app`, et `/etc/wsb/jobs.env` (root:root, 0600 ; lu par
systemd avant le changement de compte) avec `DATABASE_URL`, `WSB_RAW_DIR=/srv/wsb/raw` et les
clés nommées par le registre. Le compte `wsb` doit pouvoir écrire l'archive brute (créée par
#64 au nom de l'administrateur) :

```sh
sudo useradd --system --no-create-home --shell /usr/sbin/nologin wsb
sudo chown -R wsb:wsb /srv/wsb/raw
sudo install -m 0644 deploy/vps/systemd/wsb-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wsb-collecte.timer wsb-normalisation.timer wsb-quotidien.timer \
  wsb-alertes.timer
systemctl list-timers 'wsb-*'
```
Test manuel : `sudo systemctl start wsb-job@normalisation.service`.
