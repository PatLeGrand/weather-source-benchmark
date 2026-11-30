# VPS et stockage hors site

Décision de l'issue #31. Elle sert de base à #64 (provisionner le VPS) et #66 (sauvegardes).

## Décision
- **VPS : OVHcloud VPS-1, à Beauharnois (QC), dédié au projet.** 2 vCores, 4 Go de RAM,
  40 Go NVMe, pour environ 6,20 $ US par mois, à confirmer en CAD au panier. C'est exactement le
  gabarit du MVP, et les données restent au Canada.
- **Disque** (déduction, à remesurer après le 1er mois) :
  - Archive brute : ~6 Mo/jour de contenu, mais ~7 600 fichiers par jour (GeoMet ~6 500, station
    ~1 100) et un bloc de 4 Ko minimum chacun, soit **~30 Mo/jour sur disque, ~11 Go/an**.
  - Base : ~37 000 lignes de prévision par jour (12 sources), soit ~3 Go/an avec les index.
  - Système, Docker et place temporaire du `pg_dump` : ~8 Go.
  - Total ~14 Go/an : **70 % des 40 Go atteints en ~1,5 an**. Alerte à 70 % (#67). Le budget prévoit
    un disque additionnel ou le VPS-2 à ce moment-là, sauf si #39 regroupe l'archive en fichiers
    plus gros et compressés (archive ramenée à ~1 Go/an, à confirmer en #39).
- **Copie hors site : automatique, chaque nuit à 03:00 UTC** (VPS réglé en UTC), chiffrée côté
  VPS avec `restic`. Elle contient le `pg_dump` du jour et la nouvelle partie de l'archive brute.
  Une prévision passée ne se retélécharge pas : ce qui n'est pas copié peut être perdu pour de bon.
- **Perte maximale** si le VPS est perdu : jusqu'à 24 h de prévisions, à condition que la copie
  de la veille ait réussi (échec de copie → alerte, #67). Les observations de la station se
  rejouent depuis le Pi, qui garde les lignes acquittées 30 jours (`collecte.md`), après remise à
  zéro de `sent_at` sur la période perdue (outil à prévoir en #44) ; l'ingestion est idempotente.
  Ces 30 jours bornent le délai de restauration.
- **Destination : Backblaze B2.** Les 10 premiers Go sont gratuits, puis c'est ≈ 6,95 $/To/mois.
  C'est un autre fournisseur que le VPS. Les données sont chiffrées avant l'envoi, donc un
  hébergement hors Canada est acceptable.
- **Copie B2 non supprimable depuis le VPS** (archive immuable appliquée à la sauvegarde) : un VPS
  compromis ou un `restic forget --prune` mal réglé ne doit pas pouvoir effacer la copie. Cible :
  le VPS n'a qu'une clé B2 sans `deleteFiles` ; le `prune` et la rétention se font depuis un poste
  admin, dont la clé ne va jamais sur le VPS.
  **Non acquis** : `restic` supprime ses fichiers de verrou à chaque commande, ce que cette clé
  interdit (avec l'Object Lock en plus, les verrous orphelins resteraient 30 jours). À trancher en
  #66 : réglage `restic`, Object Lock, règle de cycle de vie B2 ou autre outil.
  **Tranché en #66** : masquage via rclone et cycle de vie de 30 jours, voir [sauvegardes.md](sauvegardes.md).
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
- [ ] Commander le VPS-1. D'après la page OVH, il inclut une sauvegarde quotidienne (à confirmer à
      la commande) : utile pour restaurer vite, mais elle ne remplace pas B2 (même fournisseur)
- [ ] Accès SSH par clé pour PatLeGrand et devzr24
- [ ] Créer le compte Backblaze B2, le bucket et la clé restreinte du VPS ; ranger les
      identifiants et le mot de passe `restic` dans le gestionnaire de mots de passe
- [ ] #66, critères : `backup` nocturne sans erreur avec la clé restreinte ; `prune` réussi depuis
      le poste admin ; rétention des instantanés fixée ; restauration sur une machine vierge, depuis
      B2 seul, en moins de 2 h, avec hash de l'archive identiques et nombre de lignes égal
