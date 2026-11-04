# VPS et stockage hors site

Décision de l'issue #31. Elle sert de base à #64 (provisionner le VPS) et #66 (sauvegardes).

## Décision
- **VPS : celui de PatLeGrand, déjà en service.** Il a le gabarit du MVP (2 vCPU, 4 Go de RAM,
  40 Go de disque) et ne coûte rien de plus. L'archive brute et Postgres sont stockés sur son disque.
- **Copie hors site : automatique, chaque nuit**, chiffrée avec `restic` côté VPS. Elle contient
  le `pg_dump` du jour et la nouvelle partie de l'archive brute. Une copie « de temps en temps »
  ne suffit pas : une prévision passée ne se retélécharge pas, donc tout ce qui est perdu entre
  deux copies l'est pour de bon.
- **Destination de la copie : Backblaze B2.** Les 10 premiers Go sont gratuits, puis c'est
  ≈ 6,95 $/To/mois. Il est compatible S3 et c'est un autre fournisseur que le VPS. Les données
  sont chiffrées avant l'envoi, donc un hébergement hors Canada est acceptable.

## VPS partagé : règles d'isolation
Le VPS héberge déjà d'autres services :
- Utilisateur système dédié `wsb`. Le projet tourne en conteneurs Docker Compose, dans son propre
  réseau.
- Postgres n'est jamais exposé à Internet : seul l'endpoint d'ingestion passe par le reverse
  proxy en 443.
- Limites mémoire par conteneur. 4 Go partagés, c'est juste : on surveille la RAM et le disque,
  et on alerte au-delà de 80 % (#67).
- Les secrets du projet vont dans son propre `.env`, séparé des autres services.

## Alternatives écartées
On a comparé un nouveau VPS le 2026-11-04 : OVHcloud VPS-1 à Beauharnois (≈ 6 $/mois),
DigitalOcean à Toronto (24 $) et Hetzner à Ashburn (≈ 37 $). Ce sont des solutions de repli si le
VPS partagé devient trop juste.

## À faire
- [ ] Accès SSH par clé pour devzr24 (utilisateur `wsb` ou compte personnel)
- [ ] Compte Backblaze B2 ; ses identifiants et le mot de passe `restic` dans le gestionnaire
- [ ] Restauration testée une fois depuis B2 (#66)
