# Build the image for the ucdp-hex-cng Knative ksvc.
#
# DuckDB downloads the `h3` community extension on first use, so we
# don't bake it into the image. It lands in /root/.duckdb on first
# /tiles request; subsequent calls hit the cached extension binary.
#
# The UCDP GED v25.1 CSV (~250 MB) IS baked into the image. Knative
# Serving disallows hostPath / arbitrary volume mounts in its default
# feature set, so taking the data with us in the image is the simplest
# way to deploy a self-contained ksvc. UCDP is released roughly once
# per year, so re-baking the image at release time is acceptable.

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# libgeos is required by shapely / mapbox-vector-tile at runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgeos-c1v5 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/
RUN uv sync --frozen --no-dev

# The CSV must be present in the build context at data/GEDEvent_v25_1.csv.
# README explains how to populate it (scp from z-t).
COPY data/GEDEvent_v25_1.csv /app/data/GEDEvent_v25_1.csv

ENV HOST=0.0.0.0 \
    PORT=8080 \
    UCDP_CSV_PATH=/app/data/GEDEvent_v25_1.csv

EXPOSE 8080

CMD ["uv", "run", "--no-dev", "python", "-m", "ucdp_hex_cng.server"]
