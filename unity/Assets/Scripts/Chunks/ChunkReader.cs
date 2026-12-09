using System;
using System.IO;
using System.IO.Compression;
using System.Text;
using UnityEngine;

namespace Blackout.Chunks
{
    /// <summary>
    /// Turns the bytes of a chunk file (or an HTTP response) into a ChunkData object.
    /// It accepts gzip-compressed JSON and plain JSON, so both sources go through the same code.
    /// When the project later moves to a binary layout, add it here; nothing else has to change.
    /// Safe to call from a worker thread.
    /// </summary>
    public static class ChunkReader
    {
        public const int SupportedFormat = 1;

        public static ChunkData DecodeChunk(byte[] bytes)
        {
            ChunkData data = JsonUtility.FromJson<ChunkData>(ToJson(bytes));
            if (data == null || data.header == null)
                throw new InvalidDataException("Chunk has no header");
            if (data.header.format != SupportedFormat)
                throw new InvalidDataException("Unsupported chunk format " + data.header.format);
            if (data.header.chunk_size <= 0f) data.header.chunk_size = ChunkGrid.DefaultSize;
            if (data.buildings == null) data.buildings = new BuildingRec[0];
            if (data.roads == null) data.roads = new RoadRec[0];
            if (data.junctions == null) data.junctions = new JunctionRec[0];
            if (data.land == null) data.land = new LandRec[0];
            if (data.pois == null) data.pois = new PoiRec[0];
            return data;
        }

        public static Manifest DecodeManifest(byte[] bytes)
        {
            Manifest manifest = JsonUtility.FromJson<Manifest>(ToJson(bytes));
            if (manifest == null || manifest.play_area == null || manifest.chunks == null)
                throw new InvalidDataException("Manifest is empty or incomplete");
            if (manifest.format != SupportedFormat)
                throw new InvalidDataException("Unsupported manifest format " + manifest.format);
            if (manifest.play_area.chunk_size_m <= 0f) manifest.play_area.chunk_size_m = ChunkGrid.DefaultSize;
            return manifest;
        }

        public static bool IsGzip(byte[] bytes)
        {
            return bytes != null && bytes.Length > 2 && bytes[0] == 0x1F && bytes[1] == 0x8B;
        }

        static string ToJson(byte[] bytes)
        {
            if (bytes == null || bytes.Length == 0)
                throw new InvalidDataException("No data");
            if (IsGzip(bytes))
            {
                using (var input = new MemoryStream(bytes))
                using (var gzip = new GZipStream(input, CompressionMode.Decompress))
                using (var output = new MemoryStream(bytes.Length * 6))
                {
                    gzip.CopyTo(output);
                    return Decode(output.GetBuffer(), (int)output.Length);
                }
            }
            return Decode(bytes, bytes.Length);
        }

        static string Decode(byte[] buffer, int length)
        {
            int start = length >= 3 && buffer[0] == 0xEF && buffer[1] == 0xBB && buffer[2] == 0xBF ? 3 : 0;
            return Encoding.UTF8.GetString(buffer, start, length - start);
        }
    }
}
