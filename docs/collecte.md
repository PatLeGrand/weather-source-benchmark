# Collecte station : du Pi au VPS

Le Pi intercepte les envois HTTP au format Weather Underground (WU) de la station.
Il les conserve localement, puis les transmet au VPS dès que la connexion le permet.

```text
Station ──HTTP WU──> Pi : collecteur → tampon SQLite → expéditeur
                                                        │ HTTPS POST
                                                        ▼
                              VPS : /ingest/station → archive brute
```

## Réception et tampon sur le Pi

Le collecteur masque les secrets avant toute écriture et dédoublonne les envois par hash.
Il écrit dans SQLite en mode WAL, avec `synchronous=FULL` par défaut, avant de répondre
`success` à la station. Chaque ligne conserve `received_at` en UTC, `clock_synced`,
`monotonic_ns` et `boot_id` pour documenter l'état de l'horloge à la réception.
Le brut reste immuable ; seul `sent_at`, l'état de transit, est renseigné après acquittement.

Deux processus utilisent le même tampon : `wsb station-collector --tampon <db>` et
`wsb station-sender --tampon <db>`. Ils utilisent `WSB_STATION_ID` ; l'expéditeur lit aussi
`WSB_INGEST_URL` et `WSB_STATION_TOKEN`. Le jeton reste hors dépôt et hors arguments CLI.
Le relais vers WU est optionnel (`wsb station-collector --relais-wu`) : asynchrone après la
réponse locale, au mieux et sans rejeu ; il ne conditionne pas l'archivage.

## Transfert et acquittement

L'expéditeur fait un `POST` HTTPS vers `/ingest/station`, avec authentification Bearer.
Il prend les plus anciennes lignes non acquittées, par lots de 500 au maximum, et réduit
le lot pour viser une enveloppe de 1 000 000 octets au plus.
Seuls les identifiants présents dans `acked` sont marqués dans `sent_at`.
Après un échec, il réessaie avec un délai exponentiel de base 5 s, plafonné à 900 s,
avec gigue ; un succès remet ce délai à zéro. Il ne purge que les lignes acquittées
depuis plus de 30 jours. Une coupure Internet laisse donc les lignes en attente sur le Pi.

## Archive sur le VPS

Le VPS conserve les blobs gzip et leur index `raw_payloads` immuables. Il n'acquitte
qu'après écriture durable ; un rejeu est idempotent. Les mesures invalides exploitables
sont conservées en quarantaine, sans modification ultérieure du brut.

Voir [la station](station.md), [l'architecture](architecture.md),
[l'infrastructure](infra.md) et [le déploiement de l'ingestion](../deploy/README.md).
