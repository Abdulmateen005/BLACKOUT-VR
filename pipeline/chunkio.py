"""Chunk grid maths and the chunk file format (guide sections 4.1 and 4.3).

Format 1 is gzip-compressed JSON. The same bytes are written for the same input, on every
machine and in any baking order, so hashes can be compared between bakes.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
from pathlib import Path

FORMAT = 1
CHUNK = 256.0
COORD_DECIMALS = 2  # centimetres

_GZIP_MAGIC = b"\x1f\x8b"


def chunk_of(x: float, y: float, ox: float, oy: float, size: float = CHUNK) -> tuple[int, int]:
    """Chunk that contains the UTM point (x, y). Uses floor, so negative chunks work."""
    return math.floor((x - ox) / size), math.floor((y - oy) / size)


def chunk_origin(cx: int, cy: int, ox: float, oy: float, size: float = CHUNK) -> tuple[float, float]:
    """UTM position of the south-west corner of a chunk."""
    return ox + cx * size, oy + cy * size


def chunk_distance(cx: int, cy: int, size: float = CHUNK) -> float:
    """Distance in metres from the play-area centre to the nearest point of a chunk."""
    dx = max(cx * size, 0.0, -(cx + 1) * size)
    dy = max(cy * size, 0.0, -(cy + 1) * size)
    return math.hypot(dx, dy)


def chunks_in_radius(radius_m: float, size: float = CHUNK) -> list[tuple[int, int]]:
    """Every chunk whose square touches the circle around the centre, sorted by (cx, cy)."""
    n = int(math.ceil(radius_m / size))
    found = [
        (cx, cy)
        for cx in range(-n, n)
        for cy in range(-n, n)
        if chunk_distance(cx, cy, size) <= radius_m
    ]
    return sorted(found)


def chunk_filename(cx: int, cy: int) -> str:
    return f"c_{cx}_{cy}.json.gz"


def canonical_json(obj) -> bytes:
    """One fixed text form, so equal content always gives equal bytes."""
    text = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return text.encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_chunk(chunk: dict) -> tuple[bytes, str]:
    """Return (gzip bytes for the file, sha256 of the uncompressed JSON)."""
    raw = canonical_json(chunk)
    # mtime=0 keeps the gzip header free of the current time.
    return gzip.compress(raw, compresslevel=6, mtime=0), sha256_hex(raw)


def decode_chunk(data: bytes) -> dict:
    """Parse a chunk from file bytes or from an HTTP body (compressed or not)."""
    if data[:2] == _GZIP_MAGIC:
        data = gzip.decompress(data)
    return json.loads(data.decode("utf-8"))


def read_chunk(path: Path) -> dict:
    return decode_chunk(Path(path).read_bytes())


def write_atomic(path: Path, data: bytes) -> None:
    """Write to a temporary file and rename it, so a crash never leaves half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def flat_ring(coords) -> list[float]:
    """GeoJSON ring -> [x0, y0, x1, y1, ...] without the closing point or repeated points."""
    out: list[float] = []
    last = None
    for point in coords:
        p = (round(float(point[0]), COORD_DECIMALS), round(float(point[1]), COORD_DECIMALS))
        if p != last:
            out.extend(p)
            last = p
    if len(out) >= 4 and out[0] == out[-2] and out[1] == out[-1]:
        del out[-2:]
    return out


def flat_line(coords) -> list[float]:
    """GeoJSON line -> [x0, y0, x1, y1, ...] without repeated points."""
    out: list[float] = []
    last = None
    for point in coords:
        p = (round(float(point[0]), COORD_DECIMALS), round(float(point[1]), COORD_DECIMALS))
        if p != last:
            out.extend(p)
            last = p
    return out
