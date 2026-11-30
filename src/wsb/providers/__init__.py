"""Adaptateurs fournisseurs. Chaque module d'adaptateur est importé ici pour s'enregistrer."""

from wsb.providers import weatherapi as weatherapi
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
from wsb.providers.geomet import GeoMetAdapter
from wsb.providers.open_meteo import OpenMeteoAdapter
from wsb.providers.openweathermap import OpenWeatherMapAdapter

__all__ = [
    "FetchError",
    "ForecastPoint",
    "GeoMetAdapter",
    "Location",
    "OpenMeteoAdapter",
    "OpenWeatherMapAdapter",
    "PayloadError",
    "ProviderAdapter",
    "RawPayload",
    "SecretError",
    "adapter_for",
    "make_client",
    "missing_adapters",
    "register",
]
