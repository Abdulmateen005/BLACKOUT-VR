using UnityEngine;

namespace Blackout.Chunks
{
    /// <summary>
    /// Chunk grid maths (guide section 4.1 and appendix A5). The play-area centre is the Unity
    /// origin, so a world position is already "metres from the centre": x = east, z = north.
    /// </summary>
    public static class ChunkGrid
    {
        public const float DefaultSize = 256f;

        public static Vector2Int ChunkOf(Vector3 worldPosition, float size)
        {
            return new Vector2Int(Mathf.FloorToInt(worldPosition.x / size), Mathf.FloorToInt(worldPosition.z / size));
        }

        /// <summary>World position of the south-west corner of a chunk.</summary>
        public static Vector3 Origin(Vector2Int chunk, float size)
        {
            return new Vector3(chunk.x * size, 0f, chunk.y * size);
        }

        public static Vector3 Center(Vector2Int chunk, float size)
        {
            return new Vector3((chunk.x + 0.5f) * size, 0f, (chunk.y + 0.5f) * size);
        }

        /// <summary>Horizontal distance from a position to the nearest edge of a chunk (0 inside it).</summary>
        public static float DistanceToChunk(Vector3 worldPosition, Vector2Int chunk, float size)
        {
            float minX = chunk.x * size, minZ = chunk.y * size;
            float dx = Mathf.Max(Mathf.Max(minX - worldPosition.x, worldPosition.x - (minX + size)), 0f);
            float dz = Mathf.Max(Mathf.Max(minZ - worldPosition.z, worldPosition.z - (minZ + size)), 0f);
            return Mathf.Sqrt(dx * dx + dz * dz);
        }
    }
}
