# Collecte station : transfert Pi → VPS

Décision de l'issue #30. Elle sert de contrat aux stories #43 (collecteur), #44 (expéditeur)
et #45 (endpoint d'ingestion). Mise en service : [API et TLS](../deploy/README.md).

## Le besoin
- La console envoie une mesure toutes les ~78 s, 3 fois de suite, soit environ 1 100 mesures
  et 3 300 requêtes par jour.
- La console ne garde rien en mémoire : une requête que le Pi n'a pas écrite est perdue.
- Une coupure d'Internet de 24 h, voire de plusieurs jours, ne doit rien faire perdre.

## Options comparées
| | HTTPS POST + jeton | SSH / rsync de fichiers | Postgres direct |
|---|---|---|---|
| Accusé de réception par mesure | oui | par fichier seulement | oui |
| Rejeu sans doublon | clé de hash | à gérer à la main | clé de hash |
| Surface exposée sur le VPS | 443 (déjà nécessaire) | SSH avec une clé du Pi | **5432 ouvert sur Internet** |
| Couplage au schéma de base | aucun | aucun | **fort** (les migrations cassent le Pi) |
| Côté VPS | un endpoint | un watcher en plus | rien |

**Choix : HTTPS POST + jeton + tampon SQLite local + idempotence par hash.**
- rsync oblige à donner au Pi un accès SSH et à ajouter un watcher côté VPS.
- Postgres direct expose la base et lie le Pi aux migrations.

## L'identifiant d'une mesure
- **Masquage d'abord.** `PASSWORD`, `PASSKEY` et `KEY` (casse ignorée) sont remplacés par
  `***` dans la query et dans le corps, avant toute écriture ou journalisation.
- **Hash ensuite.** `id = sha256` du JSON canonique (UTF-8, clés triées, séparateurs `,` et
  `:`) de `{station_id, method, path, query, body}`, avec la query masquée telle que reçue.
  La query est la chaîne brute, encodage URL compris (`%2A`, `+`…) : rien n'est décodé ni
  réencodé, seule la valeur des clés masquées est remplacée.
- **Version.** L'algorithme porte un numéro (`hash_version = 1`), envoyé avec chaque lot.
  Le changer impose de garder l'ancien côté VPS tant que le Pi l'utilise.
- Les 3 envois d'une mesure sont identiques et portent le même `dateutc` : ils donnent le
  même `id` (sauf cas ci-dessous). Le collecteur garde la première réception et ignore les
  deux autres (#43).
- Si `dateutc` est absent, vide ou vaut `now` (casse ignorée, permis par le protocole WU),
  la clé `received_at` (la chaîne ISO exacte envoyée dans le lot) est ajoutée à l'objet
  hashé ; sinon elle n'y figure pas. Deux mesures distinctes ne peuvent jamais fusionner.
  Contrepartie : les 3 envois donnent alors 3 lignes, regroupées plus tard par le
  `normalizer`. Aucun contrôle de format ni de plausibilité ne s'applique : `17:0:36`, ou
  une heure en avance d'1 h, reste un `dateutc` valide.
- Le VPS recalcule le hash à partir des mêmes champs. C'est le même algorithme des deux
  côtés : `wsb.station.enregistrement.identifiant`, avec un vecteur de référence figé dans
  les tests.
- Précisions (#43) :
  - `dateutc` est cherché dans la query, puis dans le corps. La première occurrence compte,
    décodée puis débarrassée de ses espaces.
  - La query est lue telle que `http.server` la décode (latin-1) ; la console n'envoie que
    de l'ASCII.
  - Corps JSON (la console envoie en GET) : clés secrètes masquées à toute profondeur, puis
    JSON réécrit en compact. C'est la seule exception au « rien n'est réencodé ».

## Côté Pi (#43, #44)
1. **Écrire avant de répondre.** Le collecteur insère la ligne dans SQLite, puis répond
   `success`. SQLite tourne en WAL avec `synchronous=FULL`. #43 mesure la latence sur le Pi.
   Si elle dépasse 100 ms, on passe d'abord à `synchronous=NORMAL` (en WAL, une coupure de
   courant peut perdre au plus les dernières écritures). Si ce n'est pas suffisant, on
   déplace la base sur un SSD USB. La durabilité passe avant la latence, et le critère de
   #43 sera amendé en ce sens si besoin.
2. **Horloge.** `received_at` est l'heure UTC de la première réception, à la microseconde
   (ISO 8601 avec `Z`), sur l'horloge système du Pi sous chrony.
   - `clock_synced` est vrai si chrony est synchronisé avec un écart inférieur à 1 s
     (vérifié chaque minute).
   - La ligne garde aussi l'horloge monotone et le `boot_id`, pour corriger après coup une
     mauvaise heure par une table dérivée, jamais par un UPDATE du brut.
3. **Tampon.** Le contenu d'une ligne ne change jamais. Seule la colonne de transit
   `sent_at` (date de l'accusé) est remplie plus tard.
4. **Expéditeur.** Il envoie les lignes non acquittées, de la plus ancienne à la
   plus récente, par lots de 500 au plus (~0,5 Mo). Il réduit le lot si le corps dépasse
   1 Mo.
   - Commande : `wsb station-sender --tampon <db>` ; variables `WSB_INGEST_URL`,
     `WSB_STATION_ID`, `WSB_STATION_TOKEN` (jeton, jamais en argument).
   - Backoff exponentiel de 5 s à 15 min, avec gigue, remis à zéro après un succès.
   - Rattrapage après 7 jours de coupure : environ 16 lots.
5. **Taille.** Une ligne fait ~0,7 Ko, à confirmer sur une fixture de `capture-wu.log`.
   - Environ 0,8 Mo par jour, soit **7 jours ≈ 6 Mo**.
   - Purge seulement des lignes acquittées depuis plus de 30 jours (#44). Le tampon n'est
     qu'un transit : la référence est l'archive du VPS, sauvegardée (#66).

## Côté VPS (#45)
- `POST https://<vps>/ingest/station`, derrière Caddy (TLS Let's Encrypt).
  - Aucun autre endpoint en phase 1.
  - Le port 80 reste ouvert pour le défi HTTP-01 de Let's Encrypt, sans redirection vers
    l'endpoint (`auto_https disable_redirects` dans le Caddyfile).
  - Limite de débit modeste.
- **Jeton** : `Authorization: Bearer <jeton>`, 32 octets aléatoires, un jeton par station.
  - Le VPS ne garde que son hash. La comparaison se fait en temps constant.
  - Le jeton doit correspondre au `station_id` du lot, sinon 403.
  - Rotation : plusieurs jetons actifs par station, révocation en retirant le hash.
  - Le jeton vit dans `.env` sur le Pi, jamais dans le dépôt ni dans les journaux.
- **Corps** : au plus 1 Mo.
  - `{station_id, hash_version, records: [{id, received_at, clock_synced, monotonic_ns,
    boot_id, method, path, query, body}]}`.
- **Insertion** append-only dans `raw_payloads`, avec `ON CONFLICT (sha256) DO NOTHING`
  (table créée par #39, `wsb.archive`) :
  - `sha256` = hash recalculé par le VPS (égal à `id` dans le cas normal) ;
  - `source = station:<station_id>` ;
  - `fetched_at = received_at` ;
  - `url = path?query` masquée ;
  - `http_status = 200` (la réponse du collecteur à la console) ;
  - le blob gzip contient l'enregistrement complet ;
  - colonnes fixées à l'insertion et jamais mises à jour (#39) :
    `ingested_at`, et `quarantine_reason` (nulle dans le cas normal).
- **Rien n'est jeté.** Un enregistrement dont le hash ne correspond pas, ou qui est
  invalide, est quand même archivé, avec `quarantine_reason` renseignée. Pour un
  enregistrement dont les champs sont inexploitables, `sha256` est le hash de son JSON
  canonique (mêmes règles que ci-dessus). Le `normalizer` ignore ces lignes ; une
  correction passe par une table dérivée, jamais par un UPDATE. Si le contenu recalculé
  existe déjà en base, rien n'est écrit et l'`id` est seulement acquitté, sans quarantaine.
- **Accusé seulement après écriture durable.** Si la ligne existe déjà, on n'écrit rien.
  Sinon le blob, nommé d'après le `sha256` (#39), est écrit dans un fichier temporaire,
  `fsync`, renommé atomiquement à son nom définitif, puis le dossier est `fsync` ; la ligne
  est alors commitée, et seulement ensuite l'`id` est acquitté. Un blob sans ligne, laissé
  par un plantage, est remplacé au rejeu ; un blob qui a sa ligne n'est jamais réécrit.
- **Réponse** `200 {acked: [...], quarantined: [{id, reason}]}`.
  - `acked` liste tous les `id` archivés, nouveaux, déjà connus ou mis en quarantaine : un
    rejeu est sans effet.
  - `quarantined` signale ceux mis en quarantaine ; le monitoring (#67) alerte dès le
    premier.
  - Lot refusé en bloc : rien n'est acquitté, le Pi garde les lignes et réessaie selon le
    backoff. Cas : 401/403 (jeton), 413 (taille), 400 (corps illisible, `station_id`
    absent), 422 (`hash_version` inconnue du VPS), 5xx.
  - Un refus permanent bloque la file (la plus ancienne ligne passe d'abord) : le Pi le
    journalise, et l'alerte « lignes en attente qui ne diminuent pas » (#67) le signale.
- **Monitoring (#67)**, trois indicateurs :
  - retard `ingested_at − received_at` ;
  - lignes en attente sur le Pi ;
  - écart entre l'horloge du Pi (en-tête `Date` du lot) et celle du VPS, avec alerte
    au-delà de 2 s.

## Hors périmètre
Une coupure de courant du Pi coupe aussi la collecte (un onduleur reste optionnel). Si la
console passe un jour en HTTPS, voir le plan B dans `docs/station.md`.
