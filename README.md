# weather-source-benchmark
[![CI](https://github.com/PatLeGrand/weather-source-benchmark/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/PatLeGrand/weather-source-benchmark/actions/workflows/ci.yml)

Trouver, pour chaque zone et chaque variable météo, **la source de prévision la plus fiable** — en la comparant à des mesures réelles de nos stations, pas à sa réputation.

**État :** développement du MVP en cours : ingestion station et fournisseurs, archive,
normalisation, QC et appariement présents dans le dépôt. La sortie MVP (30 jours
consécutifs à > 98 % de complétude) reste à démontrer.

Quatre fournisseurs : **Open-Meteo (multi-modèles), OpenWeatherMap, WeatherAPI et
Environnement Canada**. Le **Pi collecte la station seulement** ; le **VPS héberge
PostgreSQL, la collecte des prévisions, le pipeline et l’API prévue**.
Architecture v1.0 documentée ; validation humaine des deux membres restante.

📄 [Architecture en une page](docs/architecture.md) · 🌦️ [Station météo et collecte](docs/station.md) · 🤝 [Contribuer](CONTRIBUTING.md)

## Démarrer en local
1. Installer [uv](https://docs.astral.sh/uv/), puis `uv sync`.
2. Exporter `DATABASE_URL` pour les migrations (exemple dans `.env.example`).
3. `uv run pytest`.
4. Autres commandes : `make lint|format|typecheck|migrate|seed`, ou sans make : `uv run ruff check .`, `uv run ruff format .`, `uv run mypy`, `uv run alembic upgrade head`.
5. Sans installer uv : `make up` puis `make app-test` ([Docker](CONTRIBUTING.md#environnement-docker)).
