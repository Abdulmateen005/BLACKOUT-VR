"""The manifest: one JSON file that lists every baked chunk with its size and content hash."""
from __future__ import annotations

import json
from pathlib import Path

from . import chunkio

MANIFEST_NAME = "manifest.json"


def version_dir(baked_dir: Path, baker_version: int) -> Path:
    return Path(baked_dir) / f"v{baker_version}"


def build_manifest(baker_version: int, play_area: dict, chunk_rows: list[dict]) -> dict:
    """chunk_rows: dicts with cx, cy, file, bytes, sha256 and the n_* counts."""
    chunks = [
        {
            "cx": int(r["cx"]),
            "cy": int(r["cy"]),
            "file": r["file"],
            "bytes": int(r["bytes"]),
            "sha256": r["sha256"],
            "n_buildings": int(r["n_buildings"]),
            "n_roads": int(r["n_roads"]),
            "n_junctions": int(r["n_junctions"]),
            "n_land": int(r["n_land"]),
            "n_pois": int(r["n_pois"]),
        }
        for r in sorted(chunk_rows, key=lambda r: (int(r["cx"]), int(r["cy"])))
    ]
    return {
        "format": chunkio.FORMAT,
        "baker_version": int(baker_version),
        "play_area": {
            "name": play_area["name"],
            "srid": 32643,
            "center_lat": round(float(play_area["center_lat"]), 7),
            "center_lon": round(float(play_area["center_lon"]), 7),
            "origin_x": round(float(play_area["origin_x"]), 3),
            "origin_y": round(float(play_area["origin_y"]), 3),
            "playable_radius_m": float(play_area["playable_radius_m"]),
            "baked_radius_m": float(play_area["baked_radius_m"]),
            "chunk_size_m": float(play_area["chunk_size_m"]),
        },
        "chunk_count": len(chunks),
        "chunks": chunks,
    }


def manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def write_manifest(folder: Path, manifest: dict) -> str:
    """Write manifest.json and return its sha256."""
    data = manifest_bytes(manifest)
    chunkio.write_atomic(Path(folder) / MANIFEST_NAME, data)
    return chunkio.sha256_hex(data)


def read_manifest(folder: Path) -> dict:
    return json.loads((Path(folder) / MANIFEST_NAME).read_text(encoding="utf-8"))


def verify(folder: Path) -> list[str]:
    """Check every chunk file against the manifest. Returns a list of problems (empty = good)."""
    folder = Path(folder)
    problems: list[str] = []
    manifest = read_manifest(folder)
    for entry in manifest["chunks"]:
        path = folder / entry["file"]
        if not path.exists():
            problems.append(f"{entry['file']}: missing")
            continue
        data = path.read_bytes()
        if len(data) != entry["bytes"]:
            problems.append(f"{entry['file']}: size {len(data)} != manifest {entry['bytes']}")
            continue
        raw = chunkio.canonical_json(chunkio.decode_chunk(data))
        if chunkio.sha256_hex(raw) != entry["sha256"]:
            problems.append(f"{entry['file']}: content hash differs from the manifest")
    return problems
