import math
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from wsb import units
from wsb.units import (
    SECTORS_16,
    convert,
    f_to_c,
    in_to_mm,
    inhg_to_hpa,
    k_to_c,
    kmh_to_ms,
    mph_to_ms,
    pa_to_hpa,
    sector16_to_deg,
)

finite = st.floats(min_value=-1000.0, max_value=1000.0, allow_nan=False, allow_infinity=False)

PAIRS: list[tuple[str, str, Callable[[float], float], Callable[[float], float]]] = [
    ("degF", "degC", units.f_to_c, units.c_to_f),
    ("K", "degC", units.k_to_c, units.c_to_k),
    ("inHg", "hPa", units.inhg_to_hpa, units.hpa_to_inhg),
    ("Pa", "hPa", units.pa_to_hpa, units.hpa_to_pa),
    ("mph", "m/s", units.mph_to_ms, units.ms_to_mph),
    ("km/h", "m/s", units.kmh_to_ms, units.ms_to_kmh),
    ("in", "mm", units.in_to_mm, units.mm_to_in),
]


def test_reference_values() -> None:
    assert f_to_c(32) == 0
    assert f_to_c(212) == pytest.approx(100)
    assert f_to_c(-40) == pytest.approx(-40)
    assert k_to_c(273.15) == pytest.approx(0)
    assert inhg_to_hpa(1) == pytest.approx(33.8638866667, rel=1e-12)
    assert inhg_to_hpa(29.92) == pytest.approx(1013.2, abs=0.05)
    assert pa_to_hpa(101325) == pytest.approx(1013.25)
    assert pa_to_hpa(100) == 1
    assert in_to_mm(1) == pytest.approx(25.4)
    assert mph_to_ms(10) == pytest.approx(4.4704)
    assert kmh_to_ms(36) == pytest.approx(10)


@pytest.mark.parametrize(
    ("sector", "deg"), [("N", 0), ("NNE", 22.5), ("E", 90), ("SSW", 202.5), ("NNW", 337.5)]
)
def test_sector_reference(sector: str, deg: float) -> None:
    assert sector16_to_deg(sector) == deg


@pytest.mark.parametrize(
    ("sector", "deg"),
    [
        ("N", 0.0),
        ("NNE", 22.5),
        ("NE", 45.0),
        ("ENE", 67.5),
        ("E", 90.0),
        ("ESE", 112.5),
        ("SE", 135.0),
        ("SSE", 157.5),
        ("S", 180.0),
        ("SSW", 202.5),
        ("SW", 225.0),
        ("WSW", 247.5),
        ("W", 270.0),
        ("WNW", 292.5),
        ("NW", 315.0),
        ("NNW", 337.5),
    ],
)
def test_sector_all_16(sector: str, deg: float) -> None:
    assert sector16_to_deg(sector) == deg
    assert sector16_to_deg(sector.lower()) == deg


def test_sector_case_and_spaces() -> None:
    assert sector16_to_deg("nne") == 22.5
    assert sector16_to_deg(" ssw ") == 202.5
    assert len(SECTORS_16) == 16


def test_unknown_sector() -> None:
    with pytest.raises(ValueError, match="secteur"):
        sector16_to_deg("XYZ")


def test_unknown_pair() -> None:
    with pytest.raises(ValueError, match="non supportée"):
        convert(1.0, "mph", "degC")


@pytest.mark.parametrize("unit", ["degC", "hPa", "m/s", "mm", "deg", "percent"])
def test_identity(unit: str) -> None:
    assert convert(12.5, unit, unit) == 12.5


@pytest.mark.parametrize(("src", "dst", "fwd"), [p[:3] for p in PAIRS])
def test_convert_dispatch(src: str, dst: str, fwd: Callable[[float], float]) -> None:
    assert convert(3.0, src, dst) == fwd(3.0)


@pytest.mark.parametrize(("src", "dst", "fwd", "inv"), PAIRS)
@given(x=finite)
def test_roundtrip(
    src: str, dst: str, fwd: Callable[[float], float], inv: Callable[[float], float], x: float
) -> None:
    assert inv(fwd(x)) == pytest.approx(x, abs=1e-9)
    assert convert(convert(x, src, dst), dst, src) == pytest.approx(x, abs=1e-9)


@pytest.mark.parametrize(("src", "dst", "fwd", "inv"), PAIRS)
@given(a=finite, b=finite)
def test_strictly_monotonic(
    src: str,
    dst: str,
    fwd: Callable[[float], float],
    inv: Callable[[float], float],
    a: float,
    b: float,
) -> None:
    # Quasi-égales exclues : l'arrondi flottant peut les égaliser après conversion.
    if a < b and not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9):
        assert fwd(a) < fwd(b)
        assert inv(a) < inv(b)


@pytest.mark.parametrize(("src", "dst", "fwd", "inv"), PAIRS)
def test_nan_inf_propagate(
    src: str, dst: str, fwd: Callable[[float], float], inv: Callable[[float], float]
) -> None:
    assert math.isnan(convert(math.nan, src, dst))
    assert convert(math.inf, src, dst) == math.inf
    assert convert(-math.inf, src, dst) == -math.inf
