"""Bake the play area into chunk files and a manifest (guide Phase 2, steps 2 and 3).

    python -m pipeline.bake --version 1

For every 256 m chunk inside the baked radius the baker selects the buildings whose centroid
lies in the chunk, cuts roads and land polygons at the chunk border, converts everything to
metres relative to the chunk corner and writes  data/baked/v<version>/c_<cx>_<cy>.json.gz.

It is a batch job: chunks are baked in parallel, a chunk whose inputs did not change is
skipped, and after a crash you simply run the same command again.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import chunkio, config, manifest

ENVELOPE = "ST_MakeEnvelope(%(x0)s, %(y0)s, %(x1)s, %(y1)s, 32643)"

# A point belongs to exactly one chunk: the same floor() formula as chunkio.chunk_of.
POINT_IN_CHUNK = (
    "{g} && " + ENVELOPE + " "
    "AND floor((ST_X({g}) - %(ox)s) / %(size)s) = %(cx)s "
    "AND floor((ST_Y({g}) - %(oy)s) / %(size)s) = %(cy)s"
)
BUILDING_FILTER = ("b.enabled AND NOT (b.source = ANY(%(exclude)s::text[])) AND "
                   + POINT_IN_CHUNK.format(g="b.centroid"))
ROAD_FILTER = "r.geom && " + ENVELOPE + " AND ST_Intersects(r.geom, " + ENVELOPE + ")"
LAND_FILTER = ("l.kind = ANY(%(kinds)s::text[]) AND l.geom && " + ENVELOPE
               + " AND ST_Intersects(l.geom, " + ENVELOPE + ")")
JUNCTION_FILTER = POINT_IN_CHUNK.format(g="j.geom")
POI_FILTER = POINT_IN_CHUNK.format(g="p.geom")

# One hash over every input row of the chunk. If it is unchanged, the chunk is skipped.
FINGERPRINT_SQL = f"""
    SELECT md5(concat_ws('|',
        (SELECT coalesce(string_agg(md5(b::text), ',' ORDER BY b.id), '') FROM buildings b WHERE {BUILDING_FILTER}),
        (SELECT coalesce(string_agg(md5(r::text), ',' ORDER BY r.id), '') FROM roads r WHERE {ROAD_FILTER}),
        (SELECT coalesce(string_agg(md5(j::text), ',' ORDER BY j.id), '') FROM road_junctions j WHERE {JUNCTION_FILTER}),
        (SELECT coalesce(string_agg(md5(l::text), ',' ORDER BY l.id), '') FROM land_areas l WHERE {LAND_FILTER}),
        (SELECT coalesce(string_agg(md5(p::text), ',' ORDER BY p.id), '') FROM pois p WHERE {POI_FILTER})
    ))
"""

BUILDINGS_SQL = f"""
    SELECT b.id, b.name, b.category, b.tier, b.confidence, b.source, b.height_m, b.height_src, b.seed,
           ST_AsGeoJSON(ST_Translate(ST_ForcePolygonCCW(b.geom), %(tx)s, %(ty)s), 2),
           ST_AsGeoJSON(ST_Translate(ST_ExteriorRing(ST_ForcePolygonCCW(
               ST_SimplifyPreserveTopology(b.geom, %(lod2_tol)s))), %(tx)s, %(ty)s), 2)
    FROM buildings b
    WHERE {BUILDING_FILTER}
    ORDER BY b.id
"""

ROADS_SQL = f"""
    SELECT c.id, c.name, c.cls, c.width_m, c.lanes, c.oneway,
           ST_AsGeoJSON(ST_Translate((c.d).geom, %(tx)s, %(ty)s), 2)
    FROM (
        SELECT r.id, r.name, r.cls, r.width_m, r.lanes, r.oneway,
               ST_Dump(ST_CollectionExtract(ST_Intersection(r.geom, {ENVELOPE}), 2)) AS d
        FROM roads r
        WHERE {ROAD_FILTER}
    ) c
    WHERE ST_Length((c.d).geom) >= 0.05
    ORDER BY c.id, (c.d).path
"""

LAND_SQL = f"""
    SELECT c.id, c.kind,
           ST_AsGeoJSON(ST_Translate(ST_ForcePolygonCCW((c.d).geom), %(tx)s, %(ty)s), 2)
    FROM (
        SELECT l.id, l.kind,
               ST_Dump(ST_CollectionExtract(ST_Intersection(l.geom, {ENVELOPE}), 3)) AS d
        FROM land_areas l
        WHERE {LAND_FILTER}
    ) c
    WHERE ST_Area((c.d).geom) >= %(min_land)s
    ORDER BY c.id, (c.d).path
"""

JUNCTIONS_SQL = f"""
    SELECT j.id, ST_X(j.geom) + %(tx)s, ST_Y(j.geom) + %(ty)s, j.radius_m
    FROM road_junctions j
    WHERE {JUNCTION_FILTER}
    ORDER BY j.id
"""

POIS_SQL = f"""
    SELECT p.id, p.name, p.category, p.confidence, coalesce(p.building_id, ''),
           ST_X(p.geom) + %(tx)s, ST_Y(p.geom) + %(ty)s
    FROM pois p
    WHERE {POI_FILTER}
    ORDER BY p.id
"""

UPSERT_CHUNK_SQL = f"""
    INSERT INTO chunks (baker_version, cx, cy, geom, file, bytes, sha256, input_hash,
                        n_buildings, n_roads, n_junctions, n_land, n_pois, bake_ms, baked_at)
    VALUES (%(version)s, %(cx)s, %(cy)s, {ENVELOPE}, %(file)s, %(bytes)s, %(sha256)s,
            %(input_hash)s, %(n_buildings)s, %(n_roads)s, %(n_junctions)s, %(n_land)s,
            %(n_pois)s, %(bake_ms)s, now())
    ON CONFLICT (baker_version, cx, cy) DO UPDATE SET
        geom = EXCLUDED.geom, file = EXCLUDED.file, bytes = EXCLUDED.bytes,
        sha256 = EXCLUDED.sha256, input_hash = EXCLUDED.input_hash,
        n_buildings = EXCLUDED.n_buildings, n_roads = EXCLUDED.n_roads,
        n_junctions = EXCLUDED.n_junctions, n_land = EXCLUDED.n_land, n_pois = EXCLUDED.n_pois,
        bake_ms = EXCLUDED.bake_ms, baked_at = EXCLUDED.baked_at
"""

COUNT_KEYS = ("n_buildings", "n_roads", "n_junctions", "n_land", "n_pois")


def _r2(value) -> float:
    return round(float(value), 2)


def build_chunk(cur, ctx: dict, cx: int, cy: int, params: dict) -> tuple[dict, list[str]]:
    """Query one chunk from the database and return (chunk document, warnings)."""
    warnings: list[str] = []

    buildings = []
    cur.execute(BUILDINGS_SQL, params)
    for bid, name, category, tier, conf, source, height, height_src, seed, fp_json, lod2_json in cur.fetchall():
        rings = [chunkio.flat_ring(r) for r in json.loads(fp_json)["coordinates"]]
        if not rings or len(rings[0]) < 6:
            warnings.append(f"building {bid}: outline has fewer than 3 points, skipped")
            continue
        outer, holes = rings[0], [h for h in rings[1:] if len(h) >= 6]
        lod2 = chunkio.flat_ring(json.loads(lod2_json)["coordinates"]) if lod2_json else []
        if len(lod2) < 6:
            lod2 = outer
        buildings.append({
            "id": bid, "name": name, "category": category, "tier": int(tier),
            "confidence": round(float(conf), 3), "source": source,
            "height_m": _r2(height), "height_src": height_src, "seed": int(seed),
            "rings": [{"p": outer}] + [{"p": h} for h in holes],
            "lod2": lod2,
        })

    roads = []
    part_of: dict[str, int] = {}
    cur.execute(ROADS_SQL, params)
    for rid, name, cls, width, lanes, oneway, line_json in cur.fetchall():
        pts = chunkio.flat_line(json.loads(line_json)["coordinates"])
        if len(pts) < 4:
            continue
        part_of[rid] = part_of.get(rid, 0) + 1
        roads.append({
            "id": f"{rid}#{part_of[rid]}", "name": name, "cls": cls, "width": _r2(width),
            "lanes": int(lanes), "oneway": bool(oneway), "pts": pts,
        })

    cur.execute(JUNCTIONS_SQL, params)
    junctions = [{"id": jid, "x": _r2(x), "y": _r2(y), "r": _r2(r)} for jid, x, y, r in cur.fetchall()]

    land = []
    part_of = {}
    cur.execute(LAND_SQL, params)
    for lid, kind, poly_json in cur.fetchall():
        rings = [chunkio.flat_ring(r) for r in json.loads(poly_json)["coordinates"]]
        if not rings or len(rings[0]) < 6:
            continue
        part_of[lid] = part_of.get(lid, 0) + 1
        land.append({
            "id": f"{lid}#{part_of[lid]}", "kind": kind,
            "rings": [{"p": rings[0]}] + [{"p": h} for h in rings[1:] if len(h) >= 6],
        })

    cur.execute(POIS_SQL, params)
    pois = [{"id": pid, "name": name, "category": category, "confidence": round(float(conf), 3),
             "building_id": building_id, "x": _r2(x), "y": _r2(y)}
            for pid, name, category, conf, building_id, x, y in cur.fetchall()]

    chunk = {
        "header": {
            "format": chunkio.FORMAT, "baker_version": ctx["version"], "cx": cx, "cy": cy,
            "chunk_size": ctx["size"],
            "n_buildings": len(buildings), "n_roads": len(roads), "n_junctions": len(junctions),
            "n_land": len(land), "n_pois": len(pois),
        },
        "buildings": buildings, "roads": roads, "junctions": junctions, "land": land, "pois": pois,
    }
    return chunk, warnings


def bake_chunk(conn, ctx: dict, cx: int, cy: int) -> dict:
    """Bake one chunk, or skip it when nothing changed. Commits its own chunks row."""
    started = time.perf_counter()
    x0, y0 = chunkio.chunk_origin(cx, cy, ctx["ox"], ctx["oy"], ctx["size"])
    params = {
        "x0": x0, "y0": y0, "x1": x0 + ctx["size"], "y1": y0 + ctx["size"],
        "tx": -x0, "ty": -y0, "ox": ctx["ox"], "oy": ctx["oy"], "size": ctx["size"],
        "cx": cx, "cy": cy, "lod2_tol": ctx["lod2_tol"], "kinds": list(ctx["kinds"]),
        "exclude": list(ctx["exclude"]), "min_land": ctx["min_land"],
    }
    path = Path(ctx["out_dir"]) / chunkio.chunk_filename(cx, cy)
    result = {"cx": cx, "cy": cy, "file": path.name, "warnings": []}
    try:
        with conn.cursor() as cur:
            cur.execute(FINGERPRINT_SQL, params)
            fingerprint = cur.fetchone()[0]
            input_hash = chunkio.sha256_hex(chunkio.canonical_json({
                "format": chunkio.FORMAT, "version": ctx["version"], "cx": cx, "cy": cy,
                "ox": ctx["ox"], "oy": ctx["oy"], "size": ctx["size"], "lod2_tol": ctx["lod2_tol"],
                "kinds": list(ctx["kinds"]), "exclude": list(ctx["exclude"]),
                "min_land": ctx["min_land"], "rows": fingerprint,
            }))

            cur.execute(
                "SELECT bytes, sha256, input_hash, n_buildings, n_roads, n_junctions, n_land, n_pois "
                "FROM chunks WHERE baker_version = %s AND cx = %s AND cy = %s",
                (ctx["version"], cx, cy))
            row = cur.fetchone()
            if (row is not None and not ctx["force"] and row[2] == input_hash
                    and path.exists() and path.stat().st_size == row[0]):
                conn.rollback()
                result.update(status="skipped", bytes=row[0], sha256=row[1])
                result.update(dict(zip(COUNT_KEYS, row[3:])))
                return result

            chunk, warnings = build_chunk(cur, ctx, cx, cy, params)
            data, sha = chunkio.encode_chunk(chunk)
            chunkio.write_atomic(path, data)
            counts = {k: chunk["header"][k] for k in COUNT_KEYS}
            cur.execute(UPSERT_CHUNK_SQL, {
                **params, **counts, "version": ctx["version"], "file": path.name,
                "bytes": len(data), "sha256": sha, "input_hash": input_hash,
                "bake_ms": (time.perf_counter() - started) * 1000.0,
            })
        conn.commit()
        result.update(status="baked", bytes=len(data), sha256=sha, warnings=warnings, **counts)
        return result
    except Exception as exc:  # one bad chunk must not stop the batch
        conn.rollback()
        result.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        return result


_worker_conn = None
_worker_ctx: dict = {}


def _init_worker(db_url: str | None, ctx: dict) -> None:
    global _worker_conn, _worker_ctx
    _worker_conn = config.connect(db_url)
    _worker_ctx = ctx


def _bake_in_worker(coord: tuple[int, int]) -> dict:
    return bake_chunk(_worker_conn, _worker_ctx, coord[0], coord[1])


def bake(db_url: str | None = None, baked_dir: Path | None = None, baker_version: int = 1,
         radius_m: float | None = None, workers: int | None = None, force: bool = False,
         order: str = "sorted", exclude_sources: tuple[str, ...] = (), quiet: bool = False) -> dict:
    """Bake every chunk. Returns a summary dict; summary['ok'] is False when a chunk failed."""
    settings = config.load_settings()
    db_url = db_url or settings.db_url
    baked_dir = Path(baked_dir) if baked_dir else settings.baked_dir
    out_dir = manifest.version_dir(baked_dir, baker_version)
    out_dir.mkdir(parents=True, exist_ok=True)
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))

    conn = config.connect(db_url)
    try:
        area = config.read_play_area(conn)
        if radius_m is not None:
            area["baked_radius_m"] = float(radius_m)
            area["playable_radius_m"] = min(area["playable_radius_m"], float(radius_m))
        size = float(area["chunk_size_m"])
        coords = chunkio.chunks_in_radius(area["baked_radius_m"], size)
        ctx = {
            "version": int(baker_version), "out_dir": str(out_dir),
            "ox": float(area["origin_x"]), "oy": float(area["origin_y"]), "size": size,
            "lod2_tol": config.LOD2_TOLERANCE_M, "kinds": sorted(config.BAKED_LAND_KINDS),
            "exclude": sorted(exclude_sources), "min_land": config.MIN_LAND_PIECE_AREA_M2,
            "force": bool(force),
        }
        run_settings = {k: ctx[k] for k in ("ox", "oy", "size", "lod2_tol", "kinds", "exclude")}
        run_settings["baked_radius_m"] = area["baked_radius_m"]
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO bake_runs (baker_version, format, status, settings, chunks_total,
                                       chunks_baked, chunks_skipped, started_at, finished_at)
                VALUES (%s, %s, 'running', %s, %s, 0, 0, now(), NULL)
                ON CONFLICT (baker_version) DO UPDATE SET
                    format = EXCLUDED.format, status = 'running', settings = EXCLUDED.settings,
                    chunks_total = EXCLUDED.chunks_total, chunks_baked = 0, chunks_skipped = 0,
                    started_at = now(), finished_at = NULL
                """,
                (baker_version, chunkio.FORMAT, json.dumps(run_settings), len(coords)))
        conn.commit()

        todo = list(coords)
        if order == "reverse":
            todo.reverse()
        elif order == "random":
            random.Random(len(todo)).shuffle(todo)

        if workers is None:
            workers = min(4, os.cpu_count() or 1)
        workers = max(1, min(workers, len(todo)))
        say(f"Baking v{baker_version}: {len(todo)} chunks, radius {area['baked_radius_m']:.0f} m, "
            f"{workers} worker(s) -> {out_dir}")

        started = time.perf_counter()
        results: list[dict] = []
        step = max(1, len(todo) // 10)

        def collect(result: dict) -> None:
            results.append(result)
            if result["status"] == "failed":
                say(f"  FAILED c_{result['cx']}_{result['cy']}: {result['error']}")
            for warning in result["warnings"]:
                say(f"  warning c_{result['cx']}_{result['cy']}: {warning}")
            if len(results) % step == 0 or len(results) == len(todo):
                say(f"  {len(results)}/{len(todo)} chunks")

        if workers == 1:
            for cx, cy in todo:
                collect(bake_chunk(conn, ctx, cx, cy))
        else:
            with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker,
                                     initargs=(db_url, ctx)) as pool:
                for result in pool.map(_bake_in_worker, todo, chunksize=4):
                    collect(result)

        failed = [r for r in results if r["status"] == "failed"]
        baked = sum(1 for r in results if r["status"] == "baked")
        skipped = sum(1 for r in results if r["status"] == "skipped")
        summary = {
            "ok": not failed, "baker_version": baker_version, "folder": str(out_dir),
            "chunks": len(todo), "baked": baked, "skipped": skipped, "failed": len(failed),
            "seconds": round(time.perf_counter() - started, 2), "manifest_sha256": "",
            "buildings": sum(r.get("n_buildings", 0) for r in results),
            "roads": sum(r.get("n_roads", 0) for r in results),
            "bytes": sum(r.get("bytes", 0) for r in results),
        }

        problems: list[str] = []
        if not failed:
            # Remove chunks of an earlier, larger bake of this version, then write the manifest.
            keep = {chunkio.chunk_filename(cx, cy) for cx, cy in coords}
            for stale in out_dir.glob("c_*"):
                if stale.name not in keep:
                    stale.unlink()
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM chunks WHERE baker_version = %s AND NOT ((cx, cy) IN "
                    "(SELECT * FROM unnest(%s::int[], %s::int[])))",
                    (baker_version, [c[0] for c in coords], [c[1] for c in coords]))
                cur.execute(
                    "SELECT cx, cy, file, bytes, sha256, n_buildings, n_roads, n_junctions, n_land, n_pois "
                    "FROM chunks WHERE baker_version = %s ORDER BY cx, cy", (baker_version,))
                keys = ("cx", "cy", "file", "bytes", "sha256") + COUNT_KEYS
                rows = [dict(zip(keys, row)) for row in cur.fetchall()]
            doc = manifest.build_manifest(baker_version, area, rows)
            summary["manifest_sha256"] = manifest.write_manifest(out_dir, doc)
            problems = manifest.verify(out_dir)
            summary["ok"] = not problems

        with conn.cursor() as cur:
            cur.execute(
                "UPDATE bake_runs SET status = %s, chunks_baked = %s, chunks_skipped = %s, "
                "manifest_sha256 = %s, finished_at = now() WHERE baker_version = %s",
                ("complete" if summary["ok"] else "failed", baked, skipped,
                 summary["manifest_sha256"], baker_version))
        conn.commit()

        for problem in problems:
            say(f"  PROBLEM {problem}")
        if problems:
            say("Some files do not match the manifest. Run again with --force.")
        say(f"Done in {summary['seconds']} s: {baked} baked, {skipped} unchanged, {len(failed)} failed. "
            f"{summary['buildings']} buildings, {summary['roads']} road pieces, "
            f"{summary['bytes'] / 1024:.0f} KB.")
        if summary["manifest_sha256"]:
            say(f"Manifest: {out_dir / manifest.MANIFEST_NAME}  sha256 {summary['manifest_sha256'][:16]}...")
        return summary
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", type=int, default=1,
                        help="baker version = output folder v<version> (default: 1)")
    parser.add_argument("--db", default=None, help="database URL (default: BLACKOUT_DB_URL)")
    parser.add_argument("--out", default=None, help="baked folder (default: data/baked)")
    parser.add_argument("--radius", type=float, default=None,
                        help="bake a smaller radius in metres (default: the play area's baked radius)")
    parser.add_argument("--workers", type=int, default=None, help="parallel processes (default: up to 4)")
    parser.add_argument("--force", action="store_true", help="bake every chunk again")
    parser.add_argument("--order", choices=("sorted", "reverse", "random"), default="sorted",
                        help="baking order; the files must be identical for every order")
    parser.add_argument("--exclude-source", action="append", default=[],
                        choices=("osm", "overture", "split", "generated"),
                        help="leave out buildings of this source (can be repeated)")
    args = parser.parse_args(argv)
    if args.version < 0:
        parser.error("--version must be 0 or more")

    summary = bake(db_url=args.db, baked_dir=Path(args.out) if args.out else None,
                   baker_version=args.version, radius_m=args.radius, workers=args.workers,
                   force=args.force, order=args.order, exclude_sources=tuple(args.exclude_source))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
