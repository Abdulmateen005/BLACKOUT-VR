"""Settings shared by the pipeline and the service.

Every value can be overridden with an environment variable, for example in PowerShell:

    $env:BLACKOUT_DB_URL = "postgresql://postgres:yourpassword@localhost:5432/blackout"
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = REPO_ROOT / "service" / "db" / "schema.sql"

SRID = 32643  # UTM zone 43N: covers Lahore, 1 unit = 1 metre
CHUNK_SIZE_M = 256.0
PLAYABLE_RADIUS_M = 2000.0
BAKED_RADIUS_M = 2500.0

# Provisional play-area centre (central Lahore). Phase 0 of the guide asks the team to choose
# the real centre; change it with:  python -m pipeline.init_db --lat ... --lon ... --name ...
DEFAULT_CENTER_LAT = 31.5204
DEFAULT_CENTER_LON = 74.3587
DEFAULT_CENTER_NAME = "Lahore centre (provisional)"

# Buildings: simplify tolerance of the far-away (LOD2) outline, and the smallest footprint kept.
LOD2_TOLERANCE_M = 2.0
MIN_BUILDING_AREA_M2 = 4.0

# Land kinds written into chunk files. The other kinds stay in the database for the classifier.
BAKED_LAND_KINDS = ("industrial", "park", "water")
MIN_LAND_PIECE_AREA_M2 = 1.0

DEFAULT_DB_URL = "postgresql://postgres:postgres@localhost:5432/blackout"


@dataclass(frozen=True)
class Settings:
    db_url: str
    baked_dir: Path


def load_settings() -> Settings:
    baked = os.environ.get("BLACKOUT_BAKED_DIR")
    return Settings(
        db_url=os.environ.get("BLACKOUT_DB_URL", DEFAULT_DB_URL),
        baked_dir=Path(baked) if baked else REPO_ROOT / "data" / "baked",
    )


def connect(db_url: str | None = None):
    """Open a database connection. The caller commits and closes it."""
    import psycopg2

    url = db_url or load_settings().db_url
    try:
        return psycopg2.connect(url, connect_timeout=10)
    except psycopg2.OperationalError as exc:
        raise SystemExit(
            "Could not connect to the database.\n"
            f"  URL: {_hide_password(url)}\n"
            f"  Reason: {str(exc).strip()}\n"
            "Set BLACKOUT_DB_URL to postgresql://USER:PASSWORD@localhost:5432/blackout "
            "and check that PostgreSQL is running."
        ) from exc


@contextmanager
def transaction(db_url: str | None = None):
    """Connection that commits on success and rolls back on any error."""
    conn = connect(db_url)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def read_play_area(conn) -> dict:
    """Return the single play_area row as a dict, or stop with a clear message."""
    import psycopg2

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name, center_lat, center_lon, origin_x, origin_y, "
                "playable_radius_m, baked_radius_m, chunk_size_m FROM play_area WHERE id = 1"
            )
            row = cur.fetchone()
    except psycopg2.errors.UndefinedTable:
        conn.rollback()
        row = None
    if row is None:
        raise SystemExit("The play area is not set. Run first:  python -m pipeline.init_db")
    keys = ("name", "center_lat", "center_lon", "origin_x", "origin_y",
            "playable_radius_m", "baked_radius_m", "chunk_size_m")
    return dict(zip(keys, row))


def _hide_password(url: str) -> str:
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, host = rest.rsplit("@", 1)
    user = creds.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"
