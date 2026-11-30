# Checklist de livraison

- [ ] Une source effective fournisseur/modèle du registre par instance.
- [ ] Appels bornés, via `_get`; erreurs HTTP et corps exact archivables.
- [ ] `adapter_for` disponible par import normal du paquet.
- [ ] Parse rejouable dans une nouvelle instance sans réseau.
- [ ] Heure du run prouvée par données archivées; UTC; aucune substitution par collecte.
- [ ] Champs, unités, types, tailles, horaires, doublons et horizon contrôlés.
- [ ] Null, booléen, chaîne numérique, NaN et infini refusés dans l'horizon.
- [ ] Valeurs/unités source et convention pluie conservées; normalisation reportée à #57.
- [ ] Tests contractuels sur fixtures réelles avec URL, date, modèle et licence/provenance.
- [ ] MockTransport vérifie requête, nombre d'appels, erreurs HTTP et absence de réseau au parse.
- [ ] Tests négatifs vérifient erreurs explicites plutôt que résultats partiels.
- [ ] Fiche fournisseur et registre cohérents; pytest, ruff et mypy passent.
