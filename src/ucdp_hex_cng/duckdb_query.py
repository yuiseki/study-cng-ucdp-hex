"""DuckDB H3-aggregation layer over the UCDP GED CSV.

The UCDP GED is a single ~250 MB CSV with 463k rows (1989-2024 global
fatal events of organized violence). At startup we load only the columns
we need into an in-memory DuckDB table; from there every tile request
is a single GROUP BY h3_cell over a bbox-filtered subset, with the
hex resolution derived from the requested zoom (or overridden via query
param).

This is the `study-cng-*` pattern's pure "compute push-down" variant:
the heavy work (per-event hex assignment + group + sum) happens in
DuckDB next to the CSV; the response is a handful of hex polygons with
small numeric properties. Frontends can stack this with other hex MVT
sources via MapLibre's `feature-state`, so we deliberately do **not**
join with population or any other dataset on the server.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import duckdb

logger = logging.getLogger("ucdp-hex-cng")

# Path is overridable so local dev can scp a copy of the CSV next to
# the repo, while the deployed container keeps the canonical z-t path.
UCDP_CSV_PATH = os.environ.get(
    "UCDP_CSV_PATH",
    "/data/www/html/static/ucdp/GEDEvent_v25_1.csv",
)

# Reasonable defaults for hex resolution given a tile zoom. Empirical:
# below z=3 there's barely any UCDP hexagons to draw at any resolution;
# above z=12 res 9 (~174 m hex) gives city-block detail without runaway
# per-viewport feature counts.
RESOLUTION_MIN = 1
RESOLUTION_MAX = 9


def default_resolution_for_zoom(z: int) -> int:
    return max(RESOLUTION_MIN, min(RESOLUTION_MAX, z - 2))


_conn: duckdb.DuckDBPyConnection | None = None
_conn_lock = threading.Lock()
_query_lock = threading.Lock()
_loaded = False


def get_connection() -> duckdb.DuckDBPyConnection:
    """Lazy-init a process-wide DuckDB connection with h3 loaded + events table built."""
    global _conn, _loaded
    if _conn is not None and _loaded:
        return _conn
    with _conn_lock:
        if _conn is None:
            con = duckdb.connect()
            con.execute("INSTALL h3 FROM community; LOAD h3;")
            _conn = con
        if not _loaded:
            _build_events_table(_conn)
            _loaded = True
    return _conn


def _build_events_table(con: duckdb.DuckDBPyConnection) -> None:
    """Read the UCDP CSV once into an in-memory table.

    We project to only the columns the server actually exposes; that
    keeps the table around 30-40 MB instead of the 250 MB the raw CSV
    is, and lets DuckDB hold it comfortably in RAM under Knative's
    container memory limit.
    """
    if not os.path.exists(UCDP_CSV_PATH):
        raise FileNotFoundError(
            f"UCDP_CSV_PATH not found: {UCDP_CSV_PATH!r}. "
            f"Set UCDP_CSV_PATH or scp the GED v25.1 CSV into place."
        )
    t0 = time.time()
    con.execute(
        f"""
        CREATE TABLE events AS
        SELECT
            id,
            year::INTEGER                AS year,
            type_of_violence::INTEGER    AS type_of_violence,
            latitude::DOUBLE             AS latitude,
            longitude::DOUBLE            AS longitude,
            best::INTEGER                AS best_deaths,
            deaths_civilians::INTEGER    AS civilian_deaths,
            country
        FROM read_csv('{UCDP_CSV_PATH}', header=true, sample_size=-1)
        WHERE latitude IS NOT NULL AND longitude IS NOT NULL
        """
    )
    n = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    logger.info("UCDP events table loaded: %d rows in %.1fs", n, time.time() - t0)


def query_hex_in_bbox(
    bbox: tuple[float, float, float, float],
    resolution: int,
    year_min: int | None = None,
    year_max: int | None = None,
    type_of_violence: int | None = None,
) -> list[dict]:
    """Aggregate UCDP events into H3 hexagons inside `bbox`.

    `bbox` is `(west, south, east, north)` in EPSG:4326.
    `type_of_violence` is 1 (state-based) / 2 (non-state) / 3 (one-sided);
    None keeps all three.

    Returns a list of `{h3_cell, hex_wkt, event_count, total_deaths,
    civilian_deaths}` rows. Cell ids are returned as hex strings (16
    chars) since MVT property ints don't reach uint64.
    """
    con = get_connection()
    west, south, east, north = bbox
    params: list = [resolution, west, east, south, north]
    cond = ""
    if year_min is not None:
        cond += " AND year >= ?"
        params.append(year_min)
    if year_max is not None:
        cond += " AND year <= ?"
        params.append(year_max)
    if type_of_violence is not None:
        cond += " AND type_of_violence = ?"
        params.append(type_of_violence)

    sql = f"""
      WITH cells AS (
        SELECT
          h3_latlng_to_cell(latitude, longitude, ?) AS cell,
          best_deaths,
          civilian_deaths
        FROM events
        WHERE longitude BETWEEN ? AND ?
          AND latitude  BETWEEN ? AND ?
          {cond}
      )
      SELECT
        format('{{:x}}', cell)                AS h3_cell_hex,
        h3_cell_to_boundary_wkt(cell)         AS hex_wkt,
        COUNT(*)                              AS event_count,
        COALESCE(SUM(best_deaths), 0)         AS total_deaths,
        COALESCE(SUM(civilian_deaths), 0)     AS civilian_deaths
      FROM cells
      GROUP BY cell
    """
    with _query_lock:
        rows = con.execute(sql, params).fetchall()
    cols = ("h3_cell_hex", "hex_wkt", "event_count", "total_deaths", "civilian_deaths")
    logger.info(
        "duckdb hex query: rows=%d bbox=%s res=%d year=[%s,%s] type=%s",
        len(rows), bbox, resolution, year_min, year_max, type_of_violence,
    )
    return [dict(zip(cols, r, strict=True)) for r in rows]


def query_hex_aggregate(
    bbox: tuple[float, float, float, float],
    resolution: int,
    year_min: int | None = None,
    year_max: int | None = None,
    type_of_violence: int | None = None,
) -> list[dict]:
    """Like `query_hex_in_bbox` but returns h3 cell ids only (no WKT).

    deck.gl's H3HexagonLayer takes the cell id directly and resolves
    the polygon on the client. Skipping `h3_cell_to_boundary_wkt` here
    saves ~30% of the query cost, and avoids shipping ~12 polygon
    vertices per hex over the wire.
    """
    con = get_connection()
    west, south, east, north = bbox
    params: list = [resolution, west, east, south, north]
    cond = ""
    if year_min is not None:
        cond += " AND year >= ?"
        params.append(year_min)
    if year_max is not None:
        cond += " AND year <= ?"
        params.append(year_max)
    if type_of_violence is not None:
        cond += " AND type_of_violence = ?"
        params.append(type_of_violence)

    sql = f"""
      WITH cells AS (
        SELECT
          h3_latlng_to_cell(latitude, longitude, ?) AS cell,
          best_deaths,
          civilian_deaths
        FROM events
        WHERE longitude BETWEEN ? AND ?
          AND latitude  BETWEEN ? AND ?
          {cond}
      )
      SELECT
        format('{{:x}}', cell)                AS h3,
        COUNT(*)                              AS event_count,
        COALESCE(SUM(best_deaths), 0)         AS total_deaths,
        COALESCE(SUM(civilian_deaths), 0)     AS civilian_deaths
      FROM cells
      GROUP BY cell
    """
    with _query_lock:
        rows = con.execute(sql, params).fetchall()
    cols = ("h3", "event_count", "total_deaths", "civilian_deaths")
    logger.info(
        "duckdb aggregate: rows=%d bbox=%s res=%d year=[%s,%s] type=%s",
        len(rows), bbox, resolution, year_min, year_max, type_of_violence,
    )
    return [dict(zip(cols, r, strict=True)) for r in rows]


def stats() -> dict:
    """Lightweight runtime stats for /health."""
    con = get_connection()
    n = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    yr_min, yr_max = con.execute("SELECT MIN(year), MAX(year) FROM events").fetchone()
    return {
        "csv_path": UCDP_CSV_PATH,
        "events": n,
        "year_min": yr_min,
        "year_max": yr_max,
    }
