"""Point d'entrée en ligne de commande."""

from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from wsb import __version__
from wsb.registry import CONFIG_DIR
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
    relais_wu: Annotated[
        bool, typer.Option("--relais-wu", help="Retransmet à WU après réponse locale.")
    ] = False,
    synchronous: Annotated[ModeSynchronous, typer.Option("--synchronous")] = ModeSynchronous.FULL,
) -> None:
    """Reçoit les envois WU et les conserve avant de répondre."""
    stockage = Tampon(tampon, synchronous=synchronous.value)
    suivi = SuiviHorloge()
    try:
        with construire_serveur(
            hote, port, stockage, station_id, suivi, lire_boot_id(), relais_wu=relais_wu
        ) as serveur:
            suivi.start()
            with suppress(KeyboardInterrupt):
                serveur.serve_forever()
    finally:
        suivi.fermer()
        stockage.fermer()


@app.command()
def seed(
    config_dir: Annotated[
        Path,
        typer.Option(help="Dossier de configuration à charger.", file_okay=False, exists=True),
    ] = CONFIG_DIR,
) -> None:
    """Charge le référentiel de config/ en base (idempotent, jamais de suppression)."""
    from wsb.db import create_engine_utc
    from wsb.referentiel import load_referentiel
    from wsb.seed import SeedError
    from wsb.seed import seed as seed_referentiel

    try:
        ref = load_referentiel(config_dir)
    except ValueError as e:
        typer.echo(f"Configuration invalide : {e}", err=True)
        raise typer.Exit(1) from None

    engine = create_engine_utc()
    try:
        with engine.begin() as conn:
            bilans = seed_referentiel(conn, ref)
    except SeedError as e:
        typer.echo(f"Seed refusé, rien n'a été écrit : {e}", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()

    for table, b in bilans.items():
        typer.echo(
            f"{table:<16} +{b.inserees} inserees, ~{b.modifiees} modifiees, "
            f"-{b.desactivees} desactivees"
        )
    if all(b.vide for b in bilans.values()):
        typer.echo("Référentiel déjà à jour.")


@app.command("ingestion-server")
def ingestion_server(
    hote: Annotated[str, typer.Option("--hote")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 8000,
) -> None:
    """Sert l'ingestion station, à placer derrière Caddy pour TLS."""
    import uvicorn

    uvicorn.run(
        "wsb.ingestion:creer_app",
        factory=True,
        host=hote,
        port=port,
        access_log=False,
        proxy_headers=False,
    )
