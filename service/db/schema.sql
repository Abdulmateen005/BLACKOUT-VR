-- Project Blackout database schema
-- PostgreSQL 14+ with PostGIS 3+. All geometry is EPSG:32643 (UTM zone 43N), so 1 unit = 1 metre.
--
-- Safe to run more than once: every statement is "IF NOT EXISTS" or "ON CONFLICT DO NOTHING".
-- Run it with:  python -m pipeline.init_db        (also sets the play-area centre)
--          or:  psql -d blackout -f service/db/schema.sql
--
-- Tables NOT created here (the import tools create them, see docs/database-structure.md):
--   osm_point, osm_line, osm_polygon, osm_roads   by osm2pgsql  (raw OpenStreetMap)
--   ov_buildings, ov_places                       by geopandas  (raw Overture Maps)

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS hstore;

-- ---------------------------------------------------------------------------------------------
-- 1. Play area: one row. The centre in UTM metres is the origin (ox, oy) of the chunk grid.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS play_area (
    id                smallint         PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    name              text             NOT NULL,
    center_lat        double precision NOT NULL CHECK (center_lat BETWEEN 0 AND 84),
    center_lon        double precision NOT NULL CHECK (center_lon BETWEEN 72 AND 78),
    origin_x          double precision NOT NULL,
    origin_y          double precision NOT NULL,
    playable_radius_m double precision NOT NULL DEFAULT 2000 CHECK (playable_radius_m > 0),
    baked_radius_m    double precision NOT NULL DEFAULT 2500,
    chunk_size_m      double precision NOT NULL DEFAULT 256 CHECK (chunk_size_m > 0),
    updated_at        timestamptz      NOT NULL DEFAULT now(),
    CHECK (baked_radius_m >= playable_radius_m)
);

-- ---------------------------------------------------------------------------------------------
-- 2. Categories: the building types of guide section 4.2, with the height prior of Phase 4.
--    is_key = true means buildings of this category become points of interest.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS categories (
    name         text    PRIMARY KEY,
    height_min_m real    NOT NULL CHECK (height_min_m > 0),
    height_max_m real    NOT NULL,
    is_key       boolean NOT NULL DEFAULT false,
    CHECK (height_max_m >= height_min_m)
);

INSERT INTO categories (name, height_min_m, height_max_m, is_key) VALUES
    ('hospital',   10, 20, true),
    ('pharmacy',    4,  8, true),
    ('police',      5, 10, true),
    ('shop',        6, 15, true),
    ('mall',       15, 25, true),
    ('school',      5, 12, true),
    ('mosque',      8, 16, true),
    ('fuel',        4,  6, true),
    ('apartment',  10, 20, false),
    ('house',       4,  8, false),
    ('industrial',  6, 10, false),
    ('generic',     4,  9, false)
ON CONFLICT (name) DO NOTHING;

-- ---------------------------------------------------------------------------------------------
-- 3. Hybrid layer: the cleaned features the baker reads. One row = one feature in the game.
-- ---------------------------------------------------------------------------------------------

-- Buildings (guide section 4.2). A building belongs to the chunk that contains its centroid.
CREATE TABLE IF NOT EXISTS buildings (
    id         text     PRIMARY KEY,                     -- 'osm/w123', 'osm/r45', later 'ov/...'
    source     text     NOT NULL CHECK (source IN ('osm', 'overture', 'split', 'generated')),
    source_ref text     NOT NULL DEFAULT '',             -- id of the row in the raw table
    name       text     NOT NULL DEFAULT '',
    tags       jsonb    NOT NULL DEFAULT '{}'::jsonb,    -- original tags, for the QA map
    category   text     NOT NULL DEFAULT 'generic' REFERENCES categories (name),
    tier       smallint NOT NULL DEFAULT 6 CHECK (tier BETWEEN 0 AND 6),   -- 6 = default
    confidence real     NOT NULL DEFAULT 0.2 CHECK (confidence BETWEEN 0 AND 1),
    height_m   real     NOT NULL CHECK (height_m > 0 AND height_m <= 400),
    height_src text     NOT NULL CHECK (height_src IN ('tag', 'levels', 'prior', 'smoothed')),
    seed       bigint   NOT NULL CHECK (seed BETWEEN 0 AND 4294967295),   -- uint32
    enabled    boolean  NOT NULL DEFAULT true,           -- false = left out of the bake
    geom       geometry(Polygon, 32643) NOT NULL CHECK (ST_IsValid(geom)),
    centroid   geometry(Point, 32643) GENERATED ALWAYS AS (ST_Centroid(geom)) STORED
);
CREATE INDEX IF NOT EXISTS buildings_geom_gix     ON buildings USING gist (geom);
CREATE INDEX IF NOT EXISTS buildings_centroid_gix ON buildings USING gist (centroid);
CREATE INDEX IF NOT EXISTS buildings_category_ix  ON buildings (category, confidence);
CREATE INDEX IF NOT EXISTS buildings_source_ix    ON buildings (source);

-- Road centrelines. The baker cuts them exactly at chunk borders.
CREATE TABLE IF NOT EXISTS roads (
    id         text     PRIMARY KEY,                     -- 'osm/w123'
    source     text     NOT NULL DEFAULT 'osm',
    source_ref text     NOT NULL DEFAULT '',
    name       text     NOT NULL DEFAULT '',
    cls        text     NOT NULL CHECK (cls IN ('motorway', 'trunk', 'primary', 'secondary',
                                                'tertiary', 'residential', 'service', 'footway')),
    width_m    real     NOT NULL CHECK (width_m > 0),
    lanes      smallint NOT NULL DEFAULT 0 CHECK (lanes >= 0),             -- 0 = not tagged
    oneway     boolean  NOT NULL DEFAULT false,
    geom       geometry(LineString, 32643) NOT NULL
);
CREATE INDEX IF NOT EXISTS roads_geom_gix ON roads USING gist (geom);

-- Road nodes where three or more road ends meet. Unity draws a disc there.
CREATE TABLE IF NOT EXISTS road_junctions (
    id       text     PRIMARY KEY,                       -- 'j/<x in cm>_<y in cm>'
    degree   smallint NOT NULL CHECK (degree >= 3),
    radius_m real     NOT NULL CHECK (radius_m > 0),     -- largest half-width that meets here
    geom     geometry(Point, 32643) NOT NULL
);
CREATE INDEX IF NOT EXISTS road_junctions_geom_gix ON road_junctions USING gist (geom);

-- Land polygons. park, water and industrial are drawn; the others feed the classifier later.
CREATE TABLE IF NOT EXISTS land_areas (
    id         text PRIMARY KEY,                         -- 'osm/w123', 'osm/r45/2'
    source     text NOT NULL DEFAULT 'osm',
    source_ref text NOT NULL DEFAULT '',
    name       text NOT NULL DEFAULT '',
    kind       text NOT NULL CHECK (kind IN ('park', 'water', 'industrial',
                                             'residential', 'commercial', 'retail')),
    geom       geometry(Polygon, 32643) NOT NULL CHECK (ST_IsValid(geom))
);
CREATE INDEX IF NOT EXISTS land_areas_geom_gix ON land_areas USING gist (geom);
CREATE INDEX IF NOT EXISTS land_areas_kind_ix  ON land_areas (kind);

-- Points of interest for missions and the map (GET /pois later).
CREATE TABLE IF NOT EXISTS pois (
    id          text PRIMARY KEY,                        -- 'b/<building id>' or 'osm/n123'
    source      text NOT NULL DEFAULT 'osm',
    source_ref  text NOT NULL DEFAULT '',
    name        text NOT NULL DEFAULT '',
    category    text NOT NULL REFERENCES categories (name),
    confidence  real NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    building_id text REFERENCES buildings (id) ON DELETE SET NULL,
    geom        geometry(Point, 32643) NOT NULL
);
CREATE INDEX IF NOT EXISTS pois_geom_gix    ON pois USING gist (geom);
CREATE INDEX IF NOT EXISTS pois_category_ix ON pois (category, confidence);

-- ---------------------------------------------------------------------------------------------
-- 4. Hand-made data. No foreign key to buildings on purpose: re-importing the map must never
--    delete work a person typed in. The building ids are stable, so the link survives.
-- ---------------------------------------------------------------------------------------------

-- Tier 0 of the classifier: 30-50 landmarks and facilities with a category set by hand.
-- Give either the building id, or a point that lies inside the building.
CREATE TABLE IF NOT EXISTS landmark_overrides (
    id          serial PRIMARY KEY,
    building_id text   UNIQUE,
    geom        geometry(Point, 32643),
    name        text   NOT NULL DEFAULT '',
    category    text   NOT NULL REFERENCES categories (name),
    note        text   NOT NULL DEFAULT '',
    CHECK (building_id IS NOT NULL OR geom IS NOT NULL)
);

-- Ground truth 1: buildings counted by hand on satellite imagery, per street segment and side.
CREATE TABLE IF NOT EXISTS gt_street_counts (
    segment_id  text    NOT NULL,
    side        text    NOT NULL CHECK (side IN ('left', 'right')),
    street_name text    NOT NULL DEFAULT '',
    area_type   text    NOT NULL CHECK (area_type IN ('planned_suburb', 'mid_density',
                            'dense_old_city', 'commercial_strip', 'near_landmark', 'poorly_mapped_edge')),
    hand_count  integer NOT NULL CHECK (hand_count >= 0),
    counted_by  text    NOT NULL DEFAULT '',
    counted_on  date,
    method_note text    NOT NULL DEFAULT '',
    geom        geometry(LineString, 32643) NOT NULL,
    PRIMARY KEY (segment_id, side)
);
CREATE INDEX IF NOT EXISTS gt_street_counts_geom_gix ON gt_street_counts USING gist (geom);

-- Ground truth 2: the true category of 100-150 key buildings, labelled by hand.
CREATE TABLE IF NOT EXISTS gt_building_labels (
    building_id   text PRIMARY KEY,
    true_category text NOT NULL REFERENCES categories (name),
    labeled_by    text NOT NULL DEFAULT '',
    labeled_on    date,
    note          text NOT NULL DEFAULT ''
);

-- ---------------------------------------------------------------------------------------------
-- 5. Chunk index: what the baker wrote. The manifest.json is generated from these two tables.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bake_runs (
    baker_version  integer     PRIMARY KEY CHECK (baker_version >= 0),
    format         smallint    NOT NULL,
    status         text        NOT NULL CHECK (status IN ('running', 'complete', 'failed')),
    settings       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    chunks_total   integer     NOT NULL DEFAULT 0,
    chunks_baked   integer     NOT NULL DEFAULT 0,       -- written in the last run
    chunks_skipped integer     NOT NULL DEFAULT 0,       -- unchanged in the last run
    manifest_sha256 text       NOT NULL DEFAULT '',
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz
);

CREATE TABLE IF NOT EXISTS chunks (
    baker_version integer     NOT NULL REFERENCES bake_runs (baker_version) ON DELETE CASCADE,
    cx            integer     NOT NULL,
    cy            integer     NOT NULL,
    geom          geometry(Polygon, 32643) NOT NULL,     -- the 256 m square of this chunk
    file          text        NOT NULL,                  -- 'c_<cx>_<cy>.json.gz'
    bytes         integer     NOT NULL,                  -- size of the file on disk
    sha256        text        NOT NULL,                  -- hash of the uncompressed JSON
    input_hash    text        NOT NULL,                  -- hash of every input row and setting
    n_buildings   integer     NOT NULL,
    n_roads       integer     NOT NULL,
    n_junctions   integer     NOT NULL,
    n_land        integer     NOT NULL,
    n_pois        integer     NOT NULL,
    bake_ms       real        NOT NULL DEFAULT 0,
    baked_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (baker_version, cx, cy)
);
CREATE INDEX IF NOT EXISTS chunks_geom_gix ON chunks USING gist (geom);

-- ---------------------------------------------------------------------------------------------
-- 6. Game state written through the service (Phase 6): saves and telemetry.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS saves (
    player     text        PRIMARY KEY,
    version    integer     NOT NULL DEFAULT 1,
    state      jsonb       NOT NULL DEFAULT '{}'::jsonb,   -- keyed by building id
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS telemetry (
    id            bigserial   PRIMARY KEY,
    ts            timestamptz NOT NULL DEFAULT now(),
    session_id    text        NOT NULL DEFAULT '',
    build_version text        NOT NULL DEFAULT '',
    mode          text        NOT NULL DEFAULT 'files' CHECK (mode IN ('files', 'service')),
    frame_ms      real,
    chunk_load_ms real,
    memory_mb     real,
    extra         jsonb       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS telemetry_ts_ix      ON telemetry (ts);
CREATE INDEX IF NOT EXISTS telemetry_session_ix ON telemetry (session_id);

-- ---------------------------------------------------------------------------------------------
-- 7. Helper view: which chunk each building belongs to (same formula as the baker and Unity).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE VIEW building_chunks AS
SELECT b.id,
       floor((ST_X(b.centroid) - p.origin_x) / p.chunk_size_m)::integer AS cx,
       floor((ST_Y(b.centroid) - p.origin_y) / p.chunk_size_m)::integer AS cy
FROM buildings b
CROSS JOIN play_area p;
