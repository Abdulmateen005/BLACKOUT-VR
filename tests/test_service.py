"""Chunk service: manifest, chunk download, gzip and ETag caching. Needs no database."""
import gzip
import json

import pytest
from fastapi.testclient import TestClient

from pipeline import chunkio, manifest
from service import main

AREA = {"name": "test", "center_lat": 31.5204, "center_lon": 74.3587, "origin_x": 439112.03,
        "origin_y": 3487455.81, "playable_radius_m": 300.0, "baked_radius_m": 300.0,
        "chunk_size_m": 256.0}


def _write_version(baked, version, coords):
    folder = manifest.version_dir(baked, version)
    rows = []
    for cx, cy in coords:
        chunk = {"header": {"format": 1, "baker_version": version, "cx": cx, "cy": cy,
                            "chunk_size": 256.0, "n_buildings": 0, "n_roads": 0, "n_junctions": 0,
                            "n_land": 0, "n_pois": 0},
                 "buildings": [], "roads": [], "junctions": [], "land": [], "pois": []}
        data, sha = chunkio.encode_chunk(chunk)
        chunkio.write_atomic(folder / chunkio.chunk_filename(cx, cy), data)
        rows.append({"cx": cx, "cy": cy, "file": chunkio.chunk_filename(cx, cy), "bytes": len(data),
                     "sha256": sha, "n_buildings": 0, "n_roads": 0, "n_junctions": 0,
                     "n_land": 0, "n_pois": 0})
    manifest.write_manifest(folder, manifest.build_manifest(version, AREA, rows))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("BLACKOUT_BAKED_DIR", str(tmp_path))
    monkeypatch.setenv("BLACKOUT_DB_URL", "postgresql://nobody:nothing@127.0.0.1:1/none")
    monkeypatch.delenv("BLACKOUT_BAKER_VERSION", raising=False)
    main._manifest_cache.clear()
    _write_version(tmp_path, 1, [(0, 0)])
    _write_version(tmp_path, 2, [(0, 0), (-1, 0)])
    return TestClient(main.app)


def test_manifest_serves_the_newest_version(client):
    response = client.get("/manifest")
    assert response.status_code == 200
    body = response.json()
    assert body["baker_version"] == 2
    assert [(c["cx"], c["cy"]) for c in body["chunks"]] == [(-1, 0), (0, 0)]
    assert body["play_area"]["chunk_size_m"] == 256.0
    assert client.get("/manifest", headers={"If-None-Match": response.headers["etag"]}).status_code == 304


def test_version_can_be_pinned(client, monkeypatch):
    monkeypatch.setenv("BLACKOUT_BAKER_VERSION", "1")
    assert client.get("/manifest").json()["baker_version"] == 1
    assert client.get("/chunk/-1/0").status_code == 404


def test_chunk_is_gzip_with_etag(client):
    response = client.get("/chunk/-1/0", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert response.json()["header"]["cx"] == -1          # the client un-zipped it
    entry = [c for c in client.get("/manifest").json()["chunks"] if c["cx"] == -1][0]
    assert response.headers["etag"] == f'"{entry["sha256"][:32]}"'
    assert chunkio.sha256_hex(response.content) == entry["sha256"]


def test_chunk_raw_bytes_are_the_baked_file(client, tmp_path):
    with client.stream("GET", "/chunk/0/0", headers={"Accept-Encoding": "gzip"}) as response:
        raw = b"".join(response.iter_raw())
    assert raw == (tmp_path / "v2" / "c_0_0.json.gz").read_bytes()
    assert json.loads(gzip.decompress(raw))["header"]["cy"] == 0


def test_chunk_without_gzip_support_gets_plain_json(client):
    response = client.get("/chunk/0/0", headers={"Accept-Encoding": "identity"})
    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert response.json()["header"]["baker_version"] == 2


def test_etag_gives_304_and_wrong_etag_gives_200(client):
    etag = client.get("/chunk/0/0").headers["etag"]
    cached = client.get("/chunk/0/0", headers={"If-None-Match": etag})
    assert cached.status_code == 304 and cached.content == b""
    assert client.get("/chunk/0/0", headers={"If-None-Match": '"something-else"'}).status_code == 200


def test_bad_requests(client):
    assert client.get("/chunk/99/99").status_code == 404
    assert client.get("/chunk/abc/0").status_code == 422


def test_health_reports_chunks_and_database(client):
    body = client.get("/health").json()
    assert body["chunks"]["status"] == "ok"
    assert body["chunks"]["baker_version"] == 2 and body["chunks"]["chunk_count"] == 2
    assert body["database"] == "unavailable"       # the test points at a database that is not there
    assert body["status"] == "ok"


def test_no_baked_data_gives_503(tmp_path, monkeypatch):
    monkeypatch.setenv("BLACKOUT_BAKED_DIR", str(tmp_path / "empty"))
    monkeypatch.delenv("BLACKOUT_BAKER_VERSION", raising=False)
    main._manifest_cache.clear()
    client = TestClient(main.app)
    assert client.get("/manifest").status_code == 503
    assert client.get("/health").json()["status"] == "degraded"
