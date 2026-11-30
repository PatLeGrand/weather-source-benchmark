.PHONY: test lint format typecheck migrate seed up down app-test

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

seed:
	uv run wsb seed

up:
	docker compose up -d db

down:
	docker compose down

app-test:
	docker compose run --rm app uv run pytest
