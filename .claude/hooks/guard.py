"""Garde locale des outils Claude : archive brute et fichiers de secrets."""

import json
import os
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2]).resolve()


def protected(value: str, *, ancestors: bool = False) -> bool:
    """Résoudre également les chemins relatifs, les liens et les traversées."""
    path = Path(value).expanduser()
    path = (ROOT / path).resolve() if not path.is_absolute() else path.resolve()
    raw = ROOT / "data/raw"
    return (
        path == raw
        or (ancestors and path in raw.parents)
        or raw in path.parents
        or path.name == ".env"
        or (path.name.startswith(".env.") and path.name != ".env.example")
        or path.suffix in {".key", ".pem"}
        or any(part == "secrets" or part.startswith("secrets.") for part in path.parts)
    )


def main() -> None:
    event = json.load(sys.stdin)
    name = event.get("tool_name", "")
    params = event.get("tool_input", {})
    blocked = False
    if name in {"Write", "Edit", "MultiEdit", "NotebookEdit"}:
        blocked = protected(
            params.get("file_path", params.get("notebook_path", "")), ancestors=True
        )
    elif name == "Bash":
        command = params.get("command", "")
        # Le shell est un langage : refuser les références sensibles, même en lecture,
        # plutôt que prétendre distinguer toutes les redirections et sous-commandes.
        tokens = shlex.split(command, comments=True)
        blocked = any(protected(token) for token in tokens)
        # Ne pas résoudre un chemin avec un cwd ou une expansion inconnus.
        blocked = blocked or bool(re.search(r"(?:^|[;&|()\n])\s*(?:cd|pushd|popd)\b|[$`]", command))
        if re.search(r"\b(rm|rmdir|mv|rsync|chmod|chown)\b|-(?:delete|exec|execdir)\b", command):
            blocked = blocked or bool(re.search(r"[*?\[\]{}]", command))
            blocked = blocked or any(
                protected(token, ancestors=True) for token in tokens if not token.startswith("-")
            )
        blocked = blocked or bool(
            re.search(
                r"data[/\\]+raw|\.env(?!\.example\b)\b|secrets(?:\.|[/\\])|\.(?:key|pem)\b", command
            )
        )
    if blocked:
        print(
            "Protection : archive brute ou fichier de secrets ; opération refusée.",
            file=sys.stderr,
        )
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError) as exc:
        print(f"Entrée du hook invalide : {exc}", file=sys.stderr)
        sys.exit(2)
