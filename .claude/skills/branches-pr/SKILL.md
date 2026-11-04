---
name: branches-pr
description: Convention Git du projet — une branche par feature/issue tirée de develop, PR vers develop fusionnée en squash, release develop → main. À utiliser pour créer une branche, commiter, ouvrir, mettre à jour ou fusionner une pull request, ou préparer une release.
---

# Branches et pull requests

## Modèle
```
main     ← releases uniquement (PR develop → main, merge commit)
develop  ← intégration : chaque feature y arrive en UN commit (squash)
<type>/<issue>-<slug>  ← une branche par feature/issue, tirée de develop
```
- Jamais de commit direct sur `main` ni `develop` : tout passe par une PR.
- Une branche = une issue = une PR. Si la PR grossit au-delà d'une story (taille L), on découpe.
- Commit, push, PR et merge : **seulement quand l'utilisateur le demande** (CLAUDE.md).
  L'`implementer` ne touche jamais aux branches ; c'est l'orchestrateur qui s'en charge.

## Nommage
Branche : `<type>/<n° issue>-<slug>` — slug court, minuscules, sans accents, tirets.
Ex. `feat/23-metadonnees-station`, `fix/41-rejeu-doublons`, `docs/22-architecture-v1`.
Sans issue (rare, outillage) : `chore/<slug>`.

| type | usage |
|---|---|
| `feat` | nouvelle fonctionnalité (stories) |
| `fix` | correction de bug |
| `docs` | documentation seule |
| `refactor` | restructuration sans changement de comportement |
| `test` | tests seuls |
| `chore` / `ci` | outillage, dépendances, CI, config Claude |

## 1. Démarrer une feature
**Toujours créer la branche liée à l'issue**, pour que la branche apparaisse dans le
panneau « Development » de l'issue :
```bash
git fetch origin
gh issue develop 23 --base develop --name feat/23-metadonnees-station --checkout
```
Pourquoi : `Closes #23` ne lie une PR à son issue que si elle vise la branche par défaut
(`main`). Nos PR visent `develop` : sans branche liée, l'issue ne montre aucune branche.
Le lien ne se pose qu'à la création. Une branche déjà poussée ne peut plus être liée par
l'API (GitHub l'ignore sans erreur).
**La branche liée ne lie pas la PR** (constaté sur #27 / PR #83) : le lien PR ↔ issue se
pose à la main, voir §4.

Vérifier d'abord `git status` : un arbre sale suit la branche, ne pas embarquer des
changements sans rapport.
Puis, avant le premier fichier modifié : `kanban.sh <n°> en-cours --assign` (skill `kanban`).

## 2. Commits sur la branche
Messages en français, format `type(portée): description` (portée optionnelle = `comp:` de
l'issue : station, providers, db, pipeline, metrics, infra, docs). Les commits intermédiaires
peuvent être petits : seul le titre de la PR survit au squash.
Avant de pousser : `ruff check`, `ruff format --check`, `mypy`, `pytest` sur le périmètre.

## 3. Rester à jour avec develop
Branche personnelle → rebase :
```bash
git fetch origin && git rebase origin/develop
git push --force-with-lease
```
Branche partagée avec l'autre personne → `git merge origin/develop` à la place (pas de force-push).

## 4. Ouvrir la PR (toujours vers develop)
```bash
git push -u origin HEAD
gh pr create --base develop --title "feat(station): métadonnées de la station (#23)" \
  --reviewer <l'autre membre> --body-file <fichier>
```
- **Titre = futur message du commit squash** : `type(portée): description (#issue)`.
- Reviewer : l'autre personne (devzr24 ↔ PatLeGrand). Pas d'auto-approbation.
- Corps : utiliser ce gabarit.
```markdown
## Quoi
<1–3 lignes>

## Pourquoi
Closes #23

## Vérifications
- [ ] ruff + mypy + pytest verts
- [ ] doc touchée si le comportement change
- [ ] aucune clé d'API, tout en UTC
```
- Toujours passer `--base develop` explicitement (la branche par défaut du dépôt est `main`).
- Après création, **demander à l'utilisateur de lier la PR à l'issue** : la carte du kanban
  n'affiche que le champ « Linked pull requests », et aucune API publique, à notre
  connaissance, ne pose ce lien. Dans l'issue : panneau Development → engrenage → cocher la
  PR. Puis vérifier (`gh issue develop --list` ne montre que la branche) ; `gh` remplace
  `{owner}` / `{repo}` tout seul :
  ```bash
  gh api graphql -F owner='{owner}' -F repo='{repo}' \
    -f query='query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){
      issue(number:<n°>){closedByPullRequestsReferences(first:5,includeClosedPrs:true){nodes{number}}}}}' \
    --jq '.data.repository.issue.closedByPullRequestsReferences.nodes[].number'
  ```
  La commande doit afficher le n° de la PR. **Sortie vide (même avec code retour 0) = PR non
  liée** : ne pas conclure « vérifié », redemander à l'utilisateur de faire le lien.
- Carte du kanban : `kanban.sh <n°> en-revue` (skill `kanban`).

## 5. Fusionner (squash dans develop)
Conditions : approbation de l'autre personne + CI verte + demande explicite de l'utilisateur.
```bash
gh pr merge <n°> --squash --delete-branch \
  --subject "feat(station): métadonnées de la station (#23)" --body "Closes #23"
git switch develop && git pull --ff-only
```
`--delete-branch` supprime la branche distante et locale. Si la locale reste, `git branch -D`
(le squash n'est pas vu comme « mergé » par git, d'où `-D`).
Le corps du squash ne garde que `Closes #N` (+ une ligne de contexte si utile), pas la liste
des commits intermédiaires.
Puis carte du kanban : `kanban.sh <n°> termine` (skill `kanban`) : la PR vers `develop` ne
ferme pas l'issue, donc rien ne bouge tout seul.

## 6. Release (develop → main)
```bash
gh pr create --base main --head develop --title "release: AAAA-MM-JJ" --body "<liste des PR incluses>"
gh pr merge <n°> --merge          # merge commit, PAS de squash, PAS de --delete-branch
```
Pourquoi pas de squash ici : squasher une branche longue durée fait diverger `main` et
`develop` (conflits à chaque release suivante). Les `Closes #N` arrivent sur `main` à ce
moment-là, donc les issues se ferment à la release tant que `main` reste la branche par défaut.

## 7. Kanban
Projet GitHub : https://github.com/users/PatLeGrand/projects/1. Colonnes : À faire · En cours ·
En revue · Terminé. Celui qui fait avancer l'issue déplace sa carte : **En cours** à la création
de la branche (§1), **En revue** à l'ouverture de la PR (§4), **Terminé** au merge dans
`develop` (§5). PR fermée sans merge → retour en À faire.
Normalement via `kanban.sh` (skill `kanban`) ; commandes manuelles ci-dessous en secours.
```bash
# id de la carte de l'issue N
gh project item-list 1 --owner PatLeGrand --limit 200 --format json \
  --jq '.items[] | select(.content.number==N) | .id'
# changer son statut
gh project item-edit --project-id PVT_kwHODMm2LM4BpI5h --id <id carte> \
  --field-id PVTSSF_lAHODMm2LM4BpI5hzhnl1xA --single-select-option-id <option>
```
Options : À faire `3321aca8` · En cours `4b503382` · En revue `cc25791c` · Terminé `4b437470`.
Le jeton `gh` doit avoir le scope `project` (`gh auth refresh -s project`).

## Correctif urgent sur main (hotfix)
`hotfix/<issue>-<slug>` tirée de `origin/main` → PR vers `main` en squash → puis PR
`main → develop` en merge commit pour redescendre le correctif.

## Pièges
- `gh pr merge --delete-branch` sur une PR dont la tête est `develop` supprimerait `develop`.
- Une PR vers `develop` ne ferme pas l'issue au merge et n'est pas liée par `Closes #N`
  (GitHub ne le fait que sur la branche par défaut) : d'où la branche liée (§1) et le lien
  manuel de la PR (§4). La fermeture arrive avec la release, ou à la main sur le kanban.
- `git switch -c … origin/develop` règle l'amont sur `develop` : un `git push` nu
  pousserait vers `develop`. Pousser avec `git push -u origin HEAD`.
- Ne jamais réécrire l'historique de `main` ou `develop` (pas de force-push).
