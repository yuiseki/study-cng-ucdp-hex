"""ucdp-hex-cng: dynamic H3 hex aggregation server for UCDP GED.

Endpoints:
    GET /health
    GET /tiles/{z}/{x}/{y}.mvt
        Query parameters:
            year_min            (1989-2024, default = full coverage)
            year_max            (1989-2024, default = full coverage)
            type_of_violence    1=state-based / 2=non-state / 3=one-sided
                                (default = all three)
            resolution          override H3 resolution (1-8). Default
                                is derived from zoom.
            limit               max hexagons per tile (default 5000)

Run: `uv run python -m ucdp_hex_cng.server`
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import mercantile
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi import Path as PathParam
from fastapi.middleware.cors import CORSMiddleware

from ucdp_hex_cng.duckdb_query import (
    RESOLUTION_MAX,
    RESOLUTION_MIN,
    UCDP_CSV_PATH,
    default_resolution_for_zoom,
    get_connection,
    query_hex_aggregate,
    query_hex_in_bbox,
    stats,
)
from ucdp_hex_cng.filters import parse_bbox, parse_type_of_violence, parse_year
from ucdp_hex_cng.mvt import encode_hex_mvt

logger = logging.getLogger("ucdp-hex-cng")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"
ZOOM_MIN = 0
ZOOM_MAX = 22


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Warm up: load h3 extension + build the events table from the CSV.
    # This bounds cold start by the CSV scan (~5-10s for 463k rows)
    # instead of paying that cost on the first tile request.
    try:
        get_connection()
    except Exception:
        logger.exception("startup warmup failed")
    yield


app = FastAPI(
    title="ucdp-hex-cng",
    version="0.1.0",
    description=(
        "On-the-fly H3 hex aggregation server for UCDP GED v25.1 "
        f"(loaded from {UCDP_CSV_PATH})."
    ),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {
        "ok": True,
        "ucdp": stats(),
    }


@app.get("/tiles/{z}/{x}/{y}.mvt")
def tile(
    z: int = PathParam(..., ge=ZOOM_MIN, le=ZOOM_MAX),
    x: int = PathParam(..., ge=0),
    y: int = PathParam(..., ge=0),
    year_min: str | None = Query(None, description="UCDP coverage starts at 1989."),
    year_max: str | None = Query(None, description="UCDP coverage ends at 2024."),
    type_of_violence: str | None = Query(
        None,
        description="1=state-based, 2=non-state, 3=one-sided. Omit to keep all.",
    ),
    resolution: int | None = Query(
        None,
        ge=RESOLUTION_MIN,
        le=RESOLUTION_MAX,
        description=(
            f"H3 resolution {RESOLUTION_MIN}..{RESOLUTION_MAX}. "
            "Default is derived from tile zoom."
        ),
    ),
    limit: int = Query(5000, ge=1, le=50000),
):
    max_xy = (1 << z) - 1
    if x > max_xy or y > max_xy:
        raise HTTPException(400, f"x/y out of range for zoom {z}")

    try:
        ymin = parse_year(year_min, "year_min") if year_min is not None else None
        ymax = parse_year(year_max, "year_max") if year_max is not None else None
        tov = (
            parse_type_of_violence(type_of_violence)
            if type_of_violence is not None
            else None
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if ymin is not None and ymax is not None and ymin > ymax:
        raise HTTPException(400, f"year_min={ymin} > year_max={ymax}")

    res = resolution if resolution is not None else default_resolution_for_zoom(z)

    bounds = mercantile.bounds(x, y, z)
    bbox = (bounds.west, bounds.south, bounds.east, bounds.north)

    try:
        rows = query_hex_in_bbox(
            bbox,
            resolution=res,
            year_min=ymin,
            year_max=ymax,
            type_of_violence=tov,
        )
    except Exception as exc:
        logger.exception("DuckDB hex query failed for z=%d x=%d y=%d", z, x, y)
        raise HTTPException(502, f"upstream query failed: {exc}") from exc

    if len(rows) > limit:
        rows = rows[:limit]

    mvt_bytes = encode_hex_mvt(rows, bbox)
    logger.info(
        "tile z=%d/%d/%d res=%d hexes=%d bytes=%d",
        z, x, y, res, len(rows), len(mvt_bytes),
    )
    return Response(content=mvt_bytes, media_type=MVT_MEDIA_TYPE)


@app.get("/aggregate")
def aggregate(
    bbox: str = Query(..., description="'west,south,east,north' in EPSG:4326"),
    resolution: int = Query(
        ...,
        ge=RESOLUTION_MIN,
        le=RESOLUTION_MAX,
        description=f"H3 resolution {RESOLUTION_MIN}..{RESOLUTION_MAX}",
    ),
    year_min: str | None = Query(None),
    year_max: str | None = Query(None),
    type_of_violence: str | None = Query(None),
    limit: int = Query(50000, ge=1, le=200000),
):
    """Bbox + h3-aggregate endpoint for deck.gl-based viewers.

    Returns `{hexes: [{h3, event_count, total_deaths, civilian_deaths}, ...]}`.
    Rendering is the client's responsibility (deck.gl's H3HexagonLayer
    resolves cell ids to polygons in projection-aware fashion, which the
    sibling `/tiles/{z}/{x}/{y}.mvt` endpoint cannot do because MVT
    confines geometry to per-tile rectangles).
    """
    try:
        bb = parse_bbox(bbox)
        ymin = parse_year(year_min, "year_min") if year_min is not None else None
        ymax = parse_year(year_max, "year_max") if year_max is not None else None
        tov = (
            parse_type_of_violence(type_of_violence)
            if type_of_violence is not None
            else None
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if ymin is not None and ymax is not None and ymin > ymax:
        raise HTTPException(400, f"year_min={ymin} > year_max={ymax}")

    try:
        rows = query_hex_aggregate(
            bb,
            resolution=resolution,
            year_min=ymin,
            year_max=ymax,
            type_of_violence=tov,
        )
    except Exception as exc:
        logger.exception("DuckDB aggregate query failed")
        raise HTTPException(502, f"upstream query failed: {exc}") from exc

    if len(rows) > limit:
        rows = rows[:limit]

    return {"hexes": rows, "resolution": resolution}


if __name__ == "__main__":
    import os

    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    # Different port from siblings (buildings-cng=8006, fsq=8007).
    port = int(os.environ.get("PORT", "8008"))
    uvicorn.run(app, host=host, port=port)
