from __future__ import annotations

import pytest

from ucdp_hex_cng.duckdb_query import (
    RESOLUTION_MAX,
    RESOLUTION_MIN,
    default_resolution_for_zoom,
)
from ucdp_hex_cng.filters import parse_type_of_violence, parse_year


def test_parse_year_valid():
    assert parse_year("1989", "year_min") == 1989
    assert parse_year("2024", "year_max") == 2024


def test_parse_year_out_of_range():
    with pytest.raises(ValueError):
        parse_year("1900", "year_min")
    with pytest.raises(ValueError):
        parse_year("2100", "year_max")


def test_parse_year_non_integer():
    with pytest.raises(ValueError):
        parse_year("abc", "year_min")


def test_parse_type_of_violence_valid():
    assert parse_type_of_violence("1") == 1
    assert parse_type_of_violence("2") == 2
    assert parse_type_of_violence("3") == 3


def test_parse_type_of_violence_invalid():
    for v in ("0", "4", "abc"):
        with pytest.raises(ValueError):
            parse_type_of_violence(v)


def test_default_resolution_for_zoom_clamps():
    assert default_resolution_for_zoom(0) == RESOLUTION_MIN
    assert default_resolution_for_zoom(3) == RESOLUTION_MIN
    assert default_resolution_for_zoom(4) == 2
    assert default_resolution_for_zoom(5) == 3
    assert default_resolution_for_zoom(8) == 6
    assert default_resolution_for_zoom(15) == RESOLUTION_MAX


def test_default_resolution_for_zoom_monotonic():
    last = default_resolution_for_zoom(0)
    for z in range(1, 22):
        cur = default_resolution_for_zoom(z)
        assert cur >= last
        last = cur
