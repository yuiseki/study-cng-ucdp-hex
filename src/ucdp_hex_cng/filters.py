"""Query parameter parsing for ucdp-hex-cng."""

from __future__ import annotations

# UCDP GED v25.1 covers 1989..2024 inclusive. We accept any subset.
UCDP_YEAR_MIN = 1989
UCDP_YEAR_MAX = 2024


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    """`"west,south,east,north"` -> `(w, s, e, n)`.

    Used by `/aggregate`, where the client (deck.gl) drives the bbox
    explicitly from `map.getBounds()` rather than via the z/x/y
    placeholder substitution that the MVT endpoint relies on.
    """
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != 4:
        raise ValueError(
            f"bbox must be 'west,south,east,north', got {value!r}"
        )
    try:
        west, south, east, north = (float(p) for p in parts)
    except ValueError as exc:
        raise ValueError(f"bbox values must be numbers, got {value!r}") from exc
    if not (-180.0 <= west <= 180.0 and -180.0 <= east <= 180.0):
        raise ValueError(f"bbox longitude out of [-180, 180]: {value!r}")
    if not (-90.0 <= south <= 90.0 and -90.0 <= north <= 90.0):
        raise ValueError(f"bbox latitude out of [-90, 90]: {value!r}")
    if west >= east or south >= north:
        raise ValueError(f"bbox must satisfy west<east and south<north: {value!r}")
    return (west, south, east, north)


def parse_year(value: str, label: str) -> int:
    try:
        y = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an integer year") from exc
    if y < UCDP_YEAR_MIN or y > UCDP_YEAR_MAX:
        raise ValueError(
            f"{label}={y} outside UCDP coverage [{UCDP_YEAR_MIN}, {UCDP_YEAR_MAX}]"
        )
    return y


def parse_type_of_violence(value: str) -> int:
    """Foursquare-style narrow contract: only 1, 2, or 3 are valid.

    UCDP GED codebook:
      1 = state-based armed conflict
      2 = non-state conflict
      3 = one-sided violence
    """
    try:
        t = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("type_of_violence must be 1, 2 or 3") from exc
    if t not in (1, 2, 3):
        raise ValueError(f"type_of_violence={t} is not 1/2/3")
    return t
