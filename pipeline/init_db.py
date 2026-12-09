"""Create the tables (service/db/schema.sql) and set the play-area centre.

    python -m pipeline.init_db
    python -m pipeline.init_db --lat 31.5204 --lon 74.3587 --name "My landmark"

Safe to run again. Changing the centre moves the chunk grid, so bake again afterwards.
"""
from __future__ import annotations

import argparse
import math

from . import config


def init_db(db_url: str | None, lat: float, lon: float, name: str,
            playable_radius_m: float = config.PLAYABLE_RADIUS_M,
            baked_radius_m: float = config.BAKED_RADIUS_M,
            keep_existing: bool = False) -> dict:
    schema_sql = config.SCHEMA_FILE.read_text(encoding="utf-8")
    with config.transaction(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(schema_sql)
            cur.execute(
                """
                INSERT INTO play_area (id, name, center_lat, center_lon, origin_x, origin_y,
                                       playable_radius_m, baked_radius_m, chunk_size_m)
                SELECT 1, %(name)s, %(lat)s, %(lon)s,
                       round(ST_X(p.g)::numeric, 2), round(ST_Y(p.g)::numeric, 2),
                       %(playable)s, %(baked)s, %(chunk)s
                FROM (SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326),
                                          %(srid)s) AS g) p
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name, center_lat = EXCLUDED.center_lat,
                    center_lon = EXCLUDED.center_lon, origin_x = EXCLUDED.origin_x,
                    origin_y = EXCLUDED.origin_y,
                    playable_radius_m = EXCLUDED.playable_radius_m,
                    baked_radius_m = EXCLUDED.baked_radius_m,
                    chunk_size_m = EXCLUDED.chunk_size_m, updated_at = now()
                WHERE NOT %(keep)s
                """,
                {"name": name, "lat": lat, "lon": lon, "playable": playable_radius_m,
                 "baked": baked_radius_m, "chunk": config.CHUNK_SIZE_M, "srid": config.SRID,
                 "keep": keep_existing},
            )
        return config.read_play_area(conn)


def import_bbox(area: dict, margin_m: float = 500.0) -> tuple[float, float, float, float]:
    """Longitude/latitude box that covers the baked circle plus a margin."""
    reach = area["baked_radius_m"] + margin_m
    dlat = reach / 111_320.0
    dlon = reach / (111_320.0 * math.cos(math.radians(area["center_lat"])))
    return (area["center_lon"] - dlon, area["center_lat"] - dlat,
            area["center_lon"] + dlon, area["center_lat"] + dlat)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=None, help="database URL (default: BLACKOUT_DB_URL)")
    parser.add_argument("--lat", type=float, default=None, help="centre latitude")
    parser.add_argument("--lon", type=float, default=None, help="centre longitude")
    parser.add_argument("--name", default=None, help="name of the centre")
    parser.add_argument("--playable-radius", type=float, default=config.PLAYABLE_RADIUS_M)
    parser.add_argument("--baked-radius", type=float, default=config.BAKED_RADIUS_M)
    args = parser.parse_args(argv)

    if (args.lat is None) != (args.lon is None):
        parser.error("give both --lat and --lon, or neither")
    # Without --lat/--lon an existing centre is kept; a new database gets the default one.
    keep = args.lat is None
    area = init_db(
        args.db,
        lat=args.lat if args.lat is not None else config.DEFAULT_CENTER_LAT,
        lon=args.lon if args.lon is not None else config.DEFAULT_CENTER_LON,
        name=args.name or config.DEFAULT_CENTER_NAME,
        playable_radius_m=args.playable_radius,
        baked_radius_m=args.baked_radius,
        keep_existing=keep,
    )
    print("Tables are ready.")
    print(f"Play area: {area['name']}  lat {area['center_lat']:.5f}  lon {area['center_lon']:.5f}")
    print(f"  origin (UTM 43N): x {area['origin_x']:.2f}  y {area['origin_y']:.2f}")
    print(f"  playable radius {area['playable_radius_m']:.0f} m, baked radius "
          f"{area['baked_radius_m']:.0f} m, chunk {area['chunk_size_m']:.0f} m")
    west, south, east, north = import_bbox(area)
    print("Bounding box for the OpenStreetMap import (west,south,east,north):")
    print(f"  {west:.5f},{south:.5f},{east:.5f},{north:.5f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
