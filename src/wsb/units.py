"""Conversion d'unités brutes vers les unités canoniques (codes de config/variables.yaml).

Module pur : ni I/O, ni arrondi (relève de l'affichage), ni validation de plage (relève du QC).
Les valeurs NaN et infinies se propagent sans exception.
"""

from collections.abc import Callable

MM_PER_IN = 25.4
MS_PER_MPH = 0.44704
# inHg conventionnel à 0 °C ≈ 3386,389 Pa (NIST SP 811) ; valeur usuelle à 10 chiffres.
HPA_PER_INHG = 33.8638866667
KELVIN_OFFSET = 273.15
KMH_PER_MS = 3.6
PA_PER_HPA = 100.0

SECTORS_16: tuple[str, ...] = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)
_SECTOR_DEG = {name: i * 22.5 for i, name in enumerate(SECTORS_16)}


def f_to_c(value: float) -> float:
    return (value - 32.0) * 5.0 / 9.0


def c_to_f(value: float) -> float:
    return value * 9.0 / 5.0 + 32.0


def k_to_c(value: float) -> float:
    return value - KELVIN_OFFSET


def c_to_k(value: float) -> float:
    return value + KELVIN_OFFSET


def inhg_to_hpa(value: float) -> float:
    return value * HPA_PER_INHG


def hpa_to_inhg(value: float) -> float:
    return value / HPA_PER_INHG


def pa_to_hpa(value: float) -> float:
    return value / PA_PER_HPA


def hpa_to_pa(value: float) -> float:
    return value * PA_PER_HPA


def mph_to_ms(value: float) -> float:
    return value * MS_PER_MPH


def ms_to_mph(value: float) -> float:
    return value / MS_PER_MPH


def kmh_to_ms(value: float) -> float:
    return value / KMH_PER_MS


def ms_to_kmh(value: float) -> float:
    return value * KMH_PER_MS


def in_to_mm(value: float) -> float:
    return value * MM_PER_IN


def mm_to_in(value: float) -> float:
    return value / MM_PER_IN


_CONVERTERS: dict[tuple[str, str], Callable[[float], float]] = {
    ("degF", "degC"): f_to_c,
    ("degC", "degF"): c_to_f,
    ("K", "degC"): k_to_c,
    ("degC", "K"): c_to_k,
    ("inHg", "hPa"): inhg_to_hpa,
    ("hPa", "inHg"): hpa_to_inhg,
    ("Pa", "hPa"): pa_to_hpa,
    ("hPa", "Pa"): hpa_to_pa,
    ("mph", "m/s"): mph_to_ms,
    ("m/s", "mph"): ms_to_mph,
    ("km/h", "m/s"): kmh_to_ms,
    ("m/s", "km/h"): ms_to_kmh,
    ("in", "mm"): in_to_mm,
    ("mm", "in"): mm_to_in,
}


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """Convertit `value` entre deux codes d'unité ; identité si les unités sont égales."""
    if from_unit == to_unit:
        return value
    try:
        converter = _CONVERTERS[(from_unit, to_unit)]
    except KeyError:
        raise ValueError(f"conversion non supportée : {from_unit!r} -> {to_unit!r}") from None
    return converter(value)


def sector16_to_deg(sector: str) -> float:
    """Secteur de rose à 16 points (insensible à la casse) vers degrés, N = 0."""
    try:
        return _SECTOR_DEG[sector.strip().upper()]
    except KeyError:
        raise ValueError(f"secteur de vent inconnu : {sector!r}") from None
