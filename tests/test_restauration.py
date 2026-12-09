"""Test de restauration des sauvegardes (#213) : règle de vérification et commandes CLI."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wsb import alertes
from wsb.cli import app
from wsb.restauration import (
    PRINCIPALES,
    lire_comptes,
    verifier,
    verifier_age_instantane,
    verifier_fichiers_bruts,
)

runner = CliRunner()


def base(n: int = 100) -> dict[str, int]:
    return {t: n for t in PRINCIPALES} | {"public.job_runs": 7}


def test_lire_comptes() -> None:
    assert lire_comptes("public.stations 3\n\npublic.pairs 0\n") == {
        "public.stations": 3,
        "public.pairs": 0,
    }


@pytest.mark.parametrize("texte", ["public.stations", "public.stations x", "a 1 2"])
def test_lire_comptes_invalide(texte: str) -> None:
    with pytest.raises(ValueError):
        lire_comptes(texte)


def test_ok() -> None:
    assert verifier(base(95), base(100), "abc", "abc") == []


@pytest.mark.parametrize("restauree", ["", "  ", "def"])
def test_revision_differente_ou_vide(restauree: str) -> None:
    assert len(verifier(base(), base(), restauree, "abc")) == 1


def test_table_manquante() -> None:
    restaurees = base()
    del restaurees["public.job_runs"]
    assert verifier(restaurees, base(), "a", "a") == [
        "public.job_runs : table absente de la restauration"
    ]


def test_ecart_au_dela_de_la_tolerance() -> None:
    restaurees = base() | {"public.observations": 94}
    ecarts = verifier(restaurees, base(), "a", "a")
    assert len(ecarts) == 1 and "public.observations" in ecarts[0]


def test_tolerance_symetrique_et_frontiere_exacte() -> None:
    assert verifier(base(95), base(), "a", "a") == []
    plafonnees = {"public.raw_payloads": 100, "public.selections": 100}
    assert verifier(base(105) | plafonnees, base(), "a", "a") == []
    assert verifier(base(94), base(), "a", "a") != []
    assert verifier(base(106) | plafonnees, base(), "a", "a") != []


def test_vivante_non_vide_restauree_vide() -> None:
    ecarts = verifier(base() | {"public.pairs": 0}, base(), "a", "a")
    assert len(ecarts) == 1 and "vide" in ecarts[0]


def test_vivante_vide_restauree_vide_ok() -> None:
    assert verifier(base(0), base(0), "a", "a") == []


@pytest.mark.parametrize("table", ["public.raw_payloads", "public.selections"])
def test_ajout_seul_plus_de_lignes_restaurees(table: str) -> None:
    ecarts = verifier(base() | {table: 101}, base(), "a", "a")
    assert len(ecarts) == 1 and "ajout seul" in ecarts[0]


def test_lire_comptes_doublon() -> None:
    with pytest.raises(ValueError, match="double"):
        lire_comptes("public.stations 3\npublic.stations 4\n")


def test_principales_existent_dans_le_schema() -> None:
    from wsb.schema import metadata

    assert {t.removeprefix("public.") for t in PRINCIPALES} <= set(metadata.tables)


def test_ajout_seul_restauree_inferieure_au_dela_de_la_tolerance() -> None:
    ecarts = verifier(base() | {"public.raw_payloads": 94}, base(), "a", "a")
    assert len(ecarts) == 1 and "public.raw_payloads" in ecarts[0]


def test_principale_absente_des_deux_est_ignoree() -> None:
    """Principale absente des deux côtés : non vérifiée (le schéma relève de la révision)."""
    restaurees, vivantes = base(), base()
    del restaurees["public.pairs"], vivantes["public.pairs"]
    assert verifier(restaurees, vivantes, "a", "a") == []


def test_cli_tolerance(tmp_path: Path) -> None:
    args = fichiers(tmp_path, base(50), base())
    commun = ["--revision-restauree", "a", "--revision-vivante", "a"]
    assert runner.invoke(app, ["restauration-verifier", *args, *commun]).exit_code == 1
    large = ["--tolerance", "0.5"]
    assert runner.invoke(app, ["restauration-verifier", *args, *commun, *large]).exit_code == 0


def test_table_non_principale_ignoree() -> None:
    assert verifier(base() | {"public.job_runs": 0}, base(), "a", "a") == []


def fichiers(tmp_path: Path, restaurees: dict[str, int], vivantes: dict[str, int]) -> list[str]:
    r, v = tmp_path / "r.txt", tmp_path / "v.txt"
    r.write_text("".join(f"{k} {n}\n" for k, n in restaurees.items()))
    v.write_text("".join(f"{k} {n}\n" for k, n in vivantes.items()))
    return ["--restaurees", str(r), "--vivantes", str(v)]


def test_cli_verifier_ok(tmp_path: Path) -> None:
    args = fichiers(tmp_path, base(), base())
    result = runner.invoke(
        app,
        ["restauration-verifier", *args, "--revision-restauree", "a", "--revision-vivante", "a"],
    )
    assert result.exit_code == 0 and "OK" in result.output


def test_cli_verifier_ecart(tmp_path: Path) -> None:
    args = fichiers(tmp_path, base(50), base())
    result = runner.invoke(
        app,
        ["restauration-verifier", *args, "--revision-restauree", "a", "--revision-vivante", "a"],
    )
    assert result.exit_code == 1 and "ECART" in result.output


def test_cli_verifier_fichier_absent(tmp_path: Path) -> None:
    args = ["--restaurees", str(tmp_path / "x"), "--vivantes", str(tmp_path / "y")]
    result = runner.invoke(
        app,
        ["restauration-verifier", *args, "--revision-restauree", "a", "--revision-vivante", "a"],
    )
    assert result.exit_code == 1


def test_cli_alerte_envoie(monkeypatch: pytest.MonkeyPatch) -> None:
    envoyes: list[list[str]] = []
    monkeypatch.setattr(alertes, "envoi_discord", lambda: envoyes.append)
    result = runner.invoke(app, ["restauration-alerte", "table manquante"])
    assert result.exit_code == 0
    assert envoyes == [["Test de restauration des sauvegardes en échec : table manquante"]]


def test_cli_alerte_webhook_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(alertes.WEBHOOK_ENV, raising=False)
    result = runner.invoke(app, ["restauration-alerte", "x"])
    assert result.exit_code == 1


def test_cli_alerte_echec_sans_fuite_de_l_url(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://discord.example/api/webhooks/1/jeton-fictif"

    def echec() -> alertes.Envoi:
        def envoyer(_: list[str]) -> None:
            raise RuntimeError("Discord a répondu 500")

        return envoyer

    monkeypatch.setenv(alertes.WEBHOOK_ENV, url)
    monkeypatch.setattr(alertes, "envoi_discord", echec)
    result = runner.invoke(app, ["restauration-alerte", "x"])
    assert result.exit_code == 1 and "jeton-fictif" not in result.output


def test_fichiers_bruts_ok_et_frontieres() -> None:
    assert verifier_fichiers_bruts(100, 100) == []
    assert verifier_fichiers_bruts(95, 100) == []
    assert verifier_fichiers_bruts(0, 0) == []
    assert verifier_fichiers_bruts(50, 100, tolerance=0.5) == []


def test_fichiers_bruts_ecarts() -> None:
    assert len(verifier_fichiers_bruts(101, 100)) == 1
    assert len(verifier_fichiers_bruts(1, 0)) == 1
    assert len(verifier_fichiers_bruts(94, 100)) == 1
    assert len(verifier_fichiers_bruts(0, 100)) == 1


@pytest.mark.parametrize(
    ("restaures", "vivants", "tol"), [(-1, 10, 0.05), (10, -1, 0.05), (10, 10, -0.1)]
)
def test_fichiers_bruts_parametres_invalides(restaures: int, vivants: int, tol: float) -> None:
    with pytest.raises(ValueError):
        verifier_fichiers_bruts(restaures, vivants, tolerance=tol)


def test_age_instantane_ok_et_frontiere() -> None:
    ref = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    assert (
        verifier_age_instantane(
            json.dumps([{"time": "2026-12-09T03:00:12.123456789Z"}]), maintenant=ref
        )
        == []
    )
    assert (
        verifier_age_instantane(json.dumps([{"time": "2026-12-08T06:00:00+00:00"}]), maintenant=ref)
        == []
    )
    # Fuseau non-UTC converti en UTC : 07:00-05:00 = 12:00Z (0 h d'âge)
    assert (
        verifier_age_instantane(json.dumps([{"time": "2026-12-09T07:00:00-05:00"}]), maintenant=ref)
        == []
    )


def test_age_instantane_trop_ancien_ou_futur() -> None:
    ref = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    trop_vieux = (ref - timedelta(hours=30, minutes=1)).isoformat()
    ecarts = verifier_age_instantane(json.dumps([{"time": trop_vieux}]), maintenant=ref)
    assert len(ecarts) == 1 and "trop ancien" in ecarts[0]

    futur = (ref + timedelta(minutes=5)).isoformat()
    ecarts_futur = verifier_age_instantane(json.dumps([{"time": futur}]), maintenant=ref)
    assert len(ecarts_futur) == 1 and "futur" in ecarts_futur[0]


@pytest.mark.parametrize(
    "texte",
    [
        "pas du json",
        "[]",
        "{}",
        "[{}]",
        '[{"time": 123}]',
        '[{"time": "2026-12-09T03:00:00"}]',
        '[{"time": "invalide"}]',
    ],
)
def test_age_instantane_json_invalide(texte: str) -> None:
    with pytest.raises(ValueError):
        verifier_age_instantane(texte)


def test_cli_verifier_avec_fichiers_bruts(tmp_path: Path) -> None:
    args = fichiers(tmp_path, base(), base())
    commun = ["--revision-restauree", "a", "--revision-vivante", "a"]
    ok = runner.invoke(
        app,
        [
            "restauration-verifier",
            *args,
            *commun,
            "--fichiers-restaures",
            "95",
            "--fichiers-vivants",
            "100",
        ],
    )
    assert ok.exit_code == 0
    echec = runner.invoke(
        app,
        [
            "restauration-verifier",
            *args,
            *commun,
            "--fichiers-restaures",
            "94",
            "--fichiers-vivants",
            "100",
        ],
    )
    assert echec.exit_code == 1 and "archive brute" in echec.output
    incomplet = runner.invoke(
        app,
        ["restauration-verifier", *args, *commun, "--fichiers-restaures", "95"],
    )
    assert incomplet.exit_code != 0


def test_cli_instantane(tmp_path: Path) -> None:
    f = tmp_path / "snap.json"
    recent = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    f.write_text(json.dumps([{"time": recent}]), encoding="utf-8")
    assert runner.invoke(app, ["restauration-instantane", str(f)]).exit_code == 0

    ancien = (datetime.now(UTC) - timedelta(hours=35)).strftime("%Y-%m-%dT%H:%M:%SZ")
    f.write_text(json.dumps([{"time": ancien}]), encoding="utf-8")
    res = runner.invoke(app, ["restauration-instantane", str(f)])
    assert res.exit_code == 1 and "trop ancien" in res.output

    assert (
        runner.invoke(app, ["restauration-instantane", str(tmp_path / "absent.json")]).exit_code
        == 1
    )
