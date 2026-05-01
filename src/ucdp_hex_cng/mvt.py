"""Encode hex aggregation rows to Mapbox Vector Tile bytes."""

from __future__ import annotations

import logging

import mapbox_vector_tile
from shapely.geometry import mapping
from shapely.wkt import loads as wkt_loads

logger = logging.getLogger("ucdp-hex-cng")

LAYER_NAME = "ucdp_hex"
EXTENT = 4096


def encode_hex_mvt(
    rows: list[dict],
    tile_bounds: tuple[float, float, float, float],
) -> bytes:
    """Encode the rows from `query_hex_in_bbox` into MVT bytes.

    Cell IDs are passed through as hex strings so frontends can use
    them directly as `feature-state` keys when joining against another
    hex MVT source (e.g. a future kontur-hex-cng).
    """
    features = []
    for row in rows:
        wkt = row.get("hex_wkt")
        if not wkt:
            continue
        try:
            geom = wkt_loads(wkt)
        except Exception:
            logger.warning("skip unparseable WKT for cell=%s", row.get("h3_cell_hex"))
            continue
        features.append(
            {
                "geometry": mapping(geom),
                "properties": {
                    "h3_cell": row.get("h3_cell_hex"),
                    "event_count": int(row.get("event_count") or 0),
                    "total_deaths": int(row.get("total_deaths") or 0),
                    "civilian_deaths": int(row.get("civilian_deaths") or 0),
                },
            }
        )

    return mapbox_vector_tile.encode(
        [{"name": LAYER_NAME, "features": features}],
        quantize_bounds=tile_bounds,
        extents=EXTENT,
    )
