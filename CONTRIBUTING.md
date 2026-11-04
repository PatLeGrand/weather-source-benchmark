# Contribuer

## Une issue = une branche = une PR
1. Partir d'une issue du [kanban](https://github.com/users/PatLeGrand/projects/1) et déplacer sa
   carte en **En cours**.
2. Créer la branche depuis l'issue, pour la lier à l'issue :
   `gh issue develop <n°> --base develop --name <type>/<n°>-<slug> --checkout`
   (`type` : `feat`, `fix`, `docs`, `refactor`, `test`, `chore`).
3. Ouvrir une PR **vers `develop`**. L'autre personne la relit, sans auto-approbation. Carte en
   **En revue**. Lier la PR à l'issue **à la main** (issue → Development → engrenage → cocher
   la PR) : la branche liée ne lie pas la PR.
4. Une fois la PR approuvée et la CI verte : fusion en **squash**. Une PR vers `develop` ne ferme
   pas l'issue : déplacer la carte en **Terminé** à la main ; l'issue se ferme à la release.
   `main` ne reçoit que les releases (`develop → main`, merge commit).

Aucun commit direct sur `main` ni sur `develop`.

## Commits
En français, au format `type(portée): description`, par exemple
`feat(station): métadonnées de la station`. Le titre de la PR devient le commit squashé :
on y ajoute le numéro de l'**issue**, `(#23)`.

## Définition de « fini »
- PR relue par l'autre personne
- ruff, mypy et pytest verts en CI
- doc mise à jour si le comportement change
- aucune clé ni aucun secret dans le dépôt, tout en UTC
- archive brute immuable : jamais de suppression, un flag QC à la place ; aucun LLM dans le
  calcul des erreurs, des scores ou la sélection ; aucun classement sans intervalle de confiance

## Secrets
1. Copier `.env.example` en `.env` (ignoré par git) et le remplir avec les clés du gestionnaire
   de mots de passe partagé. Jamais par le dépôt, une issue, une PR ou un chat.
   Le code lit `os.environ`, pas `.env` : le charger avec `export UV_ENV_FILE=.env` (vaut aussi
   pour `make`), ou `uv run --env-file .env …`.
2. Nouvelle variable : ajouter son nom, sans valeur, dans `.env.example`, et la clé dans le
   gestionnaire.
3. Clé exposée (commit, journal, capture) : la révoquer chez le fournisseur, la régénérer, mettre
   à jour le gestionnaire, prévenir l'autre personne, vérifier les journaux d'usage du
   fournisseur. La retirer du fichier ou du commit ne suffit pas (l'historique et les clones la
   gardent) : seule la révocation compte, et on ne réécrit pas l'historique de `develop`/`main`.
4. Le hook `gitleaks` (pre-commit) et la CI bloquent un secret. Vraie clé : la retirer du commit
   et, si elle a été poussée, appliquer le point 3. Faux positif : dans les tests, utiliser une clé
   factice qui n'a pas la forme d'une vraie (`cle-factice-owm`, pas 32 caractères hexadécimaux) ;
   sinon, en dernier recours, ajouter son empreinte dans `.gitleaksignore` avec un commentaire.

## Tests et lint
```bash
uv sync
make test        # uv run pytest
make lint        # ruff check + ruff format --check
make typecheck   # uv run mypy
make format      # applique le formatage
```
Sans `DATABASE_URL`, les tests de base de données sont sautés en local mais tournent en CI
(Postgres de service, migrations appliquées comme `make migrate`) : un « vert local » ne
garantit pas une CI verte. Pour les lancer en local : Postgres, `DATABASE_URL`, `make migrate`.
Hooks locaux, optionnels mais conseillés : `uv run pre-commit install`.
