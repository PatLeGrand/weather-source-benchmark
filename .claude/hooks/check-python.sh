#!/usr/bin/env bash
# Le chemin édité est lu comme donnée JSON, jamais comme code shell.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}" || exit 2
if ! python3 -c 'import json,sys; p=json.load(sys.stdin).get("tool_input", {}); sys.exit(0 if str(p.get("file_path", "")).endswith(".py") else 1)'; then
    exit 0
fi
status=0
uv run ruff check . || status=2
uv run mypy || status=2
exit "$status"
