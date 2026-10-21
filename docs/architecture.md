# Architecture — résumé

## Le principe
Une station locale mesure la météo réelle. On archive les prévisions de plusieurs
fournisseurs **au moment où elles sont émises**, on les compare ensuite aux mesures, et on
calcule qui se trompe le moins — par zone, par variable et par horizon.

## Le pipeline
```
Collecte (station + APIs) → Archive brute → Nettoyage/QC → Appariement → Erreurs → Classement
```
Tout est du code classique planifié (cron). **Aucune IA dans les calculs ni dans le choix
du fournisseur.**

## Où sert l'IA
- **Un agent de veille** : cherche et évalue de nouveaux fournisseurs (avec sources), on valide.
- **Claude Code** : aide au développement et à la revue de code.

## Les 3 points de vigilance
1. **Archiver dès le jour 1** — une prévision non stockée ne se récupère jamais.
2. **La station n'est pas parfaite** — un écart trop petit entre fournisseurs est déclaré « ex æquo ».
3. **Plusieurs fournisseurs utilisent le même modèle** (GFS, ECMWF…) — on le trace.

## Le score de confiance
« Confiance 91 % » = dans 91 % des tirages statistiques, ce fournisseur est le meilleur.
Pas de conclusion sans assez de données.

## Stack
Python · PostgreSQL · FastAPI · Grafana · Docker, sur une machine Linux allumée 24/7.
Station **VEVOR YT60234** : ses données sont captées en interceptant localement son
envoi vers Weather Underground.

## Étapes
| Phase | Contenu |
|---|---|
| 1 — MVP | Collecte fiable, 1 station, 3 fournisseurs, erreurs simples |
| 2 | Statistiques rigoureuses, dashboard |
| 3 | Plusieurs stations, agent de veille, API |
| 4 | Machine learning, combinaison des fournisseurs |
