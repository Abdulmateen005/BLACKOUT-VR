"""load_osm against small hand-made raw tables shaped like the osm2pgsql output."""
import pytest

from pipeline import config, load_osm


def _run(db, sql, params=None):
    with config.transaction(db) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else None


def _square(x, y, w=10.0, h=10.0):
    return (f"POLYGON(({x} {y}, {x + w} {y}, {x + w} {y + h}, {x} {y + h}, {x} {y}))")


@pytest.fixture()
def raw_db(empty_db):
    """Raw tables with a few features placed in metres relative to the play-area centre."""
    _run(empty_db, """
        CREATE TABLE osm_polygon (osm_id bigint, tags hstore, way geometry(Geometry, 32643));
        CREATE TABLE osm_line    (osm_id bigint, tags hstore, way geometry(LineString, 32643));
        CREATE TABLE osm_point   (osm_id bigint, tags hstore, way geometry(Point, 32643));
    """)

    def add(table, osm_id, tags, wkt):
        _run(empty_db, f"""
            INSERT INTO {table} (osm_id, tags, way)
            SELECT %s, %s::hstore, ST_Translate(ST_GeomFromText(%s, 32643), origin_x, origin_y)
            FROM play_area""", (osm_id, tags, wkt))

    add("osm_polygon", 1, '"building"=>"yes", "amenity"=>"hospital", "building:levels"=>"4", "name"=>"City Hospital"', _square(0, 0, 40, 30))
    add("osm_polygon", 2, '"building"=>"house", "height"=>"7.5 m"', _square(100, 0))
    add("osm_polygon", 3, '"building"=>"yes"', _square(200, 0))
    add("osm_polygon", 4, '"building"=>"yes", "shop"=>"chemist", "height"=>"20 ft", "name"=>"Local", "name:en"=>"Care Pharmacy"', _square(300, 0))
    add("osm_polygon", 5, '"building"=>"yes"', _square(400, 0, 1.0, 1.0))               # too small
    add("osm_polygon", 6, '"building"=>"yes"', _square(9000, 0))                        # outside the area
    add("osm_polygon", 7, '"building"=>"yes"', "POLYGON((500 0, 510 10, 510 0, 500 10, 500 0))")   # bow-tie
    add("osm_polygon", -8, '"building"=>"apartments"', _square(600, 0))                 # relation, part 1
    add("osm_polygon", -8, '"building"=>"apartments"', _square(600, 50, 20, 20))        # relation, part 2
    add("osm_polygon", 9, '"building"=>"yes", "amenity"=>"place_of_worship", "religion"=>"muslim"', _square(700, 0))
    add("osm_polygon", 10, '"building"=>"yes"', _square(800, 0))                        # gets an override
    add("osm_polygon", 11, '"building"=>"roof"', _square(900, 0))                       # canopy: skipped
    add("osm_polygon", 20, '"leisure"=>"park", "name"=>"Bagh"', _square(0, 100, 80, 60))
    add("osm_polygon", 21, '"natural"=>"water"', _square(100, 100, 30, 30))
    add("osm_polygon", 22, '"landuse"=>"residential"', _square(-500, -500, 1000, 1000))
    add("osm_polygon", 23, '"amenity"=>"parking"', _square(200, 100))                   # not a land kind

    add("osm_line", 30, '"highway"=>"primary", "lanes"=>"4", "name"=>"Mall Road"', "LINESTRING(-100 -20, 0 -20, 100 -20)")
    add("osm_line", 31, '"highway"=>"residential"', "LINESTRING(0 -20, 0 -120)")        # T-junction at 0,-20
    add("osm_line", 32, '"highway"=>"secondary_link", "oneway"=>"yes"', "LINESTRING(100 -20, 150 -60)")   # only 2 ends meet
    add("osm_line", 33, '"highway"=>"footway"', "LINESTRING(0 -20, 30 -50)")
    add("osm_line", 34, '"highway"=>"proposed"', "LINESTRING(0 -200, 50 -200)")
    add("osm_line", -35, '"highway"=>"primary", "route"=>"bus"', "LINESTRING(-100 -20, 100 -20)")   # route relation
    add("osm_line", 36, '"waterway"=>"canal"', "LINESTRING(-200 300, 200 300)")

    add("osm_point", 40, '"amenity"=>"pharmacy", "name"=>"Corner Pharmacy"', "POINT(205 5)")      # inside building 3
    add("osm_point", 41, '"amenity"=>"hospital"', "POINT(10 10)")                                 # inside the hospital
    add("osm_point", 42, '"amenity"=>"police"', "POINT(-300 -300)")
    add("osm_point", 43, '"amenity"=>"bench"', "POINT(1 1)")

    _run(empty_db, """
        INSERT INTO landmark_overrides (geom, name, category)
        SELECT ST_SetSRID(ST_MakePoint(origin_x + 805, origin_y + 5), 32643), 'Police HQ', 'police' FROM play_area""")
    return empty_db


def test_buildings_get_category_height_and_seed(raw_db):
    counts = load_osm.load_osm(raw_db)
    rows = {r[0]: r[1:] for r in _run(raw_db, """
        SELECT id, name, category, tier, confidence::float8, height_m::float8, height_src, seed,
               round(ST_Area(geom)::numeric, 1)::float8 FROM buildings""")}
    assert set(rows) == {"osm/w1", "osm/w2", "osm/w3", "osm/w4", "osm/r8/1", "osm/r8/2", "osm/w9", "osm/w10",
                         "osm/w7/1", "osm/w7/2"}
    assert counts["buildings"] == 10 and counts["landmark overrides applied"] == 1

    assert rows["osm/w1"][:6] == ("City Hospital", "hospital", 1, pytest.approx(0.9), 13.0, "levels")
    assert rows["osm/w2"][1:6] == ("house", 1, pytest.approx(0.75), 7.5, "tag")
    assert rows["osm/w4"][:2] == ("Care Pharmacy", "pharmacy")
    assert rows["osm/w4"][4:6] == (pytest.approx(6.1, abs=0.05), "tag")      # 20 ft
    assert rows["osm/w9"][1] == "mosque"
    assert rows["osm/r8/1"][1] == "apartment" and rows["osm/r8/1"][7] == 400.0   # larger part first
    assert rows["osm/r8/2"][7] == 100.0

    name, category, tier, confidence, height, height_src, seed, _ = rows["osm/w3"]
    assert (category, tier, height_src) == ("generic", 6, "prior")
    assert confidence == pytest.approx(0.2) and 4.0 <= height <= 9.0 and 0 <= seed <= 4294967295

    # Tier 0: the override point lies inside building 10. The prior height follows the new category.
    assert rows["osm/w10"][:4] == ("Police HQ", "police", 0, pytest.approx(1.0))
    assert 5.0 <= rows["osm/w10"][4] <= 10.0

    # The bow-tie was repaired into two valid triangles.
    assert rows["osm/w7/1"][7] == rows["osm/w7/2"][7] == 25.0
    assert _run(raw_db, "SELECT count(*) FROM buildings WHERE NOT ST_IsValid(geom)") == [(0,)]


def test_running_again_gives_the_same_rows(raw_db):
    load_osm.load_osm(raw_db)
    snapshot = "SELECT md5(string_agg(b::text, '|' ORDER BY id)) FROM {} b"
    before = [_run(raw_db, snapshot.format(t)) for t in ("buildings", "roads", "road_junctions", "land_areas", "pois")]
    load_osm.load_osm(raw_db)
    after = [_run(raw_db, snapshot.format(t)) for t in ("buildings", "roads", "road_junctions", "land_areas", "pois")]
    assert before == after


def test_roads_classes_widths_and_junctions(raw_db):
    load_osm.load_osm(raw_db)
    roads = {r[0]: r[1:] for r in _run(raw_db, "SELECT id, cls, width_m::float8, lanes, oneway, name FROM roads")}
    assert set(roads) == {"osm/w30", "osm/w31", "osm/w32", "osm/w33"}
    assert roads["osm/w30"] == ("primary", pytest.approx(12.8), 4, False, "Mall Road")   # 4 lanes x 3.2 m
    assert roads["osm/w31"] == ("residential", 6.0, 0, False, "")
    assert roads["osm/w32"] == ("secondary", 6.0, 0, True, "")                           # link: 10 m x 0.6
    assert roads["osm/w33"][:2] == ("footway", 2.0)

    junctions = _run(raw_db, """
        SELECT round((ST_X(j.geom) - p.origin_x)::numeric, 2)::float8, round((ST_Y(j.geom) - p.origin_y)::numeric, 2)::float8,
               j.degree, j.radius_m::float8 FROM road_junctions j, play_area p""")
    assert junctions == [(0.0, -20.0, 3, pytest.approx(6.4))]    # disc of the largest half-width


def test_land_and_points_of_interest(raw_db):
    load_osm.load_osm(raw_db)
    land = {r[0]: r[1:] for r in _run(raw_db, "SELECT id, kind, name, round(ST_Area(geom))::float8 FROM land_areas")}
    assert land == {
        "osm/w20": ("park", "Bagh", 4800.0),
        "osm/w21": ("water", "", 900.0),
        "osm/w22": ("residential", "", 1000000.0),
        "osm/w36/line": ("water", "", 4800.0),        # 400 m canal x 12 m
    }
    pois = {r[0]: r[1:] for r in _run(raw_db, "SELECT id, category, confidence::float8, building_id, name FROM pois")}
    assert set(pois) == {"b/osm/w1", "b/osm/w4", "b/osm/w9", "b/osm/w10", "osm/n40", "osm/n42"}
    assert pois["b/osm/w10"][:2] == ("police", pytest.approx(1.0))
    assert pois["osm/n40"] == ("pharmacy", pytest.approx(0.8), "osm/w3", "Corner Pharmacy")
    assert pois["osm/n42"][2] is None                # a place point that is not inside a building
    assert "osm/n41" not in pois                     # same category as the building around it


def test_missing_raw_tables_give_a_clear_message(empty_db):
    with pytest.raises(SystemExit) as error:
        load_osm.load_osm(empty_db)
    assert "osm2pgsql" in str(error.value)
