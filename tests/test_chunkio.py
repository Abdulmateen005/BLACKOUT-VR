"""Chunk grid maths and file format. These tests need no database."""
import gzip
import json

from pipeline import chunkio, manifest

OX, OY = 439112.03, 3487455.81


def test_chunk_of_uses_floor_for_negative_coordinates():
    assert chunkio.chunk_of(OX, OY, OX, OY) == (0, 0)
    assert chunkio.chunk_of(OX + 255.99, OY + 255.99, OX, OY) == (0, 0)
    assert chunkio.chunk_of(OX + 256.0, OY, OX, OY) == (1, 0)
    assert chunkio.chunk_of(OX - 0.01, OY - 0.01, OX, OY) == (-1, -1)
    assert chunkio.chunk_of(OX - 256.0, OY - 256.01, OX, OY) == (-1, -2)


def test_chunk_origin_is_the_inverse_of_chunk_of():
    for cx, cy in [(0, 0), (-1, -1), (7, -9), (-10, 3)]:
        x, y = chunkio.chunk_origin(cx, cy, OX, OY)
        assert chunkio.chunk_of(x + 1.0, y + 1.0, OX, OY) == (cx, cy)


def test_chunk_distance_is_to_the_nearest_edge():
    assert chunkio.chunk_distance(0, 0) == 0.0
    assert chunkio.chunk_distance(-1, -1) == 0.0
    assert chunkio.chunk_distance(1, 0) == 256.0
    assert chunkio.chunk_distance(-2, 0) == 256.0
    assert abs(chunkio.chunk_distance(1, 1) - 256.0 * 2 ** 0.5) < 1e-9


def test_chunk_counts_match_the_guide():
    # The guide says "about 190 chunks playable and 300 baked" (circle area / chunk area).
    # Counting every chunk the circle touches gives slightly more.
    playable = chunkio.chunks_in_radius(2000.0)
    baked = chunkio.chunks_in_radius(2500.0)
    assert 190 <= len(playable) <= 240
    assert 300 <= len(baked) <= 350
    assert set(playable) <= set(baked)
    assert baked == sorted(baked)
    assert (0, 0) in baked and (-1, -1) in baked


def test_encoding_is_deterministic_and_reversible():
    chunk = {"header": {"format": 1, "cx": -1, "cy": 2}, "buildings": [{"id": "osm/w1", "name": "مسجد"}]}
    data1, sha1 = chunkio.encode_chunk(chunk)
    data2, sha2 = chunkio.encode_chunk(json.loads(json.dumps(chunk)))
    assert data1 == data2 and sha1 == sha2
    assert data1[:2] == b"\x1f\x8b"
    assert chunkio.decode_chunk(data1) == chunk
    assert chunkio.decode_chunk(gzip.decompress(data1)) == chunk   # plain JSON also works
    assert sha1 == chunkio.sha256_hex(gzip.decompress(data1))


def test_flat_ring_drops_closing_and_repeated_points():
    ring = [[0, 0], [10, 0], [10, 0.001], [10, 10], [0, 10], [0, 0]]
    assert chunkio.flat_ring(ring) == [0.0, 0.0, 10.0, 0.0, 10.0, 10.0, 0.0, 10.0]
    assert chunkio.flat_line([[0, 0], [0, 0], [5.126, 1]]) == [0.0, 0.0, 5.13, 1.0]


def test_manifest_verify_detects_a_changed_file(tmp_path):
    chunk = {"header": {"format": 1, "cx": 0, "cy": 0}, "buildings": []}
    data, sha = chunkio.encode_chunk(chunk)
    chunkio.write_atomic(tmp_path / "c_0_0.json.gz", data)
    area = {"name": "t", "center_lat": 31.5, "center_lon": 74.3, "origin_x": OX, "origin_y": OY,
            "playable_radius_m": 100.0, "baked_radius_m": 100.0, "chunk_size_m": 256.0}
    row = {"cx": 0, "cy": 0, "file": "c_0_0.json.gz", "bytes": len(data), "sha256": sha,
           "n_buildings": 0, "n_roads": 0, "n_junctions": 0, "n_land": 0, "n_pois": 0}
    manifest.write_manifest(tmp_path, manifest.build_manifest(3, area, [row]))
    assert manifest.read_manifest(tmp_path)["baker_version"] == 3
    assert manifest.verify(tmp_path) == []

    other, _ = chunkio.encode_chunk({"header": {"format": 1, "cx": 0, "cy": 1}, "buildings": []})
    assert len(other) == len(data)
    (tmp_path / "c_0_0.json.gz").write_bytes(other)
    assert manifest.verify(tmp_path) == ["c_0_0.json.gz: content hash differs from the manifest"]
    (tmp_path / "c_0_0.json.gz").unlink()
    assert manifest.verify(tmp_path) == ["c_0_0.json.gz: missing"]
