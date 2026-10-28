"""Point d'entrée en ligne de commande."""

from typing import Annotated

import typer

from wsb import __version__

app = typer.Typer(help="weather-source-benchmark", no_args_is_help=True)


def _afficher_version(valeur: bool) -> None:
    if valeur:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def principal(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_afficher_version,
            is_eager=True,
            help="Affiche la version et quitte.",
        ),
    ] = False,
) -> None:
    """weather-source-benchmark."""
