"""Adaptateurs fournisseurs. Chaque module d'adaptateur est importé ici pour s'enregistrer."""

from wsb.providers.base import (
    FetchError,
    ForecastPoint,
    Location,
    PayloadError,
    ProviderAdapter,
    RawPayload,
    SecretError,
    adapter_for,
    make_client,
    missing_adapters,
    register,
)
from wsb.providers.open_meteo import OpenMeteoAdapter

__all__ = [
    "FetchError",
    "ForecastPoint",
    "Location",
    "OpenMeteoAdapter",
    "PayloadError",
    "ProviderAdapter",
    "RawPayload",
    "SecretError",
    "adapter_for",
    "make_client",
    "missing_adapters",
    "register",
]
