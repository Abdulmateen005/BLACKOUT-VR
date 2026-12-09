using System.Collections.Generic;
using UnityEngine;

namespace Blackout.Gen
{
    /// <summary>
    /// The result of building one chunk: plain lists that a worker thread can fill.
    /// The main thread copies them into a Mesh. Objects are reused through ChunkMeshDataPool.
    /// </summary>
    public sealed class ChunkMeshData
    {
        public int lod;
        public readonly List<Vector3> vertices = new List<Vector3>(4096);
        public readonly List<Color32> colors = new List<Color32>(4096);
        public readonly List<int> triangles = new List<int>(8192);

        /// <summary>Walls only, for the collider of an LOD0 chunk. Empty for other levels.</summary>
        public readonly List<Vector3> colliderVertices = new List<Vector3>(1024);
        public readonly List<int> colliderTriangles = new List<int>(2048);

        public Bounds bounds;
        public int buildingCount;
        /// <summary>"id: reason" for every building or land polygon that could not be built.</summary>
        public readonly List<string> skipped = new List<string>();

        public void Clear()
        {
            lod = 0;
            vertices.Clear();
            colors.Clear();
            triangles.Clear();
            colliderVertices.Clear();
            colliderTriangles.Clear();
            skipped.Clear();
            buildingCount = 0;
            bounds = new Bounds();
        }
    }

    /// <summary>Thread-safe pool, so loading and unloading chunks does not create garbage.</summary>
    public sealed class ChunkMeshDataPool
    {
        readonly Stack<ChunkMeshData> free = new Stack<ChunkMeshData>();

        public ChunkMeshData Rent()
        {
            lock (free)
            {
                if (free.Count > 0) return free.Pop();
            }
            return new ChunkMeshData();
        }

        public void Return(ChunkMeshData data)
        {
            if (data == null) return;
            data.Clear();
            lock (free)
            {
                if (free.Count < 8) free.Push(data);
            }
        }
    }
}
