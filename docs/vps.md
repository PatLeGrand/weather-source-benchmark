# VPS et stockage hors site

Décision de l'issue #31. Elle sert de base à #64 (provisionner le VPS) et #66 (sauvegardes).

## Décision
- **VPS : OVHcloud VPS-1, à Beauharnois (QC), dédié au projet.** 2 vCores, 4 Go de RAM,
  40 Go NVMe, pour environ 6,20 $ US par mois, à confirmer en CAD au panier. C'est exactement le
  gabarit du MVP, et les données restent au Canada.
- **Copie hors site : automatique, chaque nuit**, chiffrée côté VPS avec `restic`. Elle contient
  le `pg_dump` du jour et la nouvelle partie de l'archive brute. Une prévision passée ne se
  retélécharge pas : ce qui n'est pas copié peut être perdu pour de bon.
- **Destination : Backblaze B2.** Les 10 premiers Go sont gratuits, puis c'est ≈ 6,95 $/To/mois.
  C'est un autre fournisseur que le VPS. Les données sont chiffrées avant l'envoi, donc un
  hébergement hors Canada est acceptable.
- **Coût visé** : moins de 15 $ CAD par mois.

## Alternatives écartées
Comparaison faite le 2026-11-04 :
- **VPS existant de PatLeGrand.** Il est déjà chargé : 1,2 Gi de RAM libre sur 3,7, avec du
  swap utilisé. Postgres ou l'endpoint risqueraient d'être tués faute de mémoire, ce qui ferait
  perdre des données d'ingestion.
- **DigitalOcean à Toronto** : 24 $ par mois pour le même gabarit.
- **Hetzner à Ashburn** : environ 37 $, et les données seraient hors Canada.
- **OVHcloud Object Storage au Canada** (≈ 8 $/To) : même fournisseur que le VPS, donc pas une
  vraie copie hors site.

## À faire
- [ ] Commander le VPS-1 ; ajouter l'option de sauvegarde OVHcloud si son prix est faible
- [ ] Accès SSH par clé pour PatLeGrand et devzr24
- [ ] Créer le compte Backblaze B2 ; ranger ses identifiants et le mot de passe `restic` dans le
      gestionnaire de mots de passe
- [ ] Tester une restauration depuis B2 (#66)
