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

__all__ = [
    "FetchError",
    "ForecastPoint",
    "Location",
    "PayloadError",
    "ProviderAdapter",
    "RawPayload",
    "SecretError",
    "adapter_for",
    "make_client",
    "missing_adapters",
    "register",
]
