"""The baker against a real PostGIS database, using the made-up sample town."""
import pytest

from pipeline import bake, chunkio, config, manifest, seed_sample

RADIUS = 400.0
SIZE = 256.0


@pytest.fixture()
def sample_db(empty_db):
    seed_sample.seed_sample(empty_db)
    return empty_db


def _bake(db, out, **kwargs):
    kwargs.setdefault("baker_version", 0)
    kwargs.setdefault("radius_m", RADIUS)
    kwargs.setdefault("workers", 1)
    return bake.bake(db_url=db, baked_dir=out, quiet=True, **kwargs)


def _chunks(out, version=0):
    folder = manifest.version_dir(out, version)
    doc = manifest.read_manifest(folder)
    return doc, {(c["cx"], c["cy"]): chunkio.read_chunk(folder / c["file"]) for c in doc["chunks"]}


def _query(db, sql, params=None):
    with config.transaction(db) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def _ring_area(flat):
    xs, ys = flat[0::2], flat[1::2]
    n = len(xs)
    return sum(xs[i] * ys[(i + 1) % n] - xs[(i + 1) % n] * ys[i] for i in range(n)) / 2.0


def _line_length(flat):
    pts = list(zip(flat[0::2], flat[1::2]))
    return sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(pts, pts[1:]))


def test_bake_writes_every_chunk_and_a_verified_manifest(sample_db, tmp_path):
    summary = _bake(sample_db, tmp_path)
    assert summary["ok"] and summary["failed"] == 0
    assert summary["chunks"] == summary["baked"] == 16
    doc, chunks = _chunks(tmp_path)
    assert doc["baker_version"] == 0 and doc["chunk_count"] == 16
    assert doc["play_area"]["baked_radius_m"] == RADIUS
    assert sorted(chunks) == chunkio.chunks_in_radius(RADIUS)
    assert manifest.verify(manifest.version_dir(tmp_path, 0)) == []
    for (cx, cy), chunk in chunks.items():
        header = chunk["header"]
        assert (header["cx"], header["cy"], header["chunk_size"]) == (cx, cy, SIZE)
        assert header["n_buildings"] == len(chunk["buildings"])
        assert header["n_roads"] == len(chunk["roads"])
    rows = _query(sample_db, "SELECT count(*), sum(n_buildings) FROM chunks WHERE baker_version = 0")
    assert rows[0] == (16, summary["buildings"])
    assert _query(sample_db, "SELECT status, chunks_total FROM bake_runs WHERE baker_version = 0") == [("complete", 16)]


def test_second_run_skips_everything_and_changes_nothing(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    folder = manifest.version_dir(tmp_path, 0)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    summary = _bake(sample_db, tmp_path)
    assert (summary["baked"], summary["skipped"]) == (0, 16)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_a_deleted_file_is_baked_again(sample_db, tmp_path):
    """Resume after a crash: only the chunk whose file is missing is written."""
    _bake(sample_db, tmp_path)
    victim = manifest.version_dir(tmp_path, 0) / "c_0_0.json.gz"
    original = victim.read_bytes()
    victim.unlink()
    summary = _bake(sample_db, tmp_path)
    assert (summary["baked"], summary["skipped"]) == (1, 15)
    assert victim.read_bytes() == original


def test_changing_one_building_rebakes_only_its_chunk(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    (bid, cx, cy), = _query(sample_db, "SELECT id, cx, cy FROM building_chunks ORDER BY id LIMIT 1")
    _query_none = _query(sample_db, "UPDATE buildings SET height_m = 33.3, height_src = 'tag' WHERE id = %s RETURNING id", (bid,))
    assert _query_none == [(bid,)]
    summary = _bake(sample_db, tmp_path)
    assert (summary["baked"], summary["skipped"]) == (1, 15)
    _, chunks = _chunks(tmp_path)
    building = [b for b in chunks[(cx, cy)]["buildings"] if b["id"] == bid][0]
    assert building["height_m"] == 33.3 and building["height_src"] == "tag"


def test_every_building_is_in_exactly_one_chunk_the_one_with_its_centroid(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    _, chunks = _chunks(tmp_path)
    expected = {bid: (cx, cy) for bid, cx, cy in _query(sample_db, "SELECT id, cx, cy FROM building_chunks")}
    seen = {}
    for coord, chunk in chunks.items():
        for b in chunk["buildings"]:
            assert b["id"] not in seen, f"{b['id']} baked twice"
            seen[b["id"]] = coord
    assert seen == expected and len(seen) > 300


def test_building_records_follow_the_guide(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    _, chunks = _chunks(tmp_path)
    categories = {name for (name,) in _query(sample_db, "SELECT name FROM categories")}
    with_hole = 0
    for chunk in chunks.values():
        for b in chunk["buildings"]:
            assert set(b) == {"id", "name", "category", "tier", "confidence", "source", "height_m",
                              "height_src", "seed", "rings", "lod2"}
            assert b["category"] in categories
            assert b["height_src"] in ("tag", "levels", "prior", "smoothed")
            assert 0 <= b["seed"] <= 4294967295 and 0 <= b["confidence"] <= 1 and b["height_m"] > 0
            assert _ring_area(b["rings"][0]["p"]) > 0, "outer ring must be counter-clockwise"
            assert _ring_area(b["lod2"]) > 0 and len(b["lod2"]) <= len(b["rings"][0]["p"])
            for hole in b["rings"][1:]:
                with_hole += 1
                assert _ring_area(hole["p"]) < 0, "holes must be clockwise"
            ring = b["rings"][0]["p"]
            assert ring[:2] != ring[-2:], "rings are stored open (first point not repeated)"
    assert with_hole == 1   # the hospital courtyard


def test_roads_are_cut_exactly_at_chunk_borders(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    _, chunks = _chunks(tmp_path)
    total = 0.0
    for chunk in chunks.values():
        for road in chunk["roads"]:
            assert all(-0.011 <= v <= SIZE + 0.011 for v in road["pts"]), road["id"]
            assert road["width"] > 0 and len(road["pts"]) >= 4
            total += _line_length(road["pts"])
    (db_total,), = _query(sample_db, """
        SELECT sum(ST_Length(ST_Intersection(r.geom, ST_MakeEnvelope(p.origin_x - 512, p.origin_y - 512,
               p.origin_x + 512, p.origin_y + 512, 32643)))) FROM roads r, play_area p""")
    assert abs(total - db_total) < 0.002 * db_total


def _border_ends(chunks):
    """World position of every road end that lies on a chunk border, per road."""
    ends = {}
    for (cx, cy), chunk in chunks.items():
        for road in chunk["roads"]:
            pts = list(zip(road["pts"][0::2], road["pts"][1::2]))
            for x, y in (pts[0], pts[-1]):
                if x in (0.0, SIZE) or y in (0.0, SIZE):
                    world = (round(cx * SIZE + x, 2), round(cy * SIZE + y, 2))
                    ends.setdefault((road["id"].split("#")[0], world), set()).add((cx, cy))
    return ends


def test_road_pieces_meet_at_the_same_point_on_both_sides_of_a_border(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    _, chunks = _chunks(tmp_path)
    ends = _border_ends(chunks)
    assert ends
    inside = 0
    for (road, (x, y)), owners in ends.items():
        neighbours = {(int((x + dx) // SIZE), int((y + dy) // SIZE)) for dx in (-1, 1) for dy in (-1, 1)}
        if neighbours <= set(chunks):          # the road continues into chunks that were baked
            inside += 1
            assert len(owners) >= 2, (road, x, y, owners)
    assert inside > 20


def test_land_is_cut_without_losing_area(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    _, chunks = _chunks(tmp_path)
    total = {}
    for chunk in chunks.values():
        for piece in chunk["land"]:
            area = _ring_area(piece["rings"][0]["p"]) + sum(_ring_area(h["p"]) for h in piece["rings"][1:])
            assert area > 0
            assert all(-0.011 <= v <= SIZE + 0.011 for ring in piece["rings"] for v in ring["p"])
            total[piece["kind"]] = total.get(piece["kind"], 0.0) + area
    expected = dict(_query(sample_db, "SELECT kind, sum(ST_Area(geom)) FROM land_areas GROUP BY kind"))
    assert set(total) == {"park", "water", "industrial"}
    for kind, area in total.items():
        assert abs(area - expected[kind]) < 0.002 * expected[kind], kind


def test_junctions_and_pois_are_inside_their_chunk(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    _, chunks = _chunks(tmp_path)
    junctions = sum(len(c["junctions"]) for c in chunks.values())
    pois = [p for c in chunks.values() for p in c["pois"]]
    for chunk in chunks.values():
        for item in chunk["junctions"] + chunk["pois"]:
            assert 0 <= item["x"] <= SIZE and 0 <= item["y"] <= SIZE
    assert junctions == _query(sample_db, "SELECT count(*) FROM road_junctions")[0][0] == 100
    assert {p["category"] for p in pois} >= {"hospital", "pharmacy", "police", "mall", "school", "mosque", "fuel"}


def test_baking_order_and_parallel_workers_do_not_change_the_files(sample_db, tmp_path):
    """Guide Phase 3 step 7: bake in two different orders; the files must be identical."""
    _bake(sample_db, tmp_path / "a", order="sorted", workers=1)
    _bake(sample_db, tmp_path / "b", order="random", workers=3, force=True)
    _bake(sample_db, tmp_path / "c", order="reverse", workers=2, force=True)
    a = {p.name: p.read_bytes() for p in manifest.version_dir(tmp_path / "a", 0).iterdir()}
    for other in ("b", "c"):
        assert {p.name: p.read_bytes() for p in manifest.version_dir(tmp_path / other, 0).iterdir()} == a
    assert len(a) == 17


def test_a_source_can_be_switched_off(sample_db, tmp_path):
    summary = _bake(sample_db, tmp_path, baker_version=5, exclude_sources=("generated",))
    assert summary["ok"] and summary["buildings"] == 0 and summary["roads"] > 0


def test_a_smaller_bake_removes_stale_chunks(sample_db, tmp_path):
    _bake(sample_db, tmp_path)
    summary = _bake(sample_db, tmp_path, radius_m=100.0)
    folder = manifest.version_dir(tmp_path, 0)
    assert summary["chunks"] == 4
    assert sorted(p.name for p in folder.glob("c_*")) == sorted(
        chunkio.chunk_filename(cx, cy) for cx, cy in [(-1, -1), (-1, 0), (0, -1), (0, 0)])
    assert _query(sample_db, "SELECT count(*) FROM chunks WHERE baker_version = 0") == [(4,)]


def test_sample_town_refuses_to_mix_with_real_data(sample_db):
    _query(sample_db, "UPDATE buildings SET id = 'osm/w1', source = 'osm' WHERE id = 'sample/b0001' RETURNING id")
    with pytest.raises(SystemExit):
        seed_sample.seed_sample(sample_db)
