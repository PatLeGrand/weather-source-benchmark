# Installation Pi

Sur le Pi uniquement : installer le projet dans /opt/wsb avec uv sync --frozen,
installer chrony et créer le compte système wsb. Le code doit lui être lisible.
Créer /etc/wsb/pi.env (root:root, 0600) avec WSB_STATION_ID, WSB_INGEST_URL
(URL HTTPS) et WSB_STATION_TOKEN. Ne jamais versionner ni journaliser ce fichier.

Installer deploy/pi/wsb-*.service dans /etc/systemd/system/, puis exécuter
sudo systemctl daemon-reload et sudo systemctl enable --now wsb-collector wsb-shipper.
Consulter sudo journalctl -u wsb-collector -u wsb-shipper.
SQLite reste dans /var/lib/wsb/tampon.db : conserver ce répertoire aux mises à jour.
Le collecteur écoute sur le port 80. Le shipper envoie un lot vide authentifié
chaque cinq minutes ; le VPS doit accepter ces lots, sans écriture dans l'archive.

Validation matérielle restante : SIGKILL du PID principal du collecteur, nouveau
PID en moins de 10 s, puis reboot et vérification des deux services et des mesures.
RestartSec=2s fixe le délai de relance, la durée totale dépend du Pi.
Aucun test matériel n'a été réalisé dans cette session.
