---
name: provider-adapter
description: Implémenter ou modifier un adaptateur météo wsb à partir du registre, avec archivage brut et tests contractuels hors réseau.
---

# Adaptateur fournisseur

Lire `CLAUDE.md`, `src/wsb/providers/base.py`, la source effective dans
`config/providers.yaml` et sa fiche `docs/providers/`. Le registre porte les champs,
unités et sémantiques : ne pas les dupliquer par modèle dans l'adaptateur.

Partir de [adapter.py.txt](adapter.py.txt) et [test_adapter.py.txt](test_adapter.py.txt).
Enregistrer la classe avec `register`, puis importer son module dans
`src/wsb/providers/__init__.py` pour que `adapter_for` fonctionne sans import manuel.

`fetch` passe par `_get` et retourne les octets reçus, y compris les erreurs HTTP.
Aucune enveloppe JSON fabriquée. `parse` fonctionne sans réseau ni état de `fetch`.
Déterminer `issued_at` à partir d'une preuve archivée du run : jamais `fetched_at` ni
le temps de calcul serveur. Si l'API épingle un run par paramètre, vérifier URL,
modèle, cycle UTC et horizon à la relecture. Documenter séparément le délai de
publication utilisé pour sélectionner un run.

Extraire avec `point`; valider auparavant structure, unités fournisseur, longueurs,
horaires UTC et complétude de l'horizon. Tout écart lève `PayloadError`, sans extraction
partielle. Garder valeurs et heures fournisseur : conversions, interpolation,
accumulations et déplacements des fenêtres appartiennent à la normalisation #57.

Terminer avec la [checklist](checklist.md). Les tests réels utilisent des réponses
archivées avec provenance URL, date et modèle, jamais le réseau en CI.
