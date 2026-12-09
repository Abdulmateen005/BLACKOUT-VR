using System;
using System.Collections.Generic;
using UnityEngine;

namespace Blackout.Gen
{
    /// <summary>
    /// Turns a polygon with optional holes into triangles (ear clipping).
    /// Holes are first joined to the outline by a "bridge" edge, which gives one ring without
    /// holes; that ring is then cut into triangles one ear at a time.
    /// Pure maths with no Unity objects, so it can run on a worker thread. One instance per thread.
    /// It throws InvalidOperationException on a shape it cannot handle; the caller skips that
    /// building and logs its id (guide Phase 2, "Watch out").
    /// </summary>
    public sealed class Triangulator
    {
        const double Eps = 1e-9;

        readonly List<int> holeOrder = new List<int>();
        readonly List<Vector2> spliced = new List<Vector2>();
        int[] prev = new int[64];
        int[] next = new int[64];
        bool[] reflex = new bool[64];

        /// <param name="outer">Outline, counter-clockwise, first point not repeated.</param>
        /// <param name="holes">Holes, clockwise, first point not repeated. May be null.</param>
        /// <param name="holeCount">How many entries of <paramref name="holes"/> to use.</param>
        /// <param name="vertices">Output: the points the triangles refer to.</param>
        /// <param name="triangles">Output: three indices per triangle, counter-clockwise in (x, y).</param>
        public void Triangulate(List<Vector2> outer, List<List<Vector2>> holes, int holeCount,
                                List<Vector2> vertices, List<int> triangles)
        {
            vertices.Clear();
            triangles.Clear();
            if (outer.Count < 3) throw new InvalidOperationException("outline has fewer than 3 points");
            if (CrossesItself(outer)) throw new InvalidOperationException("outline crosses itself");
            for (int h = 0; holes != null && h < holeCount; h++)
                if (CrossesItself(holes[h])) throw new InvalidOperationException("hole outline crosses itself");
            vertices.AddRange(outer);

            if (holes != null && holeCount > 0)
            {
                // Join holes starting with the one that reaches furthest east.
                holeOrder.Clear();
                for (int h = 0; h < holeCount; h++) holeOrder.Add(h);
                holeOrder.Sort((a, b) => MaxX(holes[b]).CompareTo(MaxX(holes[a])));
                for (int k = 0; k < holeOrder.Count; k++)
                    JoinHole(vertices, holes, holeOrder, k);
            }

            ClipEars(vertices, triangles);
        }

        // True when two edges of the ring that are not neighbours cross each other.
        static bool CrossesItself(List<Vector2> ring)
        {
            int n = ring.Count;
            for (int i = 0; i < n; i++)
            {
                Vector2 a = ring[i], b = ring[(i + 1) % n];
                for (int j = i + 2; j < n; j++)
                {
                    if (i == 0 && j == n - 1) continue;      // these two edges share the first point
                    Vector2 c = ring[j], d = ring[(j + 1) % n];
                    double d1 = Cross(a, b, c), d2 = Cross(a, b, d), d3 = Cross(c, d, a), d4 = Cross(c, d, b);
                    if (((d1 > Eps && d2 < -Eps) || (d1 < -Eps && d2 > Eps)) &&
                        ((d3 > Eps && d4 < -Eps) || (d3 < -Eps && d4 > Eps))) return true;
                }
            }
            return false;
        }

        static float MaxX(List<Vector2> ring)
        {
            float best = float.NegativeInfinity;
            for (int i = 0; i < ring.Count; i++) if (ring[i].x > best) best = ring[i].x;
            return best;
        }

        // > 0 when a, b, c turn left (counter-clockwise), < 0 when they turn right.
        static double Cross(Vector2 a, Vector2 b, Vector2 c)
        {
            return ((double)b.x - a.x) * ((double)c.y - a.y) - ((double)b.y - a.y) * ((double)c.x - a.x);
        }

        static bool Same(Vector2 a, Vector2 b)
        {
            return a.x == b.x && a.y == b.y;
        }

        void JoinHole(List<Vector2> ring, List<List<Vector2>> holes, List<int> order, int k)
        {
            List<Vector2> hole = holes[order[k]];
            if (hole.Count < 3) return;

            int m = 0;
            for (int i = 1; i < hole.Count; i++) if (hole[i].x > hole[m].x) m = i;
            Vector2 start = hole[m];

            // Nearest ring point that the hole point can "see": the bridge must leave both points
            // towards the inside of the polygon and must not cross any edge.
            int best = -1;
            double bestDist = double.MaxValue;
            for (int i = 0; i < ring.Count; i++)
            {
                Vector2 target = ring[i];
                double dx = (double)target.x - start.x, dy = (double)target.y - start.y;
                double dist = dx * dx + dy * dy;
                if (dist >= bestDist || dist < Eps) continue;
                if (!InCone(ring, i, start)) continue;
                if (!InCone(hole, m, target)) continue;
                if (Blocked(start, target, ring)) continue;
                bool blocked = false;
                for (int j = k; j < order.Count && !blocked; j++)
                    blocked = Blocked(start, target, holes[order[j]]);
                if (blocked) continue;
                best = i;
                bestDist = dist;
            }
            if (best < 0) throw new InvalidOperationException("could not connect a hole to the outline");

            // ring[0..best], hole[m], hole[m+1], ..., hole[m] again, ring[best] again, rest of ring.
            spliced.Clear();
            for (int i = 0; i <= best; i++) spliced.Add(ring[i]);
            for (int i = 0; i <= hole.Count; i++) spliced.Add(hole[(m + i) % hole.Count]);
            for (int i = best; i < ring.Count; i++) spliced.Add(ring[i]);
            ring.Clear();
            ring.AddRange(spliced);
        }

        // True when the direction from ring[i] to q points into the polygon at corner ring[i].
        // The inside is on the left of every edge (outline counter-clockwise, holes clockwise).
        static bool InCone(List<Vector2> ring, int i, Vector2 q)
        {
            int n = ring.Count;
            Vector2 a0 = ring[(i + n - 1) % n], a = ring[i], a1 = ring[(i + 1) % n];
            if (Cross(a, a1, a0) >= 0)   // convex corner
                return Cross(a, q, a0) > Eps && Cross(q, a, a1) > Eps;
            return !(Cross(a, q, a1) >= -Eps && Cross(q, a, a0) >= -Eps);
        }

        // True when the segment p-q touches or crosses an edge of the ring that does not end at p or q.
        static bool Blocked(Vector2 p, Vector2 q, List<Vector2> ring)
        {
            int n = ring.Count;
            for (int i = 0; i < n; i++)
            {
                Vector2 a = ring[i], b = ring[(i + 1) % n];
                if (Same(a, p) || Same(a, q) || Same(b, p) || Same(b, q)) continue;
                double d1 = Cross(p, q, a), d2 = Cross(p, q, b), d3 = Cross(a, b, p), d4 = Cross(a, b, q);
                if (((d1 > Eps && d2 < -Eps) || (d1 < -Eps && d2 > Eps)) &&
                    ((d3 > Eps && d4 < -Eps) || (d3 < -Eps && d4 > Eps))) return true;
                if (Math.Abs(d1) <= Eps && Between(p, q, a)) return true;
                if (Math.Abs(d2) <= Eps && Between(p, q, b)) return true;
                if (Math.Abs(d3) <= Eps && Between(a, b, p)) return true;
                if (Math.Abs(d4) <= Eps && Between(a, b, q)) return true;
            }
            return false;
        }

        // For c on the line through a and b: is c within the segment a-b?
        static bool Between(Vector2 a, Vector2 b, Vector2 c)
        {
            return Math.Min(a.x, b.x) <= c.x && c.x <= Math.Max(a.x, b.x)
                && Math.Min(a.y, b.y) <= c.y && c.y <= Math.Max(a.y, b.y);
        }

        void ClipEars(List<Vector2> v, List<int> triangles)
        {
            int n = v.Count;
            if (prev.Length < n)
            {
                int size = Math.Max(n, prev.Length * 2);
                prev = new int[size];
                next = new int[size];
                reflex = new bool[size];
            }
            for (int i = 0; i < n; i++)
            {
                prev[i] = (i + n - 1) % n;
                next[i] = (i + 1) % n;
            }
            for (int i = 0; i < n; i++) reflex[i] = Cross(v[prev[i]], v[i], v[next[i]]) < Eps;

            int remaining = n;
            int cursor = 0;
            while (remaining > 3)
            {
                // Look for an ear: a convex corner whose triangle contains no other point.
                int ear = -1;
                int i = cursor;
                for (int tried = 0; tried < remaining; tried++, i = next[i])
                {
                    if (reflex[i]) continue;
                    if (IsEar(v, i)) { ear = i; break; }
                }

                if (ear < 0)
                {
                    // No ear: drop a point that lies on a straight line or repeats its neighbour.
                    i = cursor;
                    for (int tried = 0; tried < remaining; tried++, i = next[i])
                    {
                        if (Math.Abs(Cross(v[prev[i]], v[i], v[next[i]])) <= 1e-7) { ear = i; break; }
                    }
                    if (ear < 0) throw new InvalidOperationException("outline could not be cut into triangles");
                }
                else
                {
                    triangles.Add(prev[ear]);
                    triangles.Add(ear);
                    triangles.Add(next[ear]);
                }

                int p = prev[ear], nx = next[ear];
                next[p] = nx;
                prev[nx] = p;
                remaining--;
                reflex[p] = Cross(v[prev[p]], v[p], v[next[p]]) < Eps;
                reflex[nx] = Cross(v[prev[nx]], v[nx], v[next[nx]]) < Eps;
                cursor = nx;
            }

            int a = cursor, b = next[a], c = next[b];
            if (Cross(v[a], v[b], v[c]) > Eps)
            {
                triangles.Add(a);
                triangles.Add(b);
                triangles.Add(c);
            }
        }

        bool IsEar(List<Vector2> v, int i)
        {
            Vector2 a = v[prev[i]], b = v[i], c = v[next[i]];
            // Only corners that turn inwards can lie inside the candidate triangle.
            for (int j = next[next[i]]; j != prev[i]; j = next[j])
            {
                if (!reflex[j]) continue;
                Vector2 q = v[j];
                if (Same(q, a) || Same(q, b) || Same(q, c)) continue;
                if (Cross(a, b, q) >= -Eps && Cross(b, c, q) >= -Eps && Cross(c, a, q) >= -Eps) return false;
            }
            return true;
        }
    }
}
