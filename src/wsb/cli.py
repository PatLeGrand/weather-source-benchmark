"""Point d'entrée en ligne de commande."""

from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from wsb import __version__
from wsb.station.horloge import SuiviHorloge, lire_boot_id
from wsb.station.serveur import construire_serveur
from wsb.station.tampon import Tampon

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


class ModeSynchronous(StrEnum):
    """Modes de durabilité SQLite autorisés."""

    FULL = "FULL"
    NORMAL = "NORMAL"


@app.command("station-collector")
def station_collector(
    tampon: Annotated[Path, typer.Option("--tampon", help="Chemin du tampon SQLite.")],
    station_id: Annotated[str, typer.Option("--station-id", envvar="WSB_STATION_ID")],
    hote: Annotated[str, typer.Option("--hote")] = "0.0.0.0",
    port: Annotated[int, typer.Option("--port", min=0, max=65535)] = 80,
    synchronous: Annotated[ModeSynchronous, typer.Option("--synchronous")] = ModeSynchronous.FULL,
) -> None:
    """Reçoit les envois WU et les conserve avant de répondre."""
    stockage = Tampon(tampon, synchronous=synchronous.value)
    suivi = SuiviHorloge()
    try:
        with construire_serveur(hote, port, stockage, station_id, suivi, lire_boot_id()) as serveur:
            suivi.start()
            with suppress(KeyboardInterrupt):
                serveur.serve_forever()
    finally:
        suivi.fermer()
        stockage.fermer()
