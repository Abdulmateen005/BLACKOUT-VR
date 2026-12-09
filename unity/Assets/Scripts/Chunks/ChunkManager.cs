using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using Blackout.Gen;
using UnityEngine;
using UnityEngine.Rendering;
using Debug = UnityEngine.Debug;

namespace Blackout.Chunks
{
    public enum ChunkSourceMode { Files, Service }

    /// <summary>Chunk lifecycle of guide section 7.2. A chunk that is not loaded has no state.</summary>
    public enum ChunkState { Requested, Reading, Building, MeshReady, Active, Rebuilding, Failed }

    /// <summary>
    /// The sliding window (guide section 7): keeps the chunks around the player loaded at the
    /// right level of detail and releases the rest.
    ///
    ///   every frame:  find the player's chunk; when it changed or every 0.25 s, Plan()
    ///                 StartJobs()   read + mesh building on dedicated worker threads, nearest first
    ///                 ApplyReady()  upload finished meshes on the main thread, within a time budget
    ///
    /// The workers are our own threads (ChunkWorkerPool), not the .NET thread pool: in the Unity
    /// Editor the shared pool is also used by the Editor itself and can make a job wait seconds.
    ///
    /// Put this component on one empty GameObject at position (0, 0, 0).
    /// </summary>
    [DisallowMultipleComponent]
    public sealed class ChunkManager : MonoBehaviour
    {
        public static ChunkManager Instance { get; private set; }

        [Header("Where chunks come from")]
        [Tooltip("Files = chunk files inside StreamingAssets (offline). Service = the FastAPI service over HTTP.")]
        public ChunkSourceMode mode = ChunkSourceMode.Files;
        [Tooltip("Files mode: folder inside Assets/StreamingAssets that contains v0, v1, ...")]
        public string bakedFolder = "baked";
        [Tooltip("Files mode: baker version to load. -1 = the newest one found.")]
        public int bakerVersion = -1;
        [Tooltip("Service mode: address of the chunk service.")]
        public string serviceUrl = "http://127.0.0.1:8000";
        public float serviceTimeoutSeconds = 5f;

        [Header("Player")]
        [Tooltip("The object the window follows. Empty = the main camera.")]
        public Transform player;

        [Header("Window around the player (metres, to the nearest edge of a chunk)")]
        public float lod0Distance = 150f;
        public float lod1Distance = 300f;
        public float lod2Distance = 500f;
        [Tooltip("Loaded chunks are kept up to this distance, so walking back and forth does not reload them.")]
        public float unloadDistance = 600f;
        [Tooltip("Chunk data is read ahead of the player up to this distance.")]
        public float prefetchDistance = 700f;
        [Tooltip("A chunk gets more detail at the ring edge and loses it this many metres later.")]
        public float hysteresis = 20f;
        [Tooltip("Chunks in the direction of travel are loaded as if they were this much closer.")]
        public float forwardBonus = 150f;

        [Header("Budgets")]
        public int maxConcurrentJobs = 2;
        [Tooltip("More jobs are allowed while the first chunks load at start-up.")]
        public int startupConcurrentJobs = 4;
        [Tooltip("Main-thread time per frame for uploading finished meshes.")]
        public float applyBudgetMs = 3f;
        public float planInterval = 0.25f;
        [Tooltip("Parsed chunks kept in memory after unloading or prefetching.")]
        public int dataCacheSize = 48;
        public int maxRetries = 2;
        public float retryDelaySeconds = 2f;

        [Header("Rendering")]
        [Tooltip("Empty = a material with the Blackout/VertexColor shader is created.")]
        public Material chunkMaterial;
        [Tooltip("Ground and wall colliders for LOD0 chunks, so the player can walk and is blocked by buildings.")]
        public bool buildColliders = true;

        // ------------------------------------------------------------ state for other scripts

        /// <summary>True once the 3 x 3 chunks around the player are built. Give control to the player then.</summary>
        public bool IsReady { get; private set; }
        public event Action FirstRingReady;
        public string Status { get; private set; }
        public string SourceDescription { get { return source != null ? source.Description : "-"; } }
        public int BakerVersion { get { return manifest != null ? manifest.baker_version : -1; } }
        public float ChunkSize { get { return size; } }
        public float PlayableRadius { get { return manifest != null ? manifest.play_area.playable_radius_m : 0f; } }
        public int LoadedChunks { get { return loaded.Count; } }
        public int PendingJobs { get { return pending.Count + prefetchWanted.Count; } }
        public int RunningJobs { get { return Volatile.Read(ref running); } }
        public int CachedChunks { get { return cache.Count; } }
        public int TotalTriangles { get; private set; }
        public int SkippedShapes { get; private set; }
        public int FailedLoads { get; private set; }
        public float LastReadMs { get; private set; }
        public float LastDecodeMs { get; private set; }
        public float LastBuildMs { get; private set; }
        public float LastUploadMs { get; private set; }
        public float MaxUploadMs { get; private set; }
        public float LastColliderMs { get; private set; }
        public float SecondsToFirstRing { get; private set; }
        /// <summary>One line with the start-up timeline, set when the first ring is ready. Empty before.</summary>
        public string StartupReport { get; private set; }

        // ------------------------------------------------------------ internals

        const int StageReading = 0, StageBuilding = 1, StageDone = 2;

        sealed class ChunkView
        {
            public GameObject go;
            public MeshFilter filter;
            public Mesh mesh;
            public BoxCollider ground;
            public MeshCollider walls;
            public Mesh wallMesh;
        }

        sealed class Job
        {
            public Vector2Int coord;
            public ManifestChunk entry;
            public ChunkData data;
            public int lod;                 // -1 = prefetch: read and parse only
            public bool withCollider;
            public volatile int stage;
            public ChunkMeshData mesh;
            public Exception error;
            public float readMs, decodeMs, buildMs;
            public long queuedTicks;
            public float waitMs;            // time between Launch() and a worker picking the job up
        }

        sealed class Chunk
        {
            public Vector2Int coord;
            public ManifestChunk entry;
            public int lod = -1;            // level on screen; -1 = ground-only placeholder
            public int targetLod;
            public Job job;
            public bool queued;
            public ChunkData data;
            public ChunkView view;
            public int triangles;
            public int failures;
            public float retryAt;
            public bool failed;             // gave up; stays a placeholder until it is unloaded
            public bool colliderPending;

            public ChunkState State
            {
                get
                {
                    if (job != null)
                    {
                        if (lod >= 0) return ChunkState.Rebuilding;
                        int stage = job.stage;
                        return stage == StageReading ? ChunkState.Reading
                             : stage == StageBuilding ? ChunkState.Building : ChunkState.MeshReady;
                    }
                    if (failed) return ChunkState.Failed;
                    return lod >= 0 ? ChunkState.Active : ChunkState.Requested;
                }
            }
        }

        IChunkSource source;
        Manifest manifest;
        Task<byte[]> manifestTask;
        float manifestRetryAt;
        float size = ChunkGrid.DefaultSize;
        float startedAt;

        readonly Dictionary<Vector2Int, ManifestChunk> index = new Dictionary<Vector2Int, ManifestChunk>();
        readonly Dictionary<Vector2Int, Chunk> loaded = new Dictionary<Vector2Int, Chunk>();
        readonly List<Chunk> pending = new List<Chunk>();
        readonly List<Chunk> unloadList = new List<Chunk>();
        readonly List<Vector2Int> prefetchWanted = new List<Vector2Int>();
        readonly HashSet<Vector2Int> prefetching = new HashSet<Vector2Int>();
        readonly Dictionary<Vector2Int, ChunkData> cache = new Dictionary<Vector2Int, ChunkData>();
        readonly ConcurrentQueue<Job> done = new ConcurrentQueue<Job>();
        readonly Queue<Chunk> colliderQueue = new Queue<Chunk>();
        readonly Stack<ChunkView> viewPool = new Stack<ChunkView>();
        readonly ChunkMeshDataPool meshPool = new ChunkMeshDataPool();
        readonly HashSet<string> reportedSkips = new HashSet<string>();
        readonly Stopwatch applyWatch = new Stopwatch();
        CancellationTokenSource cancel;
        ChunkWorkerPool workers;
        int running;

        // Start-up timeline for StartupReport (main thread only).
        float manifestReadyAt = -1f, firstApplyAt = -1f, worstStartupFrame, startupMainMs, waitSumMs, waitMaxMs, readMaxMs, decodeMaxMs, buildMaxMs;
        int startupFrames, appliedJobs;
        readonly Stopwatch startupWatch = new Stopwatch();

        Mesh placeholderMesh;
        Material ownedMaterial;

        Vector2Int lastChunk = new Vector2Int(int.MinValue, int.MinValue);
        float planTimer;
        Vector3 lastPosition, velocity, travelDirection;
        bool hasLastPosition, moving;

        // ------------------------------------------------------------ Unity messages

        void Awake()
        {
            Instance = this;
            startedAt = Time.realtimeSinceStartup;
            cancel = new CancellationTokenSource();
            Status = "starting";
        }

        void Start()
        {
            if (player == null && Camera.main != null) player = Camera.main.transform;
            if (player == null) Debug.LogWarning("ChunkManager: no player assigned and no main camera found.");

            if (chunkMaterial == null)
            {
                Shader shader = Resources.Load<Shader>("BlackoutVertexColor");
                if (shader == null) shader = Shader.Find("Blackout/VertexColor");
                if (shader == null)
                {
                    Debug.LogError("ChunkManager: shader Blackout/VertexColor not found. "
                                   + "Put BlackoutVertexColor.shader in Assets/Resources/.");
                    shader = Shader.Find("Sprites/Default");
                }
                ownedMaterial = new Material(shader);
                ownedMaterial.name = "Blackout chunks (runtime)";
                chunkMaterial = ownedMaterial;
            }

            try
            {
                if (mode == ChunkSourceMode.Files)
                    source = new FileChunkSource(Path.Combine(Application.streamingAssetsPath, bakedFolder), bakerVersion);
                else
                    source = new HttpChunkSource(serviceUrl, Path.Combine(Application.temporaryCachePath, "blackout-chunks"),
                                                 serviceTimeoutSeconds);
                workers = new ChunkWorkerPool(Mathf.Max(1, Mathf.Max(maxConcurrentJobs, startupConcurrentJobs)), "Blackout chunk worker");
                RequestManifest();
            }
            catch (Exception e)
            {
                Status = "ERROR: " + e.Message;
                Debug.LogError("ChunkManager: " + e.Message);
            }
        }

        void Update()
        {
            if (!IsReady)
            {
                float frame = Time.unscaledDeltaTime;
                startupFrames++;
                if (frame > worstStartupFrame) worstStartupFrame = frame;
            }

            if (manifest == null)
            {
                PollManifest();
                return;
            }
            if (player == null) return;

            Vector3 position = player.position;
            if (!IsReady) startupWatch.Restart();
            TrackTravel(position);

            Vector2Int playerChunk = ChunkGrid.ChunkOf(position, size);
            planTimer += Time.unscaledDeltaTime;
            if (playerChunk != lastChunk || planTimer >= planInterval)
            {
                Plan(position);
                lastChunk = playerChunk;
                planTimer = 0f;
            }

            StartJobs(position);
            ApplyReady(position, IsReady ? applyBudgetMs : applyBudgetMs * 4f);
            ApplyColliders(IsReady ? 1 : int.MaxValue);

            if (!IsReady)
            {
                startupMainMs += (float)startupWatch.Elapsed.TotalMilliseconds;
                CheckFirstRing(playerChunk);
            }
        }

        void OnDestroy()
        {
            if (cancel != null) cancel.Cancel();
            foreach (Chunk chunk in loaded.Values) DestroyView(chunk.view);
            while (viewPool.Count > 0) DestroyView(viewPool.Pop());
            loaded.Clear();
            if (placeholderMesh != null) Destroy(placeholderMesh);
            if (ownedMaterial != null) Destroy(ownedMaterial);
            if (workers != null) workers.Dispose();
            if (source != null) source.Dispose();
            if (cancel != null) cancel.Dispose();
            if (Instance == this) Instance = null;
        }

        // ------------------------------------------------------------ public helpers

        /// <summary>Keeps a position inside the playable radius (the invisible wall at the edge of the map).</summary>
        public Vector3 ClampToPlayArea(Vector3 position)
        {
            float radius = PlayableRadius - 2f;
            if (manifest == null || radius <= 0f) return position;
            float distance = Mathf.Sqrt(position.x * position.x + position.z * position.z);
            if (distance <= radius) return position;
            float scale = radius / distance;
            return new Vector3(position.x * scale, position.y, position.z * scale);
        }

        /// <summary>State and level of detail of a chunk; false when the chunk is not loaded.</summary>
        public bool TryGetChunk(Vector2Int coord, out ChunkState state, out int lod)
        {
            Chunk chunk;
            if (loaded.TryGetValue(coord, out chunk))
            {
                state = chunk.State;
                lod = chunk.lod;
                return true;
            }
            state = ChunkState.Requested;
            lod = -1;
            return false;
        }

        /// <summary>Baked data of a loaded chunk (buildings, roads, points of interest) for gameplay code.</summary>
        public bool TryGetChunkData(Vector2Int coord, out ChunkData data)
        {
            Chunk chunk;
            data = loaded.TryGetValue(coord, out chunk) ? chunk.data : null;
            return data != null;
        }

        /// <summary>Counts for the debug overlay.</summary>
        public void CountChunks(out int lod0, out int lod1, out int lod2, out int placeholders, out int failed)
        {
            lod0 = lod1 = lod2 = placeholders = failed = 0;
            foreach (Chunk chunk in loaded.Values)
            {
                if (chunk.failed) failed++;
                if (chunk.lod == 0) lod0++;
                else if (chunk.lod == 1) lod1++;
                else if (chunk.lod == 2) lod2++;
                else placeholders++;
            }
        }

        // ------------------------------------------------------------ manifest

        void RequestManifest()
        {
            Status = "reading manifest";
            var result = new TaskCompletionSource<byte[]>();
            CancellationToken token = cancel.Token;
            IChunkSource reader = source;
            manifestTask = result.Task;
            workers.Enqueue(() =>
            {
                try { result.SetResult(reader.ReadManifestAsync(token).GetAwaiter().GetResult()); }
                catch (Exception e) { result.SetException(e); }
            });
        }

        void PollManifest()
        {
            if (source == null) return;
            if (manifestTask == null)
            {
                if (Time.unscaledTime >= manifestRetryAt) RequestManifest();
                return;
            }
            if (!manifestTask.IsCompleted) return;

            try
            {
                if (manifestTask.IsFaulted) throw manifestTask.Exception.GetBaseException();
                if (manifestTask.IsCanceled) throw new OperationCanceledException("manifest request was cancelled");
                Manifest parsed = ChunkReader.DecodeManifest(manifestTask.Result);

                size = parsed.play_area.chunk_size_m;
                index.Clear();
                for (int i = 0; i < parsed.chunks.Length; i++)
                    index[new Vector2Int(parsed.chunks[i].cx, parsed.chunks[i].cy)] = parsed.chunks[i];

                var ground = new ChunkMeshData();
                ChunkBuilder.AddGround(size, ground);
                placeholderMesh = new Mesh();
                placeholderMesh.name = "chunk placeholder";
                placeholderMesh.SetVertices(ground.vertices);
                placeholderMesh.SetColors(ground.colors);
                placeholderMesh.SetTriangles(ground.triangles, 0, true);

                manifest = parsed;
                manifestReadyAt = Time.realtimeSinceStartup - startedAt;
                Status = "ok";
                Debug.Log("ChunkManager: manifest v" + parsed.baker_version + " with " + parsed.chunks.Length
                          + " chunks from " + source.Description + " after "
                          + (Time.realtimeSinceStartup - startedAt).ToString("F2") + " s");
            }
            catch (Exception e)
            {
                // Keep trying: in service mode the service may simply not be running yet.
                Status = "ERROR: " + e.Message + " (retrying)";
                Debug.LogWarning("ChunkManager: could not read the manifest from " + source.Description + ": " + e.Message);
                manifestTask = null;
                manifestRetryAt = Time.unscaledTime + 3f;
            }
        }

        // ------------------------------------------------------------ planning

        void TrackTravel(Vector3 position)
        {
            float dt = Time.unscaledDeltaTime;
            if (hasLastPosition && dt > 1e-5f)
            {
                Vector3 v = (position - lastPosition) / dt;
                v.y = 0f;
                velocity = Vector3.Lerp(velocity, v, Mathf.Clamp01(dt * 4f));
            }
            lastPosition = position;
            hasLastPosition = true;
            float speed = velocity.magnitude;
            moving = speed > 0.5f;
            travelDirection = moving ? velocity / speed : Vector3.zero;
        }

        // 1 = straight ahead of the player, -1 = straight behind, 0 = not moving or to the side.
        float Ahead(Vector2Int coord, Vector3 position)
        {
            if (!moving) return 0f;
            Vector3 to = ChunkGrid.Center(coord, size) - position;
            to.y = 0f;
            float length = to.magnitude;
            return length < 1e-3f ? 0f : Vector3.Dot(to / length, travelDirection);
        }

        // Lower = sooner. Distance, minus a bonus for chunks in the direction of travel.
        float Priority(Vector2Int coord, Vector3 position)
        {
            return ChunkGrid.DistanceToChunk(position, coord, size) - forwardBonus * Mathf.Max(0f, Ahead(coord, position));
        }

        // Level of detail for a distance. A chunk gains detail at the ring edge but only loses it
        // "hysteresis" metres further out, so standing on an edge does not make it flip.
        int LodFor(float distance, int currentLod)
        {
            int lod = distance <= lod0Distance ? 0 : distance <= lod1Distance ? 1 : 2;
            if (currentLod >= 0 && lod > currentLod)
            {
                float edge = currentLod == 0 ? lod0Distance : lod1Distance;
                if (distance <= edge + hysteresis) lod = currentLod;
            }
            return lod;
        }

        void Plan(Vector3 position)
        {
            Vector2Int center = ChunkGrid.ChunkOf(position, size);
            int range = Mathf.CeilToInt(Mathf.Max(prefetchDistance, unloadDistance) / size) + 1;

            // Prefetching into a full cache is only useful for chunks nearer than the farthest cached one.
            float farthestCached = 0f;
            if (cache.Count >= dataCacheSize)
                foreach (Vector2Int key in cache.Keys)
                    farthestCached = Mathf.Max(farthestCached, ChunkGrid.DistanceToChunk(position, key, size));

            prefetchWanted.Clear();
            for (int dy = -range; dy <= range; dy++)
            {
                for (int dx = -range; dx <= range; dx++)
                {
                    var coord = new Vector2Int(center.x + dx, center.y + dy);
                    ManifestChunk entry;
                    if (!index.TryGetValue(coord, out entry)) continue;      // never ask for chunks that were not baked

                    float distance = ChunkGrid.DistanceToChunk(position, coord, size);
                    Chunk chunk;
                    if (!loaded.TryGetValue(coord, out chunk))
                    {
                        if (distance <= lod2Distance)
                        {
                            chunk = AddChunk(coord, entry);
                        }
                        else
                        {
                            if (distance <= prefetchDistance && Ahead(coord, position) >= 0f
                                && !cache.ContainsKey(coord) && !prefetching.Contains(coord)
                                && (cache.Count < dataCacheSize || distance < farthestCached))
                                prefetchWanted.Add(coord);
                            continue;
                        }
                    }

                    if (distance > unloadDistance) continue;                 // unloaded below
                    chunk.targetLod = LodFor(distance, chunk.lod);
                    if (chunk.job == null && !chunk.queued && !chunk.failed && chunk.lod != chunk.targetLod
                        && Time.unscaledTime >= chunk.retryAt)
                    {
                        chunk.queued = true;
                        pending.Add(chunk);
                    }
                }
            }

            unloadList.Clear();
            foreach (Chunk chunk in loaded.Values)
                if (ChunkGrid.DistanceToChunk(position, chunk.coord, size) > unloadDistance)
                    unloadList.Add(chunk);
            for (int i = 0; i < unloadList.Count; i++) Unload(unloadList[i], position);
        }

        Chunk AddChunk(Vector2Int coord, ManifestChunk entry)
        {
            var chunk = new Chunk();
            chunk.coord = coord;
            chunk.entry = entry;
            chunk.view = RentView(coord);
            loaded.Add(coord, chunk);
            return chunk;
        }

        void Unload(Chunk chunk, Vector3 position)
        {
            loaded.Remove(chunk.coord);
            if (chunk.data != null) PutInCache(chunk.coord, chunk.data, position);
            TotalTriangles -= chunk.triangles;
            chunk.job = null;               // a running job finishes on its own; its result is dropped
            chunk.colliderPending = false;
            chunk.data = null;
            ReturnView(chunk.view);
            chunk.view = null;
        }

        // The cache keeps the chunks nearest to the player.
        void PutInCache(Vector2Int coord, ChunkData data, Vector3 position)
        {
            if (dataCacheSize <= 0) return;
            if (!cache.ContainsKey(coord) && cache.Count >= dataCacheSize)
            {
                Vector2Int farthest = coord;
                float farthestDistance = ChunkGrid.DistanceToChunk(position, coord, size);
                foreach (Vector2Int key in cache.Keys)
                {
                    float d = ChunkGrid.DistanceToChunk(position, key, size);
                    if (d > farthestDistance) { farthestDistance = d; farthest = key; }
                }
                if (farthest == coord) return;
                cache.Remove(farthest);
            }
            cache[coord] = data;
        }

        // ------------------------------------------------------------ jobs (worker threads)

        void StartJobs(Vector3 position)
        {
            int limit = Mathf.Max(1, IsReady ? maxConcurrentJobs : Mathf.Max(maxConcurrentJobs, startupConcurrentJobs));
            while (Volatile.Read(ref running) < limit)
            {
                Chunk best = null;
                float bestPriority = float.MaxValue;
                for (int i = pending.Count - 1; i >= 0; i--)
                {
                    Chunk chunk = pending[i];
                    Chunk current;
                    bool valid = loaded.TryGetValue(chunk.coord, out current) && current == chunk
                                 && chunk.job == null && chunk.lod != chunk.targetLod;
                    if (!valid)
                    {
                        chunk.queued = false;
                        pending.RemoveAt(i);
                        continue;
                    }
                    if (prefetching.Contains(chunk.coord)) continue;    // its data is already on the way
                    float priority = Priority(chunk.coord, position);
                    if (!IsReady && InFirstRing(chunk.coord, position)) priority -= 100000f;     // the gate waits for these
                    if (priority < bestPriority) { bestPriority = priority; best = chunk; }
                }

                if (best != null)
                {
                    pending.Remove(best);
                    best.queued = false;
                    StartChunkJob(best);
                    continue;
                }

                // Nothing visible is waiting: use the free slot to read ahead.
                if (!IsReady || prefetchWanted.Count == 0) break;
                int pick = 0;
                bestPriority = float.MaxValue;
                for (int i = 0; i < prefetchWanted.Count; i++)
                {
                    float priority = Priority(prefetchWanted[i], position);
                    if (priority < bestPriority) { bestPriority = priority; pick = i; }
                }
                Vector2Int coord = prefetchWanted[pick];
                prefetchWanted.RemoveAt(pick);
                ManifestChunk entry;
                if (loaded.ContainsKey(coord) || !index.TryGetValue(coord, out entry)) continue;
                prefetching.Add(coord);
                Launch(new Job { coord = coord, entry = entry, lod = -1 });
            }
        }

        bool InFirstRing(Vector2Int coord, Vector3 position)
        {
            Vector2Int center = ChunkGrid.ChunkOf(position, size);
            return Mathf.Abs(coord.x - center.x) <= 1 && Mathf.Abs(coord.y - center.y) <= 1;
        }

        void StartChunkJob(Chunk chunk)
        {
            if (chunk.data == null)
            {
                ChunkData cached;
                if (cache.TryGetValue(chunk.coord, out cached))
                {
                    chunk.data = cached;
                    cache.Remove(chunk.coord);
                }
            }
            var job = new Job
            {
                coord = chunk.coord, entry = chunk.entry, data = chunk.data,
                lod = chunk.targetLod, withCollider = buildColliders,
            };
            chunk.job = job;
            Launch(job);
        }

        void Launch(Job job)
        {
            Interlocked.Increment(ref running);
            job.queuedTicks = Stopwatch.GetTimestamp();
            workers.Enqueue(() => RunJob(job));
        }

        // Runs on one of our worker threads: read (file or service), parse, build the mesh lists.
        // The read is waited for here on purpose: the thread has nothing else to do, and a
        // blocked dedicated thread cannot starve anybody else.
        void RunJob(Job job)
        {
            job.waitMs = (float)((Stopwatch.GetTimestamp() - job.queuedTicks) * 1000.0 / Stopwatch.Frequency);
            try
            {
                var watch = Stopwatch.StartNew();
                if (job.data == null)
                {
                    byte[] bytes = source.ReadChunkAsync(job.entry, cancel.Token).GetAwaiter().GetResult();
                    job.readMs = (float)watch.Elapsed.TotalMilliseconds;
                    watch.Restart();

                    ChunkData data = ChunkReader.DecodeChunk(bytes);
                    if (data.header.cx != job.coord.x || data.header.cy != job.coord.y)
                        throw new InvalidDataException("file contains chunk " + data.header.cx + "," + data.header.cy);
                    job.data = data;
                    job.decodeMs = (float)watch.Elapsed.TotalMilliseconds;
                    watch.Restart();
                }
                if (job.lod >= 0)
                {
                    job.stage = StageBuilding;
                    job.mesh = meshPool.Rent();
                    ChunkBuilder.ForThisThread.Build(job.data, job.lod, job.withCollider, job.mesh);
                    job.buildMs = (float)watch.Elapsed.TotalMilliseconds;
                }
            }
            catch (Exception e)
            {
                job.error = e;
            }
            finally
            {
                job.stage = StageDone;
                Interlocked.Decrement(ref running);
                done.Enqueue(job);
            }
        }

        // ------------------------------------------------------------ applying results (main thread)

        void ApplyReady(Vector3 position, float budgetMs)
        {
            applyWatch.Restart();
            Job job;
            // The first result is always applied; more only while the frame budget lasts.
            while (done.TryDequeue(out job))
            {
                Apply(job, position);
                if (applyWatch.Elapsed.TotalMilliseconds >= budgetMs) break;
            }
        }

        void Apply(Job job, Vector3 position)
        {
            if (job.lod < 0)
            {
                prefetching.Remove(job.coord);
                if (job.error == null && job.data != null && !loaded.ContainsKey(job.coord))
                    PutInCache(job.coord, job.data, position);
                return;
            }

            Chunk chunk;
            if (!loaded.TryGetValue(job.coord, out chunk) || chunk.job != job)
            {
                // The chunk was unloaded while the job ran. Keep the parsed data, drop the mesh.
                if (job.error == null && job.data != null && !loaded.ContainsKey(job.coord))
                    PutInCache(job.coord, job.data, position);
                meshPool.Return(job.mesh);
                return;
            }

            chunk.job = null;
            if (job.error != null)
            {
                meshPool.Return(job.mesh);
                chunk.failures++;
                FailedLoads++;
                if (chunk.failures > maxRetries)
                {
                    chunk.failed = true;    // stays a ground-only placeholder, so there is never a hole
                    Debug.LogWarning("ChunkManager: gave up on chunk " + job.coord.x + "," + job.coord.y
                                     + " after " + chunk.failures + " tries: " + job.error.Message);
                }
                else
                {
                    chunk.retryAt = Time.unscaledTime + retryDelaySeconds * chunk.failures;
                }
                return;
            }

            chunk.failures = 0;
            chunk.data = job.data;
            if (!IsReady) RecordStartupJob(job);

            var watch = Stopwatch.StartNew();
            Upload(chunk, job.mesh);
            LastUploadMs = (float)watch.Elapsed.TotalMilliseconds;
            if (IsReady && LastUploadMs > MaxUploadMs) MaxUploadMs = LastUploadMs;
            if (job.readMs > 0f) { LastReadMs = job.readMs; LastDecodeMs = job.decodeMs; }
            LastBuildMs = job.buildMs;

            for (int i = 0; i < job.mesh.skipped.Count; i++)
            {
                // Logged once per shape, with its id, for the data-cleaning step (guide Phase 3).
                if (reportedSkips.Count < 5000 && reportedSkips.Add(job.mesh.skipped[i]))
                {
                    SkippedShapes++;
                    Debug.LogWarning("ChunkManager: skipped in chunk " + job.coord.x + "," + job.coord.y + ": " + job.mesh.skipped[i]);
                }
            }
            meshPool.Return(job.mesh);
        }

        void RecordStartupJob(Job job)
        {
            if (firstApplyAt < 0f) firstApplyAt = Time.realtimeSinceStartup - startedAt;
            appliedJobs++;
            waitSumMs += job.waitMs;
            if (job.waitMs > waitMaxMs) waitMaxMs = job.waitMs;
            if (job.readMs > readMaxMs) readMaxMs = job.readMs;
            if (job.decodeMs > decodeMaxMs) decodeMaxMs = job.decodeMs;
            if (job.buildMs > buildMaxMs) buildMaxMs = job.buildMs;
        }

        void Upload(Chunk chunk, ChunkMeshData data)
        {
            ChunkView view = chunk.view;
            Mesh mesh = view.mesh;
            mesh.Clear();
            mesh.indexFormat = data.vertices.Count > 65535 ? IndexFormat.UInt32 : IndexFormat.UInt16;
            mesh.SetVertices(data.vertices);
            mesh.SetColors(data.colors);
            mesh.SetTriangles(data.triangles, 0, false);
            mesh.bounds = data.bounds;
            view.filter.sharedMesh = mesh;      // replaces the placeholder or the previous level in one step

            int triangles = data.triangles.Count / 3;
            TotalTriangles += triangles - chunk.triangles;
            chunk.triangles = triangles;
            chunk.lod = data.lod;

            if (data.lod == 0 && buildColliders && data.colliderTriangles.Count > 0)
            {
                Mesh wallMesh = view.wallMesh;
                wallMesh.Clear();
                wallMesh.indexFormat = data.colliderVertices.Count > 65535 ? IndexFormat.UInt32 : IndexFormat.UInt16;
                wallMesh.SetVertices(data.colliderVertices);
                wallMesh.SetTriangles(data.colliderTriangles, 0, true);
                if (!chunk.colliderPending)
                {
                    chunk.colliderPending = true;
                    colliderQueue.Enqueue(chunk);
                }
            }
            else
            {
                chunk.colliderPending = false;
                view.walls.enabled = false;
                view.walls.sharedMesh = null;
            }
        }

        // Giving a mesh to a MeshCollider is the most expensive main-thread step, so it gets its
        // own slot: at most one chunk per frame once the game is running.
        void ApplyColliders(int max)
        {
            while (max > 0 && colliderQueue.Count > 0)
            {
                Chunk chunk = colliderQueue.Dequeue();
                if (!chunk.colliderPending || chunk.view == null) continue;
                var watch = Stopwatch.StartNew();
                chunk.view.walls.sharedMesh = null;
                chunk.view.walls.sharedMesh = chunk.view.wallMesh;
                chunk.view.walls.enabled = true;
                chunk.colliderPending = false;
                LastColliderMs = (float)watch.Elapsed.TotalMilliseconds;
                max--;
            }
        }

        void CheckFirstRing(Vector2Int playerChunk)
        {
            for (int dy = -1; dy <= 1; dy++)
            {
                for (int dx = -1; dx <= 1; dx++)
                {
                    var coord = new Vector2Int(playerChunk.x + dx, playerChunk.y + dy);
                    if (!index.ContainsKey(coord)) continue;
                    Chunk chunk;
                    if (!loaded.TryGetValue(coord, out chunk)) return;
                    if (chunk.failed) continue;
                    if (chunk.lod < 0 || chunk.colliderPending) return;
                }
            }
            IsReady = true;
            SecondsToFirstRing = Time.realtimeSinceStartup - startedAt;
            Debug.Log("ChunkManager: first 3 x 3 chunks ready after " + SecondsToFirstRing.ToString("F2") + " s");
            StartupReport = BuildStartupReport();
            Debug.Log(StartupReport);
            if (!index.ContainsKey(playerChunk))
                Debug.LogWarning("ChunkManager: the player is outside the baked region, so there is nothing to show here.");
            if (FirstRingReady != null) FirstRingReady();
        }

        string BuildStartupReport()
        {
            var text = new System.Text.StringBuilder(512);
            text.Append("ChunkManager start-up: manifest ready at ").Append(manifestReadyAt.ToString("F2"))
                .Append(" s, first chunk applied at ").Append(firstApplyAt.ToString("F2"))
                .Append(" s, ring ready at ").Append(SecondsToFirstRing.ToString("F2")).Append(" s");
            text.Append("\n  frames ").Append(startupFrames).Append(", worst frame ").Append((worstStartupFrame * 1000f).ToString("F0"))
                .Append(" ms, main-thread chunk work ").Append(startupMainMs.ToString("F0")).Append(" ms in total");
            text.Append("\n  jobs applied ").Append(appliedJobs).Append(" on ").Append(workers != null ? workers.Count : 0)
                .Append(" workers: wait for a worker avg ").Append((waitSumMs / Mathf.Max(1, appliedJobs)).ToString("F1"))
                .Append(" / max ").Append(waitMaxMs.ToString("F1")).Append(" ms; slowest read ").Append(readMaxMs.ToString("F1"))
                .Append(", parse ").Append(decodeMaxMs.ToString("F1")).Append(", build ").Append(buildMaxMs.ToString("F1")).Append(" ms");
            return text.ToString();
        }

        // ------------------------------------------------------------ pooled chunk objects

        ChunkView RentView(Vector2Int coord)
        {
            ChunkView view = viewPool.Count > 0 ? viewPool.Pop() : CreateView();
            view.go.name = "chunk " + coord.x + "," + coord.y;
            view.go.transform.localPosition = ChunkGrid.Origin(coord, size);
            view.filter.sharedMesh = placeholderMesh;
            view.go.SetActive(true);
            return view;
        }

        void ReturnView(ChunkView view)
        {
            if (view == null) return;
            view.go.SetActive(false);
            view.filter.sharedMesh = null;
            view.walls.enabled = false;
            view.walls.sharedMesh = null;
            view.mesh.Clear();
            view.wallMesh.Clear();
            viewPool.Push(view);
        }

        ChunkView CreateView()
        {
            var view = new ChunkView();
            view.go = new GameObject("chunk");
            view.go.transform.SetParent(transform, false);
            view.filter = view.go.AddComponent<MeshFilter>();
            MeshRenderer meshRenderer = view.go.AddComponent<MeshRenderer>();
            meshRenderer.sharedMaterial = chunkMaterial;
            meshRenderer.shadowCastingMode = ShadowCastingMode.Off;
            meshRenderer.receiveShadows = false;

            view.mesh = new Mesh();
            view.mesh.name = "chunk mesh";
            view.mesh.MarkDynamic();
            view.wallMesh = new Mesh();
            view.wallMesh.name = "chunk walls";

            // The ground is a 1 m thick box whose top is at height 0.
            view.ground = view.go.AddComponent<BoxCollider>();
            view.ground.center = new Vector3(size * 0.5f, -0.5f, size * 0.5f);
            view.ground.size = new Vector3(size, 1f, size);
            view.ground.enabled = buildColliders;

            var wallObject = new GameObject("walls");
            wallObject.transform.SetParent(view.go.transform, false);
            view.walls = wallObject.AddComponent<MeshCollider>();
            view.walls.cookingOptions = MeshColliderCookingOptions.UseFastMidphase;
            view.walls.enabled = false;
            return view;
        }

        static void DestroyView(ChunkView view)
        {
            if (view == null) return;
            if (view.mesh != null) Destroy(view.mesh);
            if (view.wallMesh != null) Destroy(view.wallMesh);
            if (view.go != null) Destroy(view.go);
        }
    }
}
