"""API de lecture (#18) : `uvicorn wsb.api:app --host 127.0.0.1 --port 8001`."""

from wsb.api.lecture import creer_app

app = creer_app()

__all__ = ["app", "creer_app"]
