# Contribuer

## Une issue = une branche = une PR
1. Partir d'une issue du [kanban](https://github.com/users/PatLeGrand/projects/1) et déplacer sa
   carte en **En cours**.
2. Créer la branche depuis l'issue, pour la lier à l'issue :
   `gh issue develop <n°> --base develop --name <type>/<n°>-<slug> --checkout`
   (`type` : `feat`, `fix`, `docs`, `refactor`, `test`, `chore`).
3. Ouvrir une PR **vers `develop`**. L'autre personne la relit, sans auto-approbation. Carte en
   **En revue**.
4. Une fois la PR approuvée et la CI verte : fusion en **squash**, carte en **Terminé**.
   `main` ne reçoit que les releases (`develop → main`, merge commit).

Aucun commit direct sur `main` ni sur `develop`.

## Commits
En français, au format `type(portée): description`, par exemple
`feat(station): métadonnées de la station`. Le titre de la PR devient le commit squashé :
on y ajoute le numéro, `(#23)`.

## Définition de « fini »
- PR relue par l'autre personne
- ruff, mypy et pytest verts en CI
- doc mise à jour si le comportement change
- aucune clé ni aucun secret dans le dépôt, tout en UTC

## Tests et lint
```bash
uv sync
make test        # uv run pytest
make lint        # ruff check + ruff format --check
make typecheck   # uv run mypy
make format      # applique le formatage
```
Hooks locaux, optionnels mais conseillés : `uv run pre-commit install`.
