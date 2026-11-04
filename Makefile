.PHONY: test lint format typecheck migrate

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .

typecheck:
	uv run mypy

migrate:
	uv run alembic upgrade head
