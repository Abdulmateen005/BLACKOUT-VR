"""Fill the hybrid tables with a small made-up town around the play-area centre.

    python -m pipeline.seed_sample

Use it to test the baker, the service and Unity before the real OSM import works. The town is
about 900 m across and always comes out the same. It refuses to run when real map data is
already loaded, so it can never mix with it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random

from . import config

SPACING = 90.0
XS = [-390.0 + SPACING * i for i in range(10)]   # north-south streets
YS = [-430.0 + SPACING * j for j in range(10)]   # east-west streets
EXTENT = 470.0

MAIN_Y = 20.0        # primary road, west to east
MAIN_X = -30.0       # secondary road, south to north
TERTIARY_X = 240.0
TERTIARY_Y = -250.0
CANAL = (188.0, 202.0)   # x range of the canal

WIDTHS = {"motorway": 15, "trunk": 14, "primary": 12, "secondary": 10, "tertiary": 8,
          "residential": 6, "service": 4, "footway": 2}

# (block column, block row) -> what stands there instead of houses.
PARK_BLOCK = (4, 4)
INDUSTRIAL_BLOCK = (0, 0)
LANDMARKS = {
    (3, 5): ("hospital", "Sample General Hospital"),
    (5, 5): ("mall", "Sample Mall"),
    (3, 4): ("police", "Sample Police Station"),
    (5, 4): ("school", "Sample High School"),
    (4, 6): ("mosque", "Sample Jamia Masjid"),
    (2, 5): ("pharmacy", "Sample Pharmacy"),
    (6, 5): ("fuel", "Sample Fuel Station"),
}
APARTMENT_BLOCKS = {(2, 3), (7, 3), (2, 6)}
SHOP_ROWS = {4, 5}   # blocks along the primary road get shops on the road side


def _seed(text: str) -> int:
    return int(hashlib.md5(text.encode()).hexdigest()[:8], 16)


def _rect(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _wkt_polygon(rings: list[list[tuple[float, float]]], ox: float, oy: float) -> str:
    parts = []
    for ring in rings:
        pts = ring + [ring[0]]
        parts.append("(" + ", ".join(f"{ox + x:.2f} {oy + y:.2f}" for x, y in pts) + ")")
    return "POLYGON(" + ", ".join(parts) + ")"


def _wkt_line(pts: list[tuple[float, float]], ox: float, oy: float) -> str:
    return "LINESTRING(" + ", ".join(f"{ox + x:.2f} {oy + y:.2f}" for x, y in pts) + ")"


def _road_class_x(x: float) -> str:
    return "secondary" if x == MAIN_X else "tertiary" if x == TERTIARY_X else "residential"


def _road_class_y(y: float) -> str:
    return "primary" if y == MAIN_Y else "tertiary" if y == TERTIARY_Y else "residential"


def build_town() -> dict:
    """Return the town as plain Python data in local metres (centre = 0, 0)."""
    rng = random.Random(20261208)
    buildings: list[dict] = []
    roads: list[dict] = []
    land: list[dict] = []

    # Streets are stored block by block, so every crossing is a shared point (a junction).
    for x in XS:
        cls = _road_class_x(x)
        roads.append({"cls": cls, "name": f"Street X{int(x)}",
                      "pts": [(x, -EXTENT)] + [(x, y) for y in YS] + [(x, EXTENT)]})
    for y in YS:
        cls = _road_class_y(y)
        pts = [(-EXTENT, y)] + [(x, y) for x in XS] + [(EXTENT, y)]
        if cls == "primary":
            # A gentle bend east of the last street, to exercise mitred joins.
            pts = pts[:-1] + [(440.0, y + 6.0), (EXTENT, y + 18.0)]
        roads.append({"cls": cls, "name": f"Street Y{int(y)}", "pts": pts})

    # Canal: a long thin water polygon that crosses many chunks.
    land.append({"kind": "water", "name": "Sample Canal",
                 "rings": [_rect(CANAL[0], -EXTENT, CANAL[1], EXTENT)]})

    def add_building(rings, category, name="", height=None, tier=1, confidence=0.9):
        buildings.append({"rings": rings, "category": category, "name": name,
                          "height": height, "tier": tier, "confidence": confidence})

    for bi in range(len(XS) - 1):
        for bj in range(len(YS) - 1):
            # Inner rectangle of the block, behind the road edges and a small setback.
            x0 = XS[bi] + WIDTHS[_road_class_x(XS[bi])] / 2 + 3
            x1 = XS[bi + 1] - WIDTHS[_road_class_x(XS[bi + 1])] / 2 - 3
            y0 = YS[bj] + WIDTHS[_road_class_y(YS[bj])] / 2 + 3
            y1 = YS[bj + 1] - WIDTHS[_road_class_y(YS[bj + 1])] / 2 - 3
            if x0 < CANAL[1] + 4 and x1 > CANAL[0] - 4:
                x1 = CANAL[0] - 6   # keep clear of the canal; the east bank stays empty
            block = (bi, bj)
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2

            if block == PARK_BLOCK:
                land.append({"kind": "park", "name": "Sample Park", "rings": [
                    _rect(x0, y0, x1, y1),
                    list(reversed(_rect(cx - 8, cy - 6, cx + 8, cy + 6)))]})   # pond-shaped hole
                land.append({"kind": "water", "name": "Sample Pond",
                             "rings": [_rect(cx - 8, cy - 6, cx + 8, cy + 6)]})
                roads.append({"cls": "footway", "name": "",
                              "pts": [(XS[bi], YS[bj]), (cx - 16, cy - 4), (cx - 4, cy + 16),
                                      (XS[bi + 1], YS[bj + 1])]})
                continue
            if block == INDUSTRIAL_BLOCK:
                land.append({"kind": "industrial", "name": "Sample Industrial Estate",
                             "rings": [_rect(x0, y0, x1, y1)]})
                add_building([_rect(x0 + 4, y0 + 4, x0 + 44, y0 + 30)], "industrial", tier=1, confidence=0.75)
                add_building([_rect(x0 + 4, y0 + 38, x0 + 34, y1 - 4)], "industrial", tier=1, confidence=0.75)
                add_building([_rect(x0 + 50, y0 + 6, x1 - 4, y0 + 56)], "industrial", tier=1, confidence=0.75)
                continue
            if block in LANDMARKS:
                category, name = LANDMARKS[block]
                if category == "hospital":   # block with a courtyard (a hole)
                    add_building([_rect(cx - 26, cy - 20, cx + 26, cy + 20),
                                  list(reversed(_rect(cx - 12, cy - 8, cx + 12, cy + 8)))],
                                 category, name, height=18.0)
                elif category == "mall":
                    add_building([_rect(x0 + 4, y0 + 6, x1 - 4, y1 - 14)], category, name, height=22.0)
                elif category == "school":   # U shape
                    add_building([[(cx - 28, cy - 22), (cx + 28, cy - 22), (cx + 28, cy + 22),
                                   (cx + 14, cy + 22), (cx + 14, cy - 8), (cx - 14, cy - 8),
                                   (cx - 14, cy + 22), (cx - 28, cy + 22)]], category, name, height=9.0)
                elif category == "mosque":   # octagon
                    r, k = 14.0, 14.0 * 0.4142
                    add_building([[(cx - k, cy - r), (cx + k, cy - r), (cx + r, cy - k), (cx + r, cy + k),
                                   (cx + k, cy + r), (cx - k, cy + r), (cx - r, cy + k), (cx - r, cy - k)]],
                                 category, name, height=12.0)
                elif category == "police":
                    add_building([_rect(cx - 14, cy - 10, cx + 14, cy + 10)], category, name, height=8.0)
                elif category == "pharmacy":
                    add_building([_rect(cx - 5, y0 + 2, cx + 5, y0 + 14)], category, name, height=5.0)
                else:   # fuel
                    add_building([_rect(cx - 8, y0 + 4, cx + 8, y0 + 12)], category, name, height=5.0)
                continue
            if block in APARTMENT_BLOCKS:
                add_building([_rect(x0 + 2, y0 + 2, x0 + 22, y1 - 2)], "apartment", tier=1, confidence=0.75)
                add_building([_rect(x1 - 22, y0 + 2, x1 - 2, y1 - 2)], "apartment", tier=1, confidence=0.75)
                add_building([[(x0 + 28, y0 + 2), (x1 - 28, y0 + 2), (x1 - 28, y0 + 20),
                               (cx, y0 + 20), (cx, y0 + 34), (x0 + 28, y0 + 34)]],   # L shape
                             "apartment", tier=1, confidence=0.75)
                continue

            # Ordinary block: a row of plots along the south side and one along the north side.
            if x1 - x0 < 20:
                continue
            depth = min(16.0, (y1 - y0) / 2 - 2)
            for side in ("south", "north"):
                x = x0
                while x + 6 <= x1:
                    w = min(rng.uniform(7.0, 12.0), x1 - x)
                    d = rng.uniform(depth * 0.7, depth)
                    on_main = (side == "south" and YS[bj] == MAIN_Y) or (side == "north" and YS[bj + 1] == MAIN_Y)
                    if on_main and bj in SHOP_ROWS:
                        category, tier, conf = "shop", 1, 0.9
                    else:
                        roll = rng.random()
                        category, tier, conf = ("house", 1, 0.75) if roll < 0.55 else ("generic", 6, 0.2)
                    rect = _rect(x, y0, x + w - 1.0, y0 + d) if side == "south" else _rect(x, y1 - d, x + w - 1.0, y1)
                    add_building([rect], category, tier=tier, confidence=conf)
                    x += w
    return {"buildings": buildings, "roads": roads, "land": land}


def seed_sample(db_url: str | None = None) -> dict:
    town = build_town()
    with config.transaction(db_url) as conn:
        area = config.read_play_area(conn)
        ox, oy = area["origin_x"], area["origin_y"]
        with conn.cursor() as cur:
            cur.execute(
                "SELECT (SELECT count(*) FROM buildings WHERE id NOT LIKE 'sample/%%') + "
                "(SELECT count(*) FROM roads WHERE id NOT LIKE 'sample/%%')")
            if cur.fetchone()[0] > 0:
                raise SystemExit(
                    "Real map data is already loaded in this database, so the sample town was "
                    "not added.\nUse a separate database for the sample, for example blackout_sample.")
            cur.execute("""
                DELETE FROM pois; DELETE FROM road_junctions; DELETE FROM roads;
                DELETE FROM land_areas; DELETE FROM buildings;
            """)
            cur.execute("SELECT name, height_min_m, height_max_m FROM categories")
            priors = {name: (lo, hi) for name, lo, hi in cur.fetchall()}

            for n, b in enumerate(town["buildings"], start=1):
                bid = f"sample/b{n:04d}"
                seed = _seed(bid)
                if b["height"] is not None:
                    height, src = b["height"], "tag"
                else:
                    lo, hi = priors[b["category"]]
                    height = round(lo + (hi - lo) * (_seed(bid + ":height") / 4294967296.0), 1)
                    src = "prior"
                cur.execute(
                    "INSERT INTO buildings (id, source, source_ref, name, tags, category, tier, "
                    "confidence, height_m, height_src, seed, geom) VALUES "
                    "(%s, 'generated', '', %s, %s, %s, %s, %s, %s, %s, %s, ST_GeomFromText(%s, 32643))",
                    (bid, b["name"], json.dumps({"sample": "yes"}), b["category"], b["tier"],
                     b["confidence"], height, src, seed, _wkt_polygon(b["rings"], ox, oy)))

            for n, r in enumerate(town["roads"], start=1):
                cur.execute(
                    "INSERT INTO roads (id, source, name, cls, width_m, lanes, oneway, geom) VALUES "
                    "(%s, 'sample', %s, %s, %s, 0, false, ST_GeomFromText(%s, 32643))",
                    (f"sample/r{n:03d}", r["name"], r["cls"], WIDTHS[r["cls"]], _wkt_line(r["pts"], ox, oy)))

            for n, a in enumerate(town["land"], start=1):
                cur.execute(
                    "INSERT INTO land_areas (id, source, name, kind, geom) VALUES "
                    "(%s, 'sample', %s, %s, ST_GeomFromText(%s, 32643))",
                    (f"sample/l{n:03d}", a["name"], a["kind"], _wkt_polygon(a["rings"], ox, oy)))

            # Junctions and points of interest use the same SQL as the real import.
            from .load_osm import INSERT_BUILDING_POIS, INSERT_JUNCTIONS
            cur.execute(INSERT_JUNCTIONS)
            junctions = cur.rowcount
            cur.execute(INSERT_BUILDING_POIS)
            pois = cur.rowcount
            cur.execute("ANALYZE buildings; ANALYZE roads; ANALYZE road_junctions; "
                        "ANALYZE land_areas; ANALYZE pois;")
    return {"buildings": len(town["buildings"]), "roads": len(town["roads"]),
            "land areas": len(town["land"]), "road junctions": junctions, "pois": pois}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=None, help="database URL (default: BLACKOUT_DB_URL)")
    args = parser.parse_args(argv)
    for label, value in seed_sample(args.db).items():
        print(f"{label:>16}: {value}")
    print("Next:  python -m pipeline.bake --version 0 --radius 400")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
