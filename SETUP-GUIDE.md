# Project Blackout: database structure and the new map loader

This replaces `OsmMapLoader_ModelLibraryOnly.cs`. Nothing was copied from it. The new loader follows the implementation guide (v3.0): the map is prepared once on the PC, stored in PostGIS, cut into 256 m chunk files, and Unity only loads the chunks near the player.

All code is in `docs/blackout-vr-files/`, laid out exactly like the repository. The step-by-step instructions are at the end.

## 1. What was written, and the assumptions

### The script files

"The map loader" in the guide is not one script. It is a small chain, and each link is one file:

```
OpenStreetMap file -> osm2pgsql -> raw tables -> load_osm.py -> project tables -> bake.py -> chunk files -> Unity
```

| File (repo path) | What it does |
|---|---|
| `service/db/schema.sql` | Creates every table, index and the view. Safe to run again. |
| `pipeline/config.py` | Settings (database URL, chunk size, radii, default centre). |
| `pipeline/init_db.py` | Runs `schema.sql` and stores the play-area centre. |
| `pipeline/load_osm.py` | Turns the raw OpenStreetMap tables into buildings, roads, junctions, land areas and POIs. All decisions (category, height, seed, road width) are made here. |
| `pipeline/seed_sample.py` | Fills the tables with a small made-up town, so everything can be tested before the real import. |
| `pipeline/bake.py` | The baker: cuts the database into chunk files and writes the manifest. |
| `pipeline/chunkio.py`, `pipeline/manifest.py` | Chunk file format, hashing, manifest writing and checking. |
| `service/main.py` | FastAPI service: `/health`, `/manifest`, `/chunk/{cx}/{cy}` (gzip, ETag). |
| `unity/Assets/Scripts/Chunks/ChunkManager.cs` | The sliding window: decides which chunks to load, at which detail, and unloads the rest. |
| `unity/Assets/Scripts/Chunks/IChunkSource.cs`, `FileChunkSource.cs`, `HttpChunkSource.cs` | Where chunks come from: files inside the build, or the service. |
| `unity/Assets/Scripts/Chunks/ChunkReader.cs`, `ChunkData.cs`, `ChunkGrid.cs` | Reading a chunk file, the record classes, chunk maths. |
| `unity/Assets/Scripts/Gen/ChunkBuilder.cs` | Builds the mesh of one chunk (buildings, roads, junctions, land) on a worker thread, at three levels of detail. |
| `unity/Assets/Scripts/Gen/Triangulator.cs`, `ChunkMeshData.cs`, `CategoryPalette.cs` | Roof triangulation (with courtyards), mesh buffers, greybox colours. |
| `unity/Assets/Scripts/Gameplay/SimplePlayer.cs` | Desktop first-person controller for testing. |
| `unity/Assets/Scripts/Debug/DebugOverlay.cs` | On-screen FPS, chunk states, timings (F3). |
| `unity/Assets/Resources/BlackoutVertexColor.shader` | The one shader: unlit vertex colours. |
| `unity/Assets/StreamingAssets/baked/v0/` | The sample town, already baked (16 chunks), so Unity works before you have a database. |
| `tests/` | 35 automatic tests. |
| `requirements.txt` | Python packages. |

This covers guide Phase 1 (OSM part) and Phase 2 (schema, baker, service, chunk reader, builder, chunk manager, debug overlay, test controller).

### Assumptions

1. **Play-area centre.** The guide leaves the centre to the team. I used latitude 31.5204, longitude 74.3587 (the default of the old loader) and named it "Lahore centre (provisional)". Change it with one command (section 5, step 9).
2. **OpenStreetMap only, for now.** Overture, conflation, the classification tiers 2 to 5, block splitting, infill and height smoothing are later guide phases. The tables already have the columns they need (`source`, `tier`, `confidence`, `height_src`).
3. **Categories today** come from tier 0 (your own landmark list), tier 1 (OSM tags) and the default `generic`. On the real Lahore data that leaves 922 of 1448 buildings `generic`, which is expected until Phase 4.
4. **Height ranges** for hospital, shop, mall, school, mosque, apartment, house and industrial are the guide's. The ranges for pharmacy, police, fuel and generic are mine.
5. **Chunk files are gzip JSON** named `c_{cx}_{cy}.json.gz`. The guide says `.bin`; the manifest lists the file names, so the format can change later without touching the chunk manager.
6. **Unity:** any LTS from 2021.3 to Unity 6, built-in or URP. Files mode reads from `StreamingAssets` with normal file access, which works in the Editor and in Windows builds. A standalone Quest (Android) build needs service mode or an extra copy step; that belongs to the VR phase.
7. **The repository root is the working folder** for every Python command.

## 2. The database structure

One PostgreSQL database named `blackout` with the PostGIS and hstore extensions.

**Every geometry column uses SRID 32643** (UTM zone 43N). One unit is one metre, east is +x, north is +y. Coordinates in the database are absolute UTM values (around x 439000, y 3487000). The baker subtracts the play-area origin, so chunk files and Unity use small numbers.

There are two groups of tables.

### Raw tables (made by tools, never edited)

| Table | Made by | Contents |
|---|---|---|
| `osm_point`, `osm_line`, `osm_polygon`, `osm_roads` | osm2pgsql | OpenStreetMap as imported. Tags are in an hstore column `tags`, geometry in `way`. |
| `ov_buildings`, `ov_places` | Phase 3 | Overture data. Not created yet. |

`schema.sql` does not create these. If an import goes wrong you delete and re-import them; the project tables are rebuilt from them.

### Project tables (created by `schema.sql`)

**`play_area`** (always exactly one row)

| Column | Type | Meaning |
|---|---|---|
| `id` | smallint, PK, must be 1 | |
| `name` | text | Name of the centre |
| `center_lat`, `center_lon` | double precision | Centre in degrees |
| `origin_x`, `origin_y` | double precision | The same point in SRID 32643, rounded to 1 cm. This is (0, 0) in Unity. |
| `playable_radius_m` | double precision | 2000 |
| `baked_radius_m` | double precision | 2500 |
| `chunk_size_m` | double precision | 256 |
| `updated_at` | timestamptz | |

**`categories`** (12 rows, filled by `schema.sql`)

| Column | Type | Meaning |
|---|---|---|
| `name` | text, PK | hospital, pharmacy, police, shop, mall, school, mosque, fuel, apartment, house, industrial, generic |
| `height_min_m`, `height_max_m` | real | Height range used when a building has no height |
| `is_key` | boolean | True for the eight gameplay categories |

**`buildings`** (one row per building)

| Column | Type | Meaning |
|---|---|---|
| `id` | text, PK | Stable id: `osm/w123` (way), `osm/r45` (relation), `osm/r45/2` (second part) |
| `source` | text | `osm`, `overture`, `split` or `generated` |
| `source_ref` | text | Id of the row in the raw table |
| `name` | text | |
| `tags` | jsonb | Original tags, kept for the QA map |
| `category` | text, FK to `categories` | |
| `tier` | smallint 0 to 6 | Which rule decided the category. 0 = your landmark list, 1 = tags, 6 = default |
| `confidence` | real 0 to 1 | |
| `height_m` | real | |
| `height_src` | text | `tag`, `levels`, `prior` or `smoothed` |
| `seed` | bigint (0 to 4294967295) | Fixed random seed, derived from the id |
| `enabled` | boolean | False = left out of the bake |
| `geom` | geometry(Polygon, 32643) | Footprint, must be valid |
| `centroid` | geometry(Point, 32643) | Calculated automatically from `geom` |

Indexes: GiST on `geom`, GiST on `centroid`, B-tree on `(category, confidence)`, B-tree on `source`.

**`roads`**

| Column | Type | Meaning |
|---|---|---|
| `id` | text, PK | `osm/w123` |
| `source`, `source_ref`, `name` | text | |
| `cls` | text | motorway, trunk, primary, secondary, tertiary, residential, service, footway |
| `width_m` | real | Lanes x 3.2 m when the lanes are tagged, else the guide's width per class |
| `lanes` | smallint | 0 = not tagged |
| `oneway` | boolean | |
| `geom` | geometry(LineString, 32643) | Centre line |

Index: GiST on `geom`.

**`road_junctions`** (points where three or more road arms meet)

| Column | Type | Meaning |
|---|---|---|
| `id` | text, PK | `j/<x in cm>_<y in cm>` |
| `degree` | smallint | Number of road arms, at least 3 |
| `radius_m` | real | Half of the widest road that meets here |
| `geom` | geometry(Point, 32643) | |

Index: GiST on `geom`.

**`land_areas`**

| Column | Type | Meaning |
|---|---|---|
| `id` | text, PK | |
| `source`, `source_ref`, `name` | text | |
| `kind` | text | park, water, industrial, residential, commercial, retail |
| `geom` | geometry(Polygon, 32643) | Must be valid |

Indexes: GiST on `geom`, B-tree on `kind`. Only park, water and industrial are drawn; the other kinds are kept for the classifier in Phase 4.

**`pois`** (points of interest for gameplay)

| Column | Type | Meaning |
|---|---|---|
| `id` | text, PK | `b/<building id>` or `osm/n123` |
| `source`, `source_ref`, `name` | text | |
| `category` | text, FK to `categories` | |
| `confidence` | real | |
| `building_id` | text, FK to `buildings`, may be empty | |
| `geom` | geometry(Point, 32643) | |

Indexes: GiST on `geom`, B-tree on `(category, confidence)`.

**`landmark_overrides`** (tier 0: your hand-checked landmarks; they win over everything)

| Column | Type | Meaning |
|---|---|---|
| `id` | serial, PK | |
| `building_id` | text, unique, may be empty | The building to override, or |
| `geom` | geometry(Point, 32643), may be empty | a point inside the building |
| `name` | text | |
| `category` | text, FK to `categories` | |
| `note` | text | |

It has no foreign key to `buildings` on purpose, so the list survives a re-import.

**`gt_street_counts`, `gt_building_labels`** (ground truth for the evaluation in Phase 3 and 4)

- `gt_street_counts`: PK `(segment_id, side)`, `street_name`, `area_type` (the guide's six area types), `hand_count`, `counted_by`, `counted_on`, `method_note`, `geom` LineString. GiST on `geom`.
- `gt_building_labels`: PK `building_id`, `true_category`, `labeled_by`, `labeled_on`, `note`.

**`bake_runs`** (one row per baker version)

`baker_version` integer PK, `format`, `status` (running, complete, failed), `settings` jsonb, `chunks_total`, `chunks_baked`, `chunks_skipped`, `manifest_sha256`, `started_at`, `finished_at`.

**`chunks`** (one row per baked chunk)

| Column | Type | Meaning |
|---|---|---|
| `baker_version` | integer, FK to `bake_runs` | |
| `cx`, `cy` | integer | Chunk coordinate. PK is `(baker_version, cx, cy)` |
| `geom` | geometry(Polygon, 32643) | The 256 m square |
| `file` | text | `c_<cx>_<cy>.json.gz` |
| `bytes` | integer | File size |
| `sha256` | text | Hash of the chunk content |
| `input_hash` | text | Hash of every database row that went into the chunk |
| `n_buildings`, `n_roads`, `n_junctions`, `n_land`, `n_pois` | integer | Counts |
| `bake_ms`, `baked_at` | real, timestamptz | |

Index: GiST on `geom`.

**`saves`, `telemetry`** (used from Phase 6 on; created now so the schema is complete)

- `saves`: `player` text PK, `version`, `state` jsonb, `updated_at`.
- `telemetry`: `id` bigserial PK, `ts`, `session_id`, `build_version`, `mode` (files or service), `frame_ms`, `chunk_load_ms`, `memory_mb`, `extra` jsonb. B-tree on `ts` and on `session_id`.

**View `building_chunks`**: `id`, `cx`, `cy` for every building. Handy for queries such as "which chunk is this building in".

### How chunks relate to the database

Chunks are not stored in the database. They are calculated from it.

- The grid starts at the play-area origin: `cx = floor((x - origin_x) / 256)`, `cy = floor((y - origin_y) / 256)`. Negative values are normal.
- **A building belongs to the one chunk that contains its centroid.** It is never cut, so it never appears twice.
- **Roads and land areas are cut exactly at the chunk border.** Each piece goes into its chunk; the pieces meet at the same point on both sides.
- Junctions and POIs go into the chunk that contains the point.
- The baked region is every chunk that touches the 2500 m circle: 332 chunks.
- The baker (`bake.py`) does this per chunk: read the rows of that chunk with the spatial indexes, subtract the chunk's corner so coordinates are 0 to 256, write `data/baked/v<version>/c_<cx>_<cy>.json.gz`, and record the chunk in the `chunks` table.
- `manifest.json` in the same folder is a copy of the `chunks` table for that version, plus the play area. Unity and the service read only the manifest and the chunk files. They never talk to the database.
- **Rebaking is cheap.** The baker hashes all input rows of a chunk (`input_hash`). If the hash did not change, the chunk is skipped. Change one building and only its chunk is written again.
- **The result is deterministic.** Heights and seeds are stored in the database, nothing random happens in the baker or in Unity. Baking in any order or in parallel gives byte-identical files (tested).

### What is inside one chunk file

```
header     format, baker_version, cx, cy, chunk_size, counts
buildings  id, name, category, tier, confidence, source, height_m, height_src, seed,
           rings (outline first, then courtyards; x,y pairs), lod2 (simplified outline)
roads      id, name, cls, width, lanes, oneway, pts (x,y pairs)
junctions  id, x, y, r
land       id, kind, rings
pois       id, name, category, confidence, building_id, x, y
```

Coordinates are metres from the chunk's south-west corner, rounded to 1 cm. In Unity, x is east, z is north, and the chunk object sits at `(cx * 256, 0, cy * 256)`.

## 3. Where this differs from the guide, and why

| Guide | Here | Why |
|---|---|---|
| Chunk file `.bin` | gzip JSON `.json.gz` | Readable while debugging; Unity reads it with its built-in JSON reader. Real Lahore is 419 KB in total, so size is not a problem yet. |
| Baker reads about 100 m of context around a chunk | Not needed | Categories, heights and junctions are decided for the whole map in `load_osm.py`, so a chunk never depends on its neighbours. |
| `UnityWebRequest` for service mode | `HttpClient` | Runs on a worker thread and is the same code path as file reading. |
| Colliders baked off the main thread | Assigned on the main thread, one chunk per frame, only for nearby chunks | The off-thread API differs between Unity versions. Measure first; `DebugOverlay` shows the time. |
| Priority queue | A short list that is re-sorted when the player moves | Simpler, and the list has at most a few dozen entries. |
| Alembic migrations, Docker, CI | Not yet | One `schema.sql` that can be run again is enough until Phase 6. |
| geopandas, shapely, sqlalchemy | Only `psycopg2` | Fewer things to install on Windows. The geometry work is done by PostGIS. |
| osmium to cut out Lahore | `osm2pgsql --bbox` | One tool fewer to install on Windows. Both ways were tested and give identical chunk files. |

## 4. What was tested and what was not

Tested on a Linux machine with PostgreSQL 16, PostGIS 3.4, Python 3.12 and osm2pgsql 1.11:

- `schema.sql` runs, and runs a second time without errors.
- **35 automatic tests pass** (16 without a database, 19 against PostGIS). They cover: every building in exactly one chunk, roads cut at borders without losing length and meeting on both sides, land cut without losing area, skipping unchanged chunks, rebaking only the changed chunk, identical files for any baking order, the service's ETag and gzip behaviour.
- **Real Lahore data, end to end:** the Geofabrik Pakistan file was imported and baked: 1448 buildings, 2736 roads, 3349 junctions, 137 land areas, 703 POIs, giving 332 chunks (419 KB) in under one second. A second bake skipped all 332.
- **All Unity scripts compile** with 0 errors and 0 warnings against the real UnityEngine libraries of 2021.3, 2022.3, 6000.0 and 6000.3, with the old input system and with the new Input System package.
- **The Unity logic was run outside Unity** (chunk reading, triangulation, mesh building, file and HTTP sources) on every chunk of the sample town and of real Lahore, at all three levels of detail: 205,889 checks pass, 0 shapes skipped, and the HTTP source correctly reuses its cache (304 answers) against the running service. This found and fixed two real defects: a 1 cm spike in one real building outline that gave a wrong roof, and road triangles facing down on tight bends.

Not tested, because there is no Unity Editor and no Windows machine here:

- Opening the project in the Unity Editor, the shader compiling, Play mode, frame times, colliders, VR.
- Unity's own JSON reader (`JsonUtility`). The run above used a stand-in. The file format was designed around its known limits (no nested arrays), but the first Play is the real test.
- The PowerShell commands below were not run on Windows, and osm2pgsql was run on Linux, not Windows.
- A Quest (Android) build.

If something fails in Unity, the Console message and the `DebugOverlay` text are what to send back.

## 5. Step by step (PowerShell in VS Code)

Run every command from the repository folder unless a step says otherwise. Replace `YOURPASSWORD` and the paths with yours.

### Part A: see the sample town in Unity (no database needed)

1. If you do not have a Unity project yet: in Unity Hub create a new 3D (URP) project named `unity`, with the `BLACKOUT-VR` folder as location. If Unity Hub complains that the folder exists, delete the empty `unity` folder first.

2. Copy the new files into the repository. If you saved them in Downloads:

```powershell
cd C:\path\to\BLACKOUT-VR
Copy-Item -Path "$HOME\Downloads\blackout-vr-files\*" -Destination . -Recurse -Force
```

3. Open the project in Unity and wait until it finishes importing. The Console should show no red errors.

4. In a new scene:
   - Right-click in the Hierarchy, Create Empty, name it `World`. Set its position to 0, 0, 0.
   - With `World` selected, Add Component `Chunk Manager`, then Add Component `Debug Overlay`.
   - Select `Main Camera`, Add Component `Simple Player`.

5. Press Play. A small grey town appears. W A S D to walk, mouse to look, Shift to run, F to fly, Esc to free the mouse, F3 to hide the numbers.

### Part B: Python and the database

6. Install Python 3.11 or newer (python.org) and PostgreSQL (postgresql.org, Windows installer). At the end of the PostgreSQL installer, start Stack Builder and install **PostGIS** under Spatial Extensions. Remember the password you set for the user `postgres`.

7. Create the Python environment:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If the second line is blocked, run this once and try again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

8. Create the database (change `16` to your PostgreSQL version; it asks for the password):

```powershell
& "C:\Program Files\PostgreSQL\16\bin\psql.exe" -U postgres -c "CREATE DATABASE blackout"
```

9. Tell the scripts where the database is, then create the tables. The first line must be repeated in every new terminal window.

```powershell
$env:BLACKOUT_DB_URL = "postgresql://postgres:YOURPASSWORD@localhost:5432/blackout"
python -m pipeline.init_db
```

It prints "Tables are ready" and a bounding box; you need the box in step 11. To use a different centre later:

```powershell
python -m pipeline.init_db --lat 31.5204 --lon 74.3587 --name "Your landmark"
```

Use a password without `@`, `:` or `/`, because those characters break the address.

### Part C: real Lahore

10. Download `pakistan-latest.osm.pbf` from https://download.geofabrik.de/asia/pakistan.html into `data\raw`. Download osm2pgsql for Windows from https://osm2pgsql.org/doc/install/windows.html and unzip it, for example to `C:\osm2pgsql-bin`.

11. Import the area (one line; use the bounding box that step 9 printed; takes about two minutes). `default.style` is a file inside the osm2pgsql zip:

```powershell
$env:PGPASSWORD = "YOURPASSWORD"
& "C:\osm2pgsql-bin\osm2pgsql.exe" -d blackout -U postgres -H localhost --slim --hstore-all -E 32643 --prefix osm -S "C:\osm2pgsql-bin\default.style" --bbox 74.32709,31.49345,74.39031,31.54735 data\raw\pakistan-latest.osm.pbf
```

12. Build the project tables, then bake:

```powershell
python -m pipeline.load_osm
python -m pipeline.bake --version 1
```

The first prints how many buildings and roads were loaded. The second ends with "332 baked, 0 unchanged, 0 failed".

13. Copy the result into Unity and press Play again. Unity picks the newest version by itself.

```powershell
Copy-Item -Path data\baked\v1 -Destination unity\Assets\StreamingAssets\baked\ -Recurse -Force
```

After any change in the database, repeat steps 12 and 13. Only the changed chunks are written again.

### Part D: service mode (optional)

14. Start the service and leave the terminal open:

```powershell
python -m uvicorn service.main:app --port 8000
```

Open http://127.0.0.1:8000/health in a browser; it should say `"status":"ok"`. In Unity, select `World` and set Mode to `Service` on the Chunk Manager, then press Play. Stop the service with Ctrl+C.

### Part E: run the tests

15. Tests that do not need a database:

```powershell
python -m pytest tests -q
```

Expected: `16 passed, 19 skipped`.

16. All tests. They use a separate database whose name must end in `_test`, because they delete its tables:

```powershell
& "C:\Program Files\PostgreSQL\16\bin\psql.exe" -U postgres -c "CREATE DATABASE blackout_test"
$env:BLACKOUT_TEST_DB_URL = "postgresql://postgres:YOURPASSWORD@localhost:5432/blackout_test"
python -m pytest tests -q
```

Expected: `35 passed`.

### Before you commit

Do not commit `.venv`, `data\raw`, `data\interim` or Unity's `Library` folder. Add them to `.gitignore` first.
