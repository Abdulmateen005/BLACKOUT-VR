"""Shared test helpers.

Tests that need PostGIS run only when BLACKOUT_TEST_DB_URL is set, and only against a database
whose name ends in "_test", because they delete and recreate every project table. PowerShell:

    $env:BLACKOUT_TEST_DB_URL = "postgresql://postgres:yourpassword@localhost:5432/blackout_test"
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROJECT_TABLES = ("chunks", "bake_runs", "pois", "road_junctions", "roads", "land_areas",
                  "buildings", "landmark_overrides", "gt_street_counts", "gt_building_labels",
                  "saves", "telemetry", "categories", "play_area")
RAW_TABLES = ("osm_polygon", "osm_line", "osm_point", "osm_roads")


@pytest.fixture(scope="session")
def test_db_url():
    url = os.environ.get("BLACKOUT_TEST_DB_URL")
    if not url:
        pytest.skip("BLACKOUT_TEST_DB_URL is not set; database tests skipped")
    name = url.rsplit("/", 1)[-1].split("?")[0]
    if not name.endswith("_test"):
        pytest.fail(f"Refusing to run destructive tests on database {name!r}: its name must end in _test")
    return url


@pytest.fixture()
def empty_db(test_db_url):
    """A database with freshly created, empty project tables and the default play area."""
    from pipeline import config, init_db

    with config.transaction(test_db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP VIEW IF EXISTS building_chunks")
            for table in PROJECT_TABLES + RAW_TABLES:
                cur.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    init_db.init_db(test_db_url, config.DEFAULT_CENTER_LAT, config.DEFAULT_CENTER_LON, "test centre")
    return test_db_url
