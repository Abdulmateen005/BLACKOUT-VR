using System;
using System.Collections.Generic;
using Blackout.Chunks;
using UnityEngine;

namespace Blackout.Gen
{
    /// <summary>
    /// Builds the mesh of one chunk from its baked data (guide Phase 2, steps 6-8, and Phase 5).
    /// It only fills plain lists, so it runs on a worker thread; the main thread uploads the result.
    ///
    ///   LOD0  full footprints with courtyards, all roads, junction discs, land, wall collider
    ///   LOD1  outlines without courtyards, all roads, junction discs, land
    ///   LOD2  simplified outlines, main roads only
    ///
    /// Everything is deterministic: colours and shapes depend only on the chunk data.
    /// </summary>
    public sealed class ChunkBuilder
    {
        public const int MaxLod = 2;

        const float MinFootprintArea = 1f;
        const float MinHeight = 2f;
        const float MaxHeight = 400f;
        const float Lod2MinRoadWidth = 7.5f;
        const float BorderTolerance = 0.02f;

        // Flat layers are stacked a little above the ground so they never flicker.
        const int LayerIndustrial = 1, LayerPark = 2, LayerWater = 3, LayerFootway = 4, LayerRoad = 5, LayerJunction = 6;

        [ThreadStatic] static ChunkBuilder threadInstance;

        /// <summary>One builder per thread; it keeps its scratch lists between chunks.</summary>
        public static ChunkBuilder ForThisThread
        {
            get { return threadInstance ?? (threadInstance = new ChunkBuilder()); }
        }

        readonly Triangulator triangulator = new Triangulator();
        readonly List<Vector2> outer = new List<Vector2>(64);
        readonly List<List<Vector2>> holes = new List<List<Vector2>>();
        readonly List<Vector2> flatVertices = new List<Vector2>(128);
        readonly List<int> flatTriangles = new List<int>(256);
        readonly List<Vector2> line = new List<Vector2>(64);

        public void Build(ChunkData data, int lod, bool withCollider, ChunkMeshData output)
        {
            output.Clear();
            output.lod = lod;
            float size = data.header.chunk_size > 0f ? data.header.chunk_size : ChunkGrid.DefaultSize;

            AddGround(size, output);

            if (lod <= 1)
            {
                for (int i = 0; i < data.land.Length; i++)
                {
                    LandRec land = data.land[i];
                    int v = output.vertices.Count, t = output.triangles.Count;
                    try
                    {
                        AddLand(land, lod, output);
                    }
                    catch (Exception e)
                    {
                        Rollback(output, v, t, output.colliderVertices.Count, output.colliderTriangles.Count);
                        output.skipped.Add(land.id + ": " + e.Message);
                    }
                }
            }

            for (int i = 0; i < data.roads.Length; i++)
                AddRoad(data.roads[i], lod, size, output);

            if (lod <= 1)
            {
                for (int i = 0; i < data.junctions.Length; i++)
                    AddJunction(data.junctions[i], lod, output);
            }

            bool collider = withCollider && lod == 0;
            for (int i = 0; i < data.buildings.Length; i++)
            {
                BuildingRec building = data.buildings[i];
                int v = output.vertices.Count, t = output.triangles.Count;
                int cv = output.colliderVertices.Count, ct = output.colliderTriangles.Count;
                try
                {
                    AddBuilding(building, lod, collider, output);
                    output.buildingCount++;
                }
                catch (Exception e)
                {
                    // A bad footprint must cost one building, never the whole chunk.
                    Rollback(output, v, t, cv, ct);
                    output.skipped.Add(building.id + ": " + e.Message);
                }
            }

            output.bounds = ComputeBounds(output.vertices);
        }

        /// <summary>Ground square of one chunk. Also used alone as the placeholder for a late chunk.</summary>
        public static void AddGround(float size, ChunkMeshData output)
        {
            int start = output.vertices.Count;
            output.vertices.Add(new Vector3(0f, 0f, 0f));
            output.vertices.Add(new Vector3(0f, 0f, size));
            output.vertices.Add(new Vector3(size, 0f, size));
            output.vertices.Add(new Vector3(size, 0f, 0f));
            for (int i = 0; i < 4; i++) output.colors.Add(CategoryPalette.Ground);
            output.triangles.Add(start); output.triangles.Add(start + 1); output.triangles.Add(start + 2);
            output.triangles.Add(start); output.triangles.Add(start + 2); output.triangles.Add(start + 3);
        }

        static float LayerY(int lod, int layer)
        {
            float step = lod == 0 ? 0.03f : lod == 1 ? 0.06f : 0.15f;
            return layer * step;
        }

        static void Rollback(ChunkMeshData o, int vertices, int triangles, int colliderVertices, int colliderTriangles)
        {
            o.vertices.RemoveRange(vertices, o.vertices.Count - vertices);
            o.colors.RemoveRange(vertices, o.colors.Count - vertices);
            o.triangles.RemoveRange(triangles, o.triangles.Count - triangles);
            o.colliderVertices.RemoveRange(colliderVertices, o.colliderVertices.Count - colliderVertices);
            o.colliderTriangles.RemoveRange(colliderTriangles, o.colliderTriangles.Count - colliderTriangles);
        }

        // ---------------------------------------------------------------- buildings

        void AddBuilding(BuildingRec b, int lod, bool collider, ChunkMeshData o)
        {
            if (b.rings == null || b.rings.Length == 0 || b.rings[0] == null)
                throw new InvalidOperationException("no outline");

            bool simplified = lod >= 2 && b.lod2 != null && b.lod2.Length >= 6;
            LoadRing(simplified ? b.lod2 : b.rings[0].p, outer);
            double area = SignedArea(outer);
            if (outer.Count < 3 || Math.Abs(area) < MinFootprintArea)
                throw new InvalidOperationException("footprint smaller than 1 m2");
            if (area < 0) outer.Reverse();              // outline must be counter-clockwise

            int holeCount = 0;
            if (lod == 0)
            {
                for (int i = 1; i < b.rings.Length; i++)
                {
                    if (b.rings[i] == null) continue;
                    if (holes.Count == holeCount) holes.Add(new List<Vector2>(16));
                    List<Vector2> hole = holes[holeCount];
                    LoadRing(b.rings[i].p, hole);
                    double holeArea = SignedArea(hole);
                    if (hole.Count < 3 || Math.Abs(holeArea) < 0.5) continue;
                    if (holeArea > 0) hole.Reverse();   // holes must be clockwise
                    holeCount++;
                }
            }

            // Triangulate first: if the shape is bad this throws before anything was added.
            triangulator.Triangulate(outer, holes, holeCount, flatVertices, flatTriangles);

            float height = b.height_m;
            if (!(height >= MinHeight)) height = MinHeight;     // also catches NaN
            if (height > MaxHeight) height = MaxHeight;

            // Small brightness change per building from its baked seed, so neighbours differ.
            Color32 color = CategoryPalette.Scale(CategoryPalette.Building(b.category), 0.92f + 0.16f * ((b.seed & 0xFF) / 255f));

            AddWalls(outer, height, color, o, collider);
            for (int i = 0; i < holeCount; i++)
                AddWalls(holes[i], height, color, o, false);
            AddFlat(flatVertices, flatTriangles, height, color, o);
        }

        // One vertical quad per edge. With the inside on the left of each edge, the quad faces outwards.
        static void AddWalls(List<Vector2> ring, float height, Color32 color, ChunkMeshData o, bool collider)
        {
            int n = ring.Count;
            for (int i = 0; i < n; i++)
            {
                Vector2 a = ring[i], b = ring[(i + 1) % n];
                float dx = b.x - a.x, dy = b.y - a.y;
                float length = Mathf.Sqrt(dx * dx + dy * dy);
                if (length < 1e-4f) continue;

                // Fake sunlight baked into the colour: walls facing north-east are brighter.
                float nx = dy / length, ny = -dx / length;
                float shade = 0.60f + 0.28f * (0.5f + 0.5f * (nx * 0.6f + ny * 0.8f));
                Color32 wall = CategoryPalette.Scale(color, shade);

                Vector3 a0 = new Vector3(a.x, 0f, a.y), a1 = new Vector3(a.x, height, a.y);
                Vector3 b0 = new Vector3(b.x, 0f, b.y), b1 = new Vector3(b.x, height, b.y);

                int s = o.vertices.Count;
                o.vertices.Add(a0); o.vertices.Add(a1); o.vertices.Add(b1); o.vertices.Add(b0);
                o.colors.Add(wall); o.colors.Add(wall); o.colors.Add(wall); o.colors.Add(wall);
                o.triangles.Add(s); o.triangles.Add(s + 1); o.triangles.Add(s + 2);
                o.triangles.Add(s); o.triangles.Add(s + 2); o.triangles.Add(s + 3);

                if (collider)
                {
                    int c = o.colliderVertices.Count;
                    o.colliderVertices.Add(a0); o.colliderVertices.Add(a1); o.colliderVertices.Add(b1); o.colliderVertices.Add(b0);
                    o.colliderTriangles.Add(c); o.colliderTriangles.Add(c + 1); o.colliderTriangles.Add(c + 2);
                    o.colliderTriangles.Add(c); o.colliderTriangles.Add(c + 2); o.colliderTriangles.Add(c + 3);
                }
            }
        }

        // Flat triangles at one height, facing up. The triangulator gives counter-clockwise (x, y)
        // triangles; Unity needs the opposite order to face up, so the last two indices are swapped.
        static void AddFlat(List<Vector2> vertices, List<int> triangles, float y, Color32 color, ChunkMeshData o)
        {
            int start = o.vertices.Count;
            for (int i = 0; i < vertices.Count; i++)
            {
                o.vertices.Add(new Vector3(vertices[i].x, y, vertices[i].y));
                o.colors.Add(color);
            }
            for (int i = 0; i + 2 < triangles.Count; i += 3)
            {
                o.triangles.Add(start + triangles[i]);
                o.triangles.Add(start + triangles[i + 2]);
                o.triangles.Add(start + triangles[i + 1]);
            }
        }

        // ---------------------------------------------------------------- land

        void AddLand(LandRec land, int lod, ChunkMeshData o)
        {
            if (land.rings == null || land.rings.Length == 0 || land.rings[0] == null) return;
            LoadRing(land.rings[0].p, outer);
            double area = SignedArea(outer);
            if (outer.Count < 3 || Math.Abs(area) < 0.5) return;
            if (area < 0) outer.Reverse();

            int holeCount = 0;
            for (int i = 1; i < land.rings.Length; i++)
            {
                if (land.rings[i] == null) continue;
                if (holes.Count == holeCount) holes.Add(new List<Vector2>(16));
                List<Vector2> hole = holes[holeCount];
                LoadRing(land.rings[i].p, hole);
                double holeArea = SignedArea(hole);
                if (hole.Count < 3 || Math.Abs(holeArea) < 0.5) continue;
                if (holeArea > 0) hole.Reverse();
                holeCount++;
            }

            triangulator.Triangulate(outer, holes, holeCount, flatVertices, flatTriangles);
            int layer = land.kind == "water" ? LayerWater : land.kind == "industrial" ? LayerIndustrial : LayerPark;
            AddFlat(flatVertices, flatTriangles, LayerY(lod, layer), CategoryPalette.Land(land.kind), o);
        }

        // ---------------------------------------------------------------- roads

        // A ribbon: the centreline offset to the left and right by half the width, with mitred corners.
        void AddRoad(RoadRec road, int lod, float size, ChunkMeshData o)
        {
            float[] p = road.pts;
            if (p == null || p.Length < 4) return;
            float width = road.width > 0.5f ? road.width : 0.5f;
            if (lod >= 2 && width < Lod2MinRoadWidth) return;
            float half = width * 0.5f;

            line.Clear();
            for (int i = 0; i + 1 < p.Length; i += 2)
            {
                Vector2 point = new Vector2(p[i], p[i + 1]);
                if (line.Count > 0)
                {
                    Vector2 last = line[line.Count - 1];
                    float ddx = point.x - last.x, ddy = point.y - last.y;
                    if (ddx * ddx + ddy * ddy < 4e-4f) continue;
                }
                line.Add(point);
            }
            int n = line.Count;
            if (n < 2) return;

            // The baker cut the road exactly at the chunk border. Push such an end out by half a
            // width so the ribbon overlaps the neighbour's ribbon and no wedge-shaped gap appears.
            ExtendIfOnBorder(line, 0, 1, half, size);
            ExtendIfOnBorder(line, n - 1, n - 2, half, size);

            bool footway = road.cls == "footway";
            float y = LayerY(lod, footway ? LayerFootway : LayerRoad);
            Color32 color = footway ? CategoryPalette.Footway : CategoryPalette.Road;

            int start = o.vertices.Count;
            for (int i = 0; i < n; i++)
            {
                Vector2 cur = line[i];
                float inX, inY, outX, outY;
                if (i > 0) Direction(line[i - 1], cur, out inX, out inY); else Direction(cur, line[1], out inX, out inY);
                if (i < n - 1) Direction(cur, line[i + 1], out outX, out outY); else { outX = inX; outY = inY; }

                // Left-hand normals of the two segments; their average is the mitre direction.
                float n0x = -inY, n0y = inX, n1x = -outY, n1y = outX;
                float mx = n0x + n1x, my = n0y + n1y;
                float len = Mathf.Sqrt(mx * mx + my * my);
                float reach = half;
                if (len < 1e-3f) { mx = n0x; my = n0y; }
                else
                {
                    mx /= len; my /= len;
                    float cos = mx * n0x + my * n0y;
                    reach = half / (cos > 0.5f ? cos : 0.5f);      // limit very sharp corners
                }

                o.vertices.Add(new Vector3(cur.x + mx * reach, y, cur.y + my * reach));
                o.vertices.Add(new Vector3(cur.x - mx * reach, y, cur.y - my * reach));
                o.colors.Add(color);
                o.colors.Add(color);
            }
            for (int i = 0; i < n - 1; i++)
            {
                int l0 = start + 2 * i, r0 = l0 + 1, l1 = l0 + 2, r1 = l0 + 3;
                AddUpTriangle(o, l0, l1, r1);
                AddUpTriangle(o, l0, r1, r0);
            }
        }

        // On a tight bend the inner edge of a ribbon folds over itself and a triangle ends up
        // facing down, which would leave a hole. Turn such a triangle so it faces up again.
        static void AddUpTriangle(ChunkMeshData o, int a, int b, int c)
        {
            Vector3 va = o.vertices[a], vb = o.vertices[b], vc = o.vertices[c];
            float up = (vb.z - va.z) * (vc.x - va.x) - (vb.x - va.x) * (vc.z - va.z);
            if (up == 0f) return;
            o.triangles.Add(a);
            if (up > 0f) { o.triangles.Add(b); o.triangles.Add(c); }
            else { o.triangles.Add(c); o.triangles.Add(b); }
        }

        static void Direction(Vector2 from, Vector2 to, out float x, out float y)
        {
            x = to.x - from.x;
            y = to.y - from.y;
            float length = Mathf.Sqrt(x * x + y * y);
            if (length > 1e-6f) { x /= length; y /= length; }
            else { x = 1f; y = 0f; }
        }

        static void ExtendIfOnBorder(List<Vector2> points, int end, int neighbour, float distance, float size)
        {
            Vector2 e = points[end];
            bool onBorder = e.x <= BorderTolerance || e.x >= size - BorderTolerance
                         || e.y <= BorderTolerance || e.y >= size - BorderTolerance;
            if (!onBorder) return;
            float dx, dy;
            Direction(points[neighbour], e, out dx, out dy);
            points[end] = new Vector2(e.x + dx * distance, e.y + dy * distance);
        }

        // A disc where three or more roads meet, hiding the gaps between their ribbons.
        static void AddJunction(JunctionRec j, int lod, ChunkMeshData o)
        {
            if (!(j.r > 0f)) return;
            int segments = lod == 0 ? 16 : 8;
            float y = LayerY(lod, LayerJunction);
            int center = o.vertices.Count;
            o.vertices.Add(new Vector3(j.x, y, j.y));
            o.colors.Add(CategoryPalette.Road);
            for (int i = 0; i < segments; i++)
            {
                float angle = i * (2f * Mathf.PI / segments);
                o.vertices.Add(new Vector3(j.x + Mathf.Cos(angle) * j.r, y, j.y + Mathf.Sin(angle) * j.r));
                o.colors.Add(CategoryPalette.Road);
            }
            for (int i = 0; i < segments; i++)
            {
                o.triangles.Add(center);
                o.triangles.Add(center + 1 + (i + 1) % segments);
                o.triangles.Add(center + 1 + i);
            }
        }

        // ---------------------------------------------------------------- helpers

        // Copies x0, y0, x1, y1, ... into a list and removes what would break triangulation:
        // repeated points, a repeated closing point, points on a straight line (within 1 cm)
        // and needle-thin spikes where the outline runs out and straight back.
        static void LoadRing(float[] p, List<Vector2> ring)
        {
            ring.Clear();
            if (p == null) return;
            for (int i = 0; i + 1 < p.Length; i += 2)
                ring.Add(new Vector2(p[i], p[i + 1]));

            for (int i = ring.Count - 1; i >= 0 && ring.Count > 1; i--)
            {
                Vector2 a = ring[(i + ring.Count - 1) % ring.Count], b = ring[i];
                float dx = b.x - a.x, dy = b.y - a.y;
                if (dx * dx + dy * dy < 1e-4f) ring.RemoveAt(i);
            }

            bool changed = true;
            while (changed && ring.Count >= 3)
            {
                changed = false;
                for (int i = ring.Count - 1; i >= 0 && ring.Count >= 3; i--)
                {
                    int n = ring.Count;
                    Vector2 a = ring[(i + n - 1) % n], b = ring[i], c = ring[(i + 1) % n];
                    double abx = (double)b.x - a.x, aby = (double)b.y - a.y;
                    double bcx = (double)c.x - b.x, bcy = (double)c.y - b.y;
                    double acx = (double)c.x - a.x, acy = (double)c.y - a.y;
                    double cross = Math.Abs(abx * bcy - aby * bcx);
                    double ab = Math.Sqrt(abx * abx + aby * aby), bc = Math.Sqrt(bcx * bcx + bcy * bcy);
                    double ac = Math.Sqrt(acx * acx + acy * acy);

                    bool spike = abx * bcx + aby * bcy < 0 && cross < 0.02 * ab * bc;
                    bool straight = ac < 1e-2 || cross < 0.01 * ac;      // b is within 1 cm of the line a-c
                    if (spike || straight)
                    {
                        ring.RemoveAt(i);
                        changed = true;
                    }
                }
            }
        }

        // Positive for a counter-clockwise ring (x east, y north).
        static double SignedArea(List<Vector2> ring)
        {
            double sum = 0;
            for (int i = 0, n = ring.Count; i < n; i++)
            {
                Vector2 a = ring[i], b = ring[(i + 1) % n];
                sum += (double)a.x * b.y - (double)b.x * a.y;
            }
            return sum * 0.5;
        }

        static Bounds ComputeBounds(List<Vector3> vertices)
        {
            if (vertices.Count == 0) return new Bounds();
            Vector3 min = vertices[0], max = vertices[0];
            for (int i = 1; i < vertices.Count; i++)
            {
                Vector3 v = vertices[i];
                if (v.x < min.x) min.x = v.x; else if (v.x > max.x) max.x = v.x;
                if (v.y < min.y) min.y = v.y; else if (v.y > max.y) max.y = v.y;
                if (v.z < min.z) min.z = v.z; else if (v.z > max.z) max.z = v.z;
            }
            return new Bounds(new Vector3((min.x + max.x) * 0.5f, (min.y + max.y) * 0.5f, (min.z + max.z) * 0.5f),
                              new Vector3(max.x - min.x, max.y - min.y, max.z - min.z));
        }
    }
}
