using System;

namespace Blackout.Chunks
{
    // The chunk file format (version 1), exactly as the baker writes it.
    // Field names must match the JSON keys because JsonUtility maps them by name.
    // All coordinates are metres relative to the south-west corner of the chunk:
    // x = east, y = north. In Unity that becomes (x, height, y).

    [Serializable]
    public class ChunkHeader
    {
        public int format;
        public int baker_version;
        public int cx;
        public int cy;
        public float chunk_size;
        public int n_buildings;
        public int n_roads;
        public int n_junctions;
        public int n_land;
        public int n_pois;
    }

    /// <summary>One closed outline, stored open: x0, y0, x1, y1, ... (first point not repeated).</summary>
    [Serializable]
    public class RingRec
    {
        public float[] p;
    }

    [Serializable]
    public class BuildingRec
    {
        public string id;
        public string name;
        public string category;
        public int tier;
        public float confidence;
        public string source;
        public float height_m;
        public string height_src;
        public uint seed;
        /// <summary>rings[0] is the outer outline (counter-clockwise), the rest are holes (clockwise).</summary>
        public RingRec[] rings;
        /// <summary>Simplified outer outline (about 2 m tolerance) for the far-away LOD2 mesh.</summary>
        public float[] lod2;
    }

    [Serializable]
    public class RoadRec
    {
        public string id;
        public string name;
        public string cls;
        public float width;
        public int lanes;
        public bool oneway;
        /// <summary>Centreline x0, y0, x1, y1, ... already cut at the chunk border.</summary>
        public float[] pts;
    }

    /// <summary>A road node where three or more road ends meet. Drawn as a disc of radius r.</summary>
    [Serializable]
    public class JunctionRec
    {
        public string id;
        public float x;
        public float y;
        public float r;
    }

    [Serializable]
    public class LandRec
    {
        public string id;
        public string kind;
        public RingRec[] rings;
    }

    [Serializable]
    public class PoiRec
    {
        public string id;
        public string name;
        public string category;
        public float confidence;
        public string building_id;
        public float x;
        public float y;
    }

    [Serializable]
    public class ChunkData
    {
        public ChunkHeader header;
        public BuildingRec[] buildings;
        public RoadRec[] roads;
        public JunctionRec[] junctions;
        public LandRec[] land;
        public PoiRec[] pois;
    }

    [Serializable]
    public class ManifestPlayArea
    {
        public string name;
        public int srid;
        public double center_lat;
        public double center_lon;
        public double origin_x;
        public double origin_y;
        public float playable_radius_m;
        public float baked_radius_m;
        public float chunk_size_m;
    }

    [Serializable]
    public class ManifestChunk
    {
        public int cx;
        public int cy;
        public string file;
        public int bytes;
        public string sha256;
        public int n_buildings;
        public int n_roads;
        public int n_junctions;
        public int n_land;
        public int n_pois;
    }

    [Serializable]
    public class Manifest
    {
        public int format;
        public int baker_version;
        public ManifestPlayArea play_area;
        public int chunk_count;
        public ManifestChunk[] chunks;
    }
}
