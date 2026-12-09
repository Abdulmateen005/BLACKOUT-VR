"""Chunk service v1 (guide Phase 2, step 4): /health, /manifest and /chunk/{cx}/{cy}.

    python -m uvicorn service.main:app --port 8000

It serves the files the baker wrote (data/baked/v<version>/). The newest baked version is used
unless BLACKOUT_BAKER_VERSION is set. Open http://127.0.0.1:8000/docs for the API page.
"""
from __future__ import annotations

import gzip
import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response

from pipeline import chunkio, config, manifest

app = FastAPI(title="Project Blackout chunk service", version="1.0")

_manifest_cache: dict[str, tuple[float, dict, bytes, str]] = {}


def baked_dir() -> Path:
    return config.load_settings().baked_dir


def current_version() -> int:
    """BLACKOUT_BAKER_VERSION, or the highest v<number> folder that has a manifest."""
    forced = os.environ.get("BLACKOUT_BAKER_VERSION")
    if forced:
        return int(forced)
    versions = [
        int(m.group(1))
        for p in (baked_dir().iterdir() if baked_dir().is_dir() else [])
        if (m := re.fullmatch(r"v(\d+)", p.name)) and (p / manifest.MANIFEST_NAME).is_file()
    ]
    if not versions:
        raise HTTPException(503, f"No baked chunks found in {baked_dir()}. Run: python -m pipeline.bake")
    return max(versions)


def load_manifest() -> tuple[dict, bytes, str, Path]:
    """Return (manifest, its bytes, its ETag, folder). Re-read only when the file changed."""
    folder = manifest.version_dir(baked_dir(), current_version())
    path = folder / manifest.MANIFEST_NAME
    if not path.is_file():
        raise HTTPException(503, f"{path} does not exist. Run: python -m pipeline.bake")
    mtime = path.stat().st_mtime
    cached = _manifest_cache.get(str(path))
    if cached is None or cached[0] != mtime:
        data = path.read_bytes()
        doc = manifest.read_manifest(folder)
        doc["_index"] = {(c["cx"], c["cy"]): c for c in doc["chunks"]}
        cached = (mtime, doc, data, f'"{chunkio.sha256_hex(data)[:32]}"')
        _manifest_cache[str(path)] = cached
    return cached[1], cached[2], cached[3], folder


def _etag_matches(request: Request, etag: str) -> bool:
    header = request.headers.get("if-none-match", "")
    candidates = [part.strip().removeprefix("W/") for part in header.split(",")]
    return etag in candidates or "*" in candidates


def _database_status() -> str:
    try:
        import psycopg2

        conn = psycopg2.connect(config.load_settings().db_url, connect_timeout=2)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        finally:
            conn.close()
        return "ok"
    except Exception:
        return "unavailable"


@app.get("/health")
def health():
    """Service status. Chunks are served from files, so they work even when the database is off."""
    try:
        doc, _, _, folder = load_manifest()
        chunks = {"status": "ok", "baker_version": doc["baker_version"],
                  "chunk_count": len(doc["chunks"]), "folder": str(folder)}
    except HTTPException as exc:
        chunks = {"status": "missing", "detail": exc.detail}
    return {"status": "ok" if chunks["status"] == "ok" else "degraded",
            "chunks": chunks, "database": _database_status()}


@app.get("/manifest")
def get_manifest(request: Request):
    """Baker version, play area and the list of chunks with sizes and hashes."""
    _, data, etag, _ = load_manifest()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="application/json", headers=headers)


@app.get("/chunk/{cx}/{cy}")
def get_chunk(cx: int, cy: int, request: Request):
    """One baked chunk as JSON, gzip compressed, with an ETag so the game can cache it."""
    doc, _, _, folder = load_manifest()
    entry = doc["_index"].get((cx, cy))
    if entry is None:
        raise HTTPException(404, f"Chunk {cx},{cy} is outside the baked region")
    path = folder / entry["file"]
    if not path.is_file():
        raise HTTPException(404, f"Chunk file {entry['file']} is missing; bake again")

    etag = f'"{entry["sha256"][:32]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)

    data = path.read_bytes()
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        headers["Content-Encoding"] = "gzip"   # the file is already gzip: send it as it is
    else:
        data = gzip.decompress(data)
    return Response(content=data, media_type="application/json", headers=headers)
