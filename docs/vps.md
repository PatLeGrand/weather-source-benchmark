# Choix du VPS et du stockage hors site

Proposition pour l'issue #31, **à valider à deux** avant la commande. Elle prépare #64
(provisionner le VPS) et #66 (sauvegardes).

## Le besoin
- Postgres 16, pipeline et endpoint d'ingestion : 2 vCPU, 4 Go de RAM et 40 Go de disque
  suffisent au MVP.
- Datacenter proche du Québec, données hébergées au Canada de préférence.
- Archive brute répliquée **chez un autre fournisseur** : si le compte VPS est perdu,
  l'archive survit.

## VPS comparés
Prix publics relevés le 2026-11-04 en USD, hors taxes. **Ils sont à revérifier au panier**,
en CAD.

| Offre | Lieu | Ressources | Prix/mois | Sauvegardes |
|---|---|---|---|---|
| **OVHcloud VPS-1** | Beauharnois (QC) | 2 vCores · 4 Go · 40 Go NVMe | ≈ 6,20 $ | option payante, à vérifier |
| DigitalOcean Basic | Toronto | 2 vCPU · 4 Go · 80 Go | 24 $ (21 $ en AMD) | +20 % hebdo, +30 % quotidien |
| Hetzner CPX21 | Ashburn (É.-U.) | 3 vCPU · 4 Go · 80 Go | ≈ 37 $ | +20 % ; 1 To de trafic |

Hetzner n'est plus intéressant en Amérique du Nord : ses prix ont augmenté deux fois en 2026,
et les gammes bon marché ne sont proposées qu'en Europe. De plus, les données sortiraient du
Canada.

## Stockage hors site comparé
L'estimation est de quelques Go par an d'archive brute (station + fournisseurs), à confirmer
après un mois de collecte.

| Option | Prix | Pour | Contre |
|---|---|---|---|
| **Backblaze B2** | ≈ 6,95 $/To/mois, 10 Go gratuits | autre fournisseur, compatible S3, quasi gratuit à notre volume | hébergé aux É.-U. ou en UE |
| OVHcloud Object Storage (Canada) | ≈ 8 $/To/mois, sortie gratuite | reste au Canada | même fournisseur que le VPS |
| Disque chez l'un de nous | 0 $ | données chez nous | dépend d'une machine et d'une connexion domestiques |

## Recommandation
- **VPS : OVHcloud VPS-1 à Beauharnois.** C'est exactement le gabarit voulu, au Québec, pour
  environ 4 fois moins cher que DigitalOcean. Il faut prendre l'option de sauvegarde
  automatique si son prix est raisonnable.
- **Hors site : Backblaze B2**, avec `restic` (chiffré côté client) : le `pg_dump` quotidien,
  plus l'archive brute. Le chiffrement rend acceptable l'hébergement hors Canada.
- **Coût total visé** : moins de 15 $ CAD par mois.

## Décision
- [ ] Offre retenue : …
- [ ] Commande passée par … ; accès SSH par clé pour les deux membres
- [ ] Compte de stockage hors site créé, identifiants dans le gestionnaire de mots de passe
