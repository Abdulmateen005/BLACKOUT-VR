"""Fill the hybrid tables (buildings, roads, road_junctions, land_areas, pois) from the raw
OpenStreetMap tables that osm2pgsql created (osm_polygon, osm_line, osm_point).

    python -m pipeline.load_osm

This is baker v1 of the guide (Phase 2): OSM only. Every decision is taken here, once, over the
whole area, and stored in the database: category (tier 0 overrides, tier 1 tags, else generic),
height (tag, then levels, then a prior sampled from a hash of the id), seed, road class and
width, junctions. The baker then only cuts the result into chunks.

Safe to run again: it replaces the rows that came from OSM and keeps everything else.
"""
from __future__ import annotations

import argparse

from . import config

# Number in [0, 1) from a hash of some text, so the same id always gives the same value.
HASH01 = "(('x' || substr(md5({expr}), 1, 8))::bit(32)::bigint / 4294967296.0)"

# Chunk files store centimetres. Snapping to the same 1 cm grid here, and repairing after the
# snap, means a shape that is valid in the database is still valid in the chunk file.
SNAP_VALID = "ST_MakeValid(ST_SnapToGrid(ST_MakeValid({g}), 0.01))"

# Strong evidence: tags that name what the place is. "t" is the hstore of tags.
STRONG_CATEGORY = r"""
    CASE
        WHEN t -> 'amenity' = 'hospital' OR t -> 'healthcare' = 'hospital' THEN 'hospital'
        WHEN t -> 'amenity' = 'pharmacy' OR t -> 'healthcare' = 'pharmacy'
             OR t -> 'shop' = 'chemist' THEN 'pharmacy'
        WHEN t -> 'amenity' = 'police' THEN 'police'
        WHEN t -> 'amenity' = 'fuel' THEN 'fuel'
        WHEN t -> 'amenity' = 'place_of_worship' AND t -> 'religion' = 'muslim' THEN 'mosque'
        WHEN t -> 'amenity' IN ('school', 'college', 'university', 'kindergarten') THEN 'school'
        WHEN t -> 'shop' IN ('mall', 'department_store') THEN 'mall'
        WHEN (t ? 'shop' AND t -> 'shop' NOT IN ('no', 'vacant'))
             OR t -> 'amenity' IN ('marketplace', 'restaurant', 'fast_food', 'cafe') THEN 'shop'
    END
"""

# Weaker evidence: the value of the building tag itself.
WEAK_CATEGORY = r"""
    CASE
        WHEN t -> 'building' = 'hospital' THEN 'hospital'
        WHEN t -> 'building' = 'mosque' THEN 'mosque'
        WHEN t -> 'building' IN ('school', 'university', 'college', 'kindergarten') THEN 'school'
        WHEN t -> 'building' IN ('retail', 'commercial', 'supermarket', 'kiosk', 'shop') THEN 'shop'
        WHEN t -> 'building' IN ('apartments', 'residential', 'dormitory') THEN 'apartment'
        WHEN t -> 'building' IN ('house', 'detached', 'semidetached_house', 'terrace',
                                 'bungalow', 'hut', 'cabin', 'farm') THEN 'house'
        WHEN t -> 'building' IN ('industrial', 'warehouse', 'factory', 'manufacture') THEN 'industrial'
    END
"""

AREA_CTE = """
    area AS (
        SELECT ST_Buffer(ST_SetSRID(ST_MakePoint(origin_x, origin_y), 32643),
                         baked_radius_m + %(margin)s) AS g
        FROM play_area WHERE id = 1
    )
"""

DELETE_OLD = """
    DELETE FROM pois           WHERE source = 'osm' OR id LIKE 'b/%%' OR id LIKE 'sample/%%';
    DELETE FROM road_junctions;
    DELETE FROM roads          WHERE source = 'osm' OR id LIKE 'sample/%%';
    DELETE FROM land_areas     WHERE source = 'osm' OR id LIKE 'sample/%%';
    DELETE FROM buildings      WHERE source = 'osm' OR id LIKE 'sample/%%';
"""

INSERT_BUILDINGS = r"""
    INSERT INTO buildings (id, source, source_ref, name, tags, category, tier, confidence,
                           height_m, height_src, seed, geom)
    WITH """ + AREA_CTE + r""",
    raw AS (
        SELECT p.osm_id, p.tags AS t,
               (ST_Dump(ST_CollectionExtract(""" + SNAP_VALID.format(g="p.way") + r""", 3))).geom AS g
        FROM {prefix}_polygon p, area
        WHERE p.tags ? 'building'
          AND p.tags -> 'building' NOT IN ('no', 'roof')
          AND coalesce(p.tags -> 'location', '') <> 'underground'
          AND p.way && area.g AND ST_Intersects(p.way, area.g)
    ),
    cleaned AS (
        SELECT osm_id, t, ST_SnapToGrid(g, 0.01) AS g FROM raw
    ),
    kept AS (
        SELECT osm_id, t, g,
               row_number() OVER (PARTITION BY osm_id
                                  ORDER BY ST_Area(g) DESC, ST_XMin(g), ST_YMin(g)) AS part,
               count(*) OVER (PARTITION BY osm_id) AS parts
        FROM cleaned
        WHERE GeometryType(g) = 'POLYGON' AND ST_IsValid(g) AND ST_Area(g) >= %(min_area)s
    ),
    ident AS (
        SELECT CASE WHEN osm_id >= 0 THEN 'osm/w' || osm_id ELSE 'osm/r' || (-osm_id) END
               || CASE WHEN parts > 1 THEN '/' || part ELSE '' END AS id,
               osm_id, t, g,
               """ + STRONG_CATEGORY + r""" AS strong,
               """ + WEAK_CATEGORY + r""" AS weak,
               CASE
                   WHEN t -> 'height' ~ '^\s*[0-9]+(\.[0-9]+)?\s*(m|metres|meters)?\s*$'
                       THEN substring(t -> 'height' from '[0-9]+(?:\.[0-9]+)?')::double precision
                   WHEN t -> 'height' ~ '^\s*[0-9]+(\.[0-9]+)?\s*(ft|feet|'')\s*$'
                       THEN substring(t -> 'height' from '[0-9]+(?:\.[0-9]+)?')::double precision * 0.3048
               END AS h_tag,
               CASE
                   WHEN t -> 'building:levels' ~ '^\s*[0-9]+(\.[0-9]+)?\s*$'
                       THEN trim(t -> 'building:levels')::double precision
               END AS levels
        FROM kept
    ),
    decided AS (
        SELECT i.*, coalesce(i.strong, i.weak, 'generic') AS category,
               CASE WHEN i.strong IS NOT NULL OR i.weak IS NOT NULL THEN 1 ELSE 6 END AS tier,
               CASE WHEN i.strong IS NOT NULL THEN 0.9
                    WHEN i.weak IS NOT NULL THEN 0.75 ELSE 0.2 END AS confidence
        FROM ident i
    )
    SELECT d.id, 'osm', d.osm_id::text,
           coalesce(nullif(d.t -> 'name:en', ''), d.t -> 'name', ''),
           hstore_to_jsonb(d.t),
           d.category, d.tier, d.confidence,
           round((CASE
               WHEN d.h_tag BETWEEN 2 AND 400 THEN d.h_tag
               WHEN d.levels BETWEEN 1 AND 100 THEN d.levels * 3.0 + 1.0
               ELSE c.height_min_m + (c.height_max_m - c.height_min_m)
                    * """ + HASH01.format(expr="d.id || ':height'") + r"""
           END)::numeric, 1),
           CASE WHEN d.h_tag BETWEEN 2 AND 400 THEN 'tag'
                WHEN d.levels BETWEEN 1 AND 100 THEN 'levels' ELSE 'prior' END,
           ('x' || substr(md5(d.id), 1, 8))::bit(32)::bigint,
           d.g
    FROM decided d
    JOIN categories c ON c.name = d.category
"""

# Tier 0: hand-made overrides win over everything. A prior height follows the new category.
APPLY_OVERRIDES = r"""
    UPDATE buildings b
    SET category = o.category, tier = 0, confidence = 1.0,
        name = CASE WHEN o.name <> '' THEN o.name ELSE b.name END,
        height_m = CASE WHEN b.height_src = 'prior'
                        THEN round((c.height_min_m + (c.height_max_m - c.height_min_m)
                             * """ + HASH01.format(expr="b.id || ':height'") + r""")::numeric, 1)
                        ELSE b.height_m END
    FROM landmark_overrides o
    JOIN categories c ON c.name = o.category
    WHERE b.id = o.building_id
       OR (o.building_id IS NULL AND o.geom IS NOT NULL AND ST_Contains(b.geom, o.geom))
"""

INSERT_ROADS = r"""
    INSERT INTO roads (id, source, source_ref, name, cls, width_m, lanes, oneway, geom)
    WITH """ + AREA_CTE + r""",
    raw AS (
        SELECT l.osm_id, l.tags AS t, l.tags -> 'highway' AS hw,
               ST_SnapToGrid((ST_Dump(l.way)).geom, 0.01) AS g
        FROM {prefix}_line l, area
        WHERE l.osm_id > 0 AND l.tags ? 'highway'
          AND coalesce(l.tags -> 'area', 'no') <> 'yes'
          AND l.way && area.g AND ST_Intersects(l.way, area.g)
    ),
    classed AS (
        SELECT r.*,
               CASE
                   WHEN hw IN ('motorway', 'motorway_link') THEN 'motorway'
                   WHEN hw IN ('trunk', 'trunk_link') THEN 'trunk'
                   WHEN hw IN ('primary', 'primary_link') THEN 'primary'
                   WHEN hw IN ('secondary', 'secondary_link') THEN 'secondary'
                   WHEN hw IN ('tertiary', 'tertiary_link') THEN 'tertiary'
                   WHEN hw IN ('residential', 'unclassified', 'living_street', 'road') THEN 'residential'
                   WHEN hw IN ('service', 'track') THEN 'service'
                   WHEN hw IN ('footway', 'path', 'pedestrian', 'steps', 'cycleway') THEN 'footway'
               END AS cls,
               CASE WHEN t -> 'lanes' ~ '^\s*[0-9]+\s*$' THEN trim(t -> 'lanes')::integer END AS lanes,
               row_number() OVER (PARTITION BY osm_id
                                  ORDER BY ST_XMin(g), ST_YMin(g), ST_Length(g)) AS part,
               count(*) OVER (PARTITION BY osm_id) AS parts
        FROM raw r
        WHERE GeometryType(g) = 'LINESTRING' AND ST_NPoints(g) >= 2 AND ST_Length(g) >= 0.5
    )
    SELECT 'osm/w' || osm_id || CASE WHEN parts > 1 THEN '/' || part ELSE '' END,
           'osm', osm_id::text,
           coalesce(nullif(t -> 'name:en', ''), t -> 'name', ''),
           cls,
           CASE
               WHEN lanes BETWEEN 1 AND 12 THEN lanes * 3.2
               ELSE (CASE cls WHEN 'motorway' THEN 15 WHEN 'trunk' THEN 14 WHEN 'primary' THEN 12
                              WHEN 'secondary' THEN 10 WHEN 'tertiary' THEN 8
                              WHEN 'residential' THEN 6 WHEN 'service' THEN 4 ELSE 2 END)
                    * (CASE WHEN hw LIKE '%%\_link' THEN 0.6 ELSE 1.0 END)
           END,
           CASE WHEN lanes BETWEEN 1 AND 12 THEN lanes ELSE 0 END,
           coalesce(t -> 'oneway', '') IN ('yes', 'true', '1', '-1')
               OR hw = 'motorway' OR coalesce(t -> 'junction', '') = 'roundabout',
           g
    FROM classed
    WHERE cls IS NOT NULL
"""

# A road end counts 1 and a point in the middle of a road counts 2. Three or more = junction.
INSERT_JUNCTIONS = r"""
    INSERT INTO road_junctions (id, degree, radius_m, geom)
    WITH pts AS (
        SELECT r.width_m, ST_NPoints(r.geom) AS n, (dp).path[1] AS i, (dp).geom AS g
        FROM roads r, LATERAL ST_DumpPoints(r.geom) AS dp
        WHERE r.cls <> 'footway'
    ),
    keyed AS (
        SELECT round(ST_X(g) * 100)::bigint AS xc, round(ST_Y(g) * 100)::bigint AS yc,
               width_m, CASE WHEN i = 1 OR i = n THEN 1 ELSE 2 END AS ends
        FROM pts
    )
    SELECT 'j/' || xc || '_' || yc, LEAST(sum(ends), 32767)::smallint, max(width_m) / 2.0,
           ST_SetSRID(ST_MakePoint(xc / 100.0, yc / 100.0), 32643)
    FROM keyed
    GROUP BY xc, yc
    HAVING sum(ends) >= 3
"""

INSERT_LAND = r"""
    INSERT INTO land_areas (id, source, source_ref, name, kind, geom)
    WITH """ + AREA_CTE + r""",
    polys AS (
        SELECT 'osm/' || CASE WHEN p.osm_id >= 0 THEN 'w' || p.osm_id ELSE 'r' || (-p.osm_id) END AS base,
               p.osm_id, p.tags AS t, p.way AS g
        FROM {prefix}_polygon p, area
        WHERE NOT (p.tags ? 'building') AND p.way && area.g AND ST_Intersects(p.way, area.g)
    ),
    classed AS (
        SELECT base, osm_id, t, g,
               CASE
                   WHEN t -> 'natural' = 'water' OR t ? 'water' OR t -> 'waterway' IN ('riverbank', 'dock')
                        OR t -> 'landuse' IN ('reservoir', 'basin') THEN 'water'
                   WHEN t -> 'leisure' IN ('park', 'garden', 'playground', 'pitch', 'golf_course',
                                           'recreation_ground')
                        OR t -> 'landuse' IN ('grass', 'recreation_ground', 'forest', 'meadow',
                                              'village_green', 'cemetery')
                        OR t -> 'natural' IN ('wood', 'scrub', 'grassland') THEN 'park'
                   WHEN t -> 'landuse' = 'industrial' THEN 'industrial'
                   WHEN t -> 'landuse' = 'residential' THEN 'residential'
                   WHEN t -> 'landuse' = 'commercial' THEN 'commercial'
                   WHEN t -> 'landuse' = 'retail' THEN 'retail'
               END AS kind
        FROM polys
    ),
    -- Canals, rivers and drains are mapped as lines; give them a width so they can be drawn.
    waterlines AS (
        SELECT 'osm/w' || l.osm_id || '/line' AS base, l.osm_id, l.tags AS t,
               ST_Buffer(l.way,
                         (CASE l.tags -> 'waterway' WHEN 'river' THEN 30 WHEN 'canal' THEN 12
                                                    WHEN 'drain' THEN 4 ELSE 3 END) / 2.0,
                         'endcap=flat join=round') AS g,
               'water' AS kind
        FROM {prefix}_line l, area
        WHERE l.osm_id > 0 AND l.tags -> 'waterway' IN ('river', 'canal', 'drain', 'stream')
          AND coalesce(l.tags -> 'tunnel', 'no') = 'no'
          AND l.way && area.g AND ST_Intersects(l.way, area.g)
    ),
    pieces AS (
        SELECT base, osm_id, t, kind,
               ST_SnapToGrid((ST_Dump(ST_CollectionExtract(""" + SNAP_VALID.format(g="g") + r""", 3))).geom, 0.01) AS g
        FROM (SELECT * FROM classed WHERE kind IS NOT NULL
              UNION ALL SELECT base, osm_id, t, g, kind FROM waterlines) u
    ),
    kept AS (
        SELECT base, osm_id, t, kind, g,
               row_number() OVER (PARTITION BY base
                                  ORDER BY ST_Area(g) DESC, ST_XMin(g), ST_YMin(g)) AS part,
               count(*) OVER (PARTITION BY base) AS parts
        FROM pieces
        WHERE GeometryType(g) = 'POLYGON' AND ST_IsValid(g) AND ST_Area(g) >= 20
    )
    SELECT base || CASE WHEN parts > 1 THEN '/' || part ELSE '' END, 'osm', osm_id::text,
           coalesce(nullif(t -> 'name:en', ''), t -> 'name', ''), kind, g
    FROM kept
"""

INSERT_BUILDING_POIS = """
    INSERT INTO pois (id, source, source_ref, name, category, confidence, building_id, geom)
    SELECT 'b/' || b.id, b.source, b.source_ref, b.name, b.category, b.confidence, b.id, b.centroid
    FROM buildings b
    JOIN categories c ON c.name = b.category
    WHERE c.is_key AND b.tier <= 2 AND b.enabled
"""

# Tagged place points. Skipped when the building around the point already is that category.
INSERT_POINT_POIS = r"""
    INSERT INTO pois (id, source, source_ref, name, category, confidence, building_id, geom)
    WITH """ + AREA_CTE + r""",
    pts AS (
        SELECT p.osm_id, p.tags AS t, p.way AS g
        FROM {prefix}_point p, area
        WHERE p.way && area.g AND ST_Intersects(p.way, area.g)
    ),
    classed AS (
        SELECT osm_id, t, g, """ + STRONG_CATEGORY + r""" AS category FROM pts
    )
    SELECT 'osm/n' || c.osm_id, 'osm', c.osm_id::text,
           coalesce(nullif(c.t -> 'name:en', ''), c.t -> 'name', ''),
           c.category, 0.8, b.id, c.g
    FROM classed c
    LEFT JOIN LATERAL (
        SELECT b.id, b.category FROM buildings b
        WHERE ST_Contains(b.geom, c.g) ORDER BY b.id LIMIT 1
    ) b ON true
    WHERE c.category IS NOT NULL AND b.category IS DISTINCT FROM c.category
    ON CONFLICT (id) DO NOTHING
"""


def _check_raw_tables(cur, prefix: str) -> None:
    for suffix in ("polygon", "line", "point"):
        table = f"{prefix}_{suffix}"
        cur.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s AND column_name IN ('tags', 'way', 'osm_id')",
            (table,),
        )
        if cur.fetchone()[0] != 3:
            raise SystemExit(
                f"Table {table} is missing, or has no osm_id/tags/way columns.\n"
                "Import the OSM extract first (guide appendix A1):\n"
                f"  osm2pgsql -d blackout --slim --hstore-all -E 32643 --prefix {prefix} lahore.osm.pbf"
            )
        cur.execute("SELECT Find_SRID(current_schema()::text, %s, 'way')", (table,))
        srid = cur.fetchone()[0]
        if srid != config.SRID:
            raise SystemExit(
                f"Table {table} is in EPSG:{srid}, but the project needs EPSG:{config.SRID}.\n"
                "Import again with the option  -E 32643"
            )


def load_osm(db_url: str | None = None, prefix: str = "osm", margin_m: float = 200.0) -> dict:
    """Run the import and return the row counts."""
    if not prefix.isidentifier():
        raise SystemExit(f"Invalid table prefix: {prefix!r}")
    params = {"margin": margin_m, "min_area": config.MIN_BUILDING_AREA_M2}
    counts: dict[str, int] = {}
    with config.transaction(db_url) as conn:
        config.read_play_area(conn)
        with conn.cursor() as cur:
            _check_raw_tables(cur, prefix)
            cur.execute(DELETE_OLD)
            steps = [
                ("buildings", INSERT_BUILDINGS),
                ("landmark overrides applied", APPLY_OVERRIDES),
                ("roads", INSERT_ROADS),
                ("road junctions", INSERT_JUNCTIONS),
                ("land areas", INSERT_LAND),
                ("pois from buildings", INSERT_BUILDING_POIS),
                ("pois from points", INSERT_POINT_POIS),
            ]
            for label, sql in steps:
                cur.execute(sql.format(prefix=prefix), params)
                counts[label] = cur.rowcount
            cur.execute(
                "SELECT category, count(*), round(avg(height_m)::numeric, 1) "
                "FROM buildings GROUP BY category ORDER BY count(*) DESC"
            )
            counts["_by_category"] = cur.fetchall()
            cur.execute("SELECT height_src, count(*) FROM buildings GROUP BY height_src ORDER BY 1")
            counts["_by_height_src"] = cur.fetchall()
    with config.transaction(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("ANALYZE buildings; ANALYZE roads; ANALYZE road_junctions; "
                        "ANALYZE land_areas; ANALYZE pois;")
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=None, help="database URL (default: BLACKOUT_DB_URL)")
    parser.add_argument("--prefix", default="osm", help="osm2pgsql table prefix (default: osm)")
    parser.add_argument("--margin", type=float, default=200.0,
                        help="metres loaded beyond the baked radius (default: 200)")
    args = parser.parse_args(argv)

    counts = load_osm(args.db, args.prefix, args.margin)
    for label, value in counts.items():
        if not label.startswith("_"):
            print(f"{label:>28}: {value}")
    print("\nBuildings by category (count, average height in m):")
    for category, n, avg_h in counts["_by_category"]:
        print(f"{category:>28}: {n:>7}  {avg_h}")
    print("\nBuildings by height source:")
    for src, n in counts["_by_height_src"]:
        print(f"{src:>28}: {n:>7}")
    if counts["buildings"] == 0:
        print("\nWARNING: no buildings found. Is the play-area centre inside the imported extract?")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
