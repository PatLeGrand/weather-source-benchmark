# Runbook d'exploitation (#68)

Tout est en UTC. VPS : `ssh ubuntu@169.58.142.183`, puis `sudo`. Les alertes arrivent sur
Discord ([alertes.md](alertes.md)). On ne supprime jamais de données : on corrige et on rejoue.

## Station muette (alerte « station muette »)
1. Sur le Pi : `sudo systemctl status wsb-collector wsb-shipper`, puis
   `sudo journalctl -u wsb-collector -u wsb-shipper --since -1h`.
2. Rien reçu par le collecteur : vérifier la station (alimentation, Wi-Fi, envoi vers le Pi).
3. Reçu mais pas envoyé : réseau du Pi ou VPS (section suivante). Les mesures attendent dans
   `/var/lib/wsb/tampon.db` et repartent seules ; ne rien effacer.
4. Sur le VPS, complétude de la veille : `sudo /opt/wsb/app/deploy/proprietaire.sh wsb status`.
   Station WU (`wu-pws/<code>`) : relevés 5 min de la journée UTC sur 288 attendus.

## Pi redémarré
Les services repartent seuls (`enable`). Vérifier les deux services, puis l'horloge
(`chronyc tracking`) : les mesures gardent `clock_synced`. Aucune action sur le tampon.

## VPS indisponible
1. Console OVH : état et redémarrage. Le Pi garde les mesures non acquittées jusqu'à l'envoi.
2. Après retour : `sudo /opt/wsb/app/deploy/vps/check.sh`, `systemctl --failed`,
   `systemctl list-timers 'wsb-*'`, `curl -fsS http://127.0.0.1:8001/api/sante`.
3. Une prévision manquée n'est pas rattrapée ([ordonnancement.md](ordonnancement.md)).
4. VPS perdu : nouveau VPS (`deploy/vps/provision.sh`, [infra.md](infra.md)), puis restaurer.

## Quota fournisseur dépassé (alerte « quota »)
Les incidents ne bloquent pas la collecte (table `provider_incidents`, détail dans
`journalctl -u wsb-job@collecte`). Attendre la fenêtre suivante ou baisser la cadence dans
`config/providers.yaml` (PR, puis déploiement). Clé refusée (401) : la remplacer dans
`/etc/wsb/jobs.env` sans l'afficher (`sudoedit`), puis
`sudo systemctl start wsb-job@collecte.service`.

## Restaurer une sauvegarde
Test sans risque : `sudo wsb-restore-test`. Restauration réelle :
[sauvegardes.md](sauvegardes.md#restauration) (`deploy/backup/`), puis redéployer.

Alerte « Test de restauration des sauvegardes en échec » : lire
`journalctl -u wsb-restore-test`, corriger, puis `sudo systemctl start wsb-restore-test`.

## Rejouer la normalisation
- Prévisions (idempotent) : `sudo systemctl start wsb-job@normalisation.service`.
- Observations depuis une date (propriétaire) :
  `sudo /opt/wsb/app/deploy/proprietaire.sh wsb normalize --replay --since AAAA-MM-JJ`.

## Charger les normales climatologiques (#140)
Après `wsb seed` ou l'ajout d'une station, avec le compte des jobs (archive
détenue par `wsb`, ne pas passer par `proprietaire.sh`) :
`sudo systemd-run --wait --pipe -p User=wsb -p Group=wsb -p EnvironmentFile=/etc/wsb/jobs.env -p WorkingDirectory=/opt/wsb/app -E TZ=UTC /opt/wsb/app/.venv/bin/wsb ingest-climate-normals`.
Relance sans risque : les normales présentes sont conservées et les réponses ECCC archivées
de nouveau, sans rien supprimer. Une station déplacée garde son ancienne référence : en changer
est une décision (issue). Contrôle : 12 lignes par station
(`SELECT location_id, count(*) FROM climate_normals GROUP BY 1`).

## Déployer
`deploy/deploy.sh` ([deploy/README.md](../deploy/README.md#déployer-la-démo-139)). En cas
d'échec, les timers restent suspendus : corriger, puis relancer le script ou
`sudo systemctl start wsb-collecte.timer wsb-normalisation.timer wsb-quotidien.timer wsb-alertes.timer`.
