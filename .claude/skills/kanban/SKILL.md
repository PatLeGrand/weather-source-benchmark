---
name: kanban
description: Tenir à jour le kanban GitHub du projet (Project « weather-source-benchmark » de PatLeGrand) — déplacer une issue entre À faire, En cours, En revue et Terminé selon l'avancement, et s'attribuer l'issue dès qu'on code dessus. À utiliser dès qu'on commence à coder sur une issue, qu'on ouvre ou fusionne sa PR, qu'une review demande des changements ou qu'un travail est abandonné.
---

# Kanban

Le kanban est le GitHub Project n°1 de PatLeGrand. Ses automatisations GitHub sont toutes
désactivées (seul le propriétaire peut les activer) : **aucune carte ne bouge toute seule**.
C'est l'orchestrateur qui les déplace, avec `kanban.sh` (jamais l'`implementer`).

```bash
.claude/skills/kanban/kanban.sh 29                     # statut, attribution, épic parent
.claude/skills/kanban/kanban.sh 29 en-cours --assign   # déplacer et s'attribuer
```
Statuts : `a-faire`, `en-cours`, `en-revue`, `termine`. Le script ajoute l'issue au
Project si elle n'y est pas. L'appeler depuis la racine du dépôt, exactement sous cette
forme : c'est elle qui est autorisée dans `.claude/settings.json` (pas de demande de permission).

## Quand déplacer
| Moment | Commande |
|---|---|
| On commence à coder sur l'issue (branche créée, avant le premier fichier modifié) | `en-cours --assign` |
| PR ouverte et prête (pas en brouillon) | `en-revue` |
| La review demande des changements et on reprend le code | `en-cours` |
| PR fusionnée (squash) dans `develop` | `termine` |
| PR fermée sans fusion, travail abandonné ou reporté | `a-faire` (demander s'il faut retirer l'attribution) |

« Coder » veut dire modifier des fichiers du dépôt pour cette issue. Lire, répondre à une
question ou relire la PR de l'autre personne ne déplace rien et n'attribue rien.

## Règles
- **Attribution** : au compte `gh` courant, ajoutée à celles qui existent ; on ne retire
  jamais personne. Si l'issue est déjà attribuée à quelqu'un d'autre, le script s'arrête
  (code 3) : demander à l'utilisateur, l'autre personne travaille peut-être dessus. Relancer
  avec `--force` seulement s'il dit oui.
- **Épics** : le passage d'une story en `en-cours` fait passer son épic parent en
  `en-cours` s'il était à faire. Quand la dernière story d'un épic passe en `termine`, le
  script l'indique : le signaler à l'utilisateur au lieu de déplacer l'épic.
- **Terminé ≠ fermé** : nos PR visent `develop`, l'issue reste ouverte jusqu'à la release
  (voir skill `branches-pr`). Ne pas fermer l'issue.
- Ne pas ajouter les PR au Project : elles apparaissent déjà sur la carte de l'issue via la
  branche liée, une carte de PR ferait doublon.
- Kanban partagé : ne déplacer que les issues sur lesquelles on travaille. Pas de
  « rangement » des autres cartes sans demande.
- Si le script échoue (droits, réseau), ne pas bloquer le travail : le dire à l'utilisateur.
