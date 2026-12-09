using System;
using System.Threading;
using Blackout.Chunks;
using UnityEngine;
using UnityEngine.Profiling;

namespace Blackout.DebugTools
{
    /// <summary>
    /// Measurement only. Add it to any GameObject in the scene to find out where start-up time and
    /// managed memory go. It writes lines that start with "[probe]" to the Console:
    ///
    ///   - at start: baseline memory and the state of the .NET thread pool
    ///   - when the first ring of chunks is ready, and again 10 s and 30 s later: managed memory
    ///     before and after a forced garbage collection, frame statistics, pool state
    ///   - F4: the same snapshot on demand
    ///
    /// "Before collection" minus "after collection" is garbage that was waiting for the collector;
    /// "after collection" minus the baseline is what the game really keeps. In the Editor all
    /// numbers include the Editor's own heap, so only the differences mean anything there.
    /// The forced collection causes one slow frame; switch it off for frame-time measurements.
    /// </summary>
    [DefaultExecutionOrder(-1000)]
    public sealed class StartupProbe : MonoBehaviour
    {
        [Tooltip("Seconds after the first ring is ready at which a snapshot is taken.")]
        public float[] snapshotsAfterRing = { 0f, 10f, 30f };
        [Tooltip("Run GC.Collect() at each snapshot to separate garbage from memory that is kept.")]
        public bool forceCollect = true;

        float startedAt, readyAt = -1f, worstFrame, frameSum;
        int frames, nextSnapshot;
        long managedAtStart, monoAtStart;

        void Awake()
        {
            startedAt = Time.realtimeSinceStartup;
            managedAtStart = GC.GetTotalMemory(false);
            monoAtStart = Profiler.GetMonoUsedSizeLong();
            int minWorkers, minIo, maxWorkers, maxIo;
            ThreadPool.GetMinThreads(out minWorkers, out minIo);
            ThreadPool.GetMaxThreads(out maxWorkers, out maxIo);
            Debug.Log("[probe] start: " + (Application.isEditor ? "Editor" : "Player") + " " + Application.platform
                      + ", unity " + Application.unityVersion + ", cores " + SystemInfo.processorCount
                      + ", pool min/max worker threads " + minWorkers + "/" + maxWorkers
                      + ", pool threads busy now " + BusyPoolThreads()
                      + ", GC.GetTotalMemory " + Mb(managedAtStart) + " MB, mono in use " + Mb(monoAtStart)
                      + " MB, total allocated " + Mb(Profiler.GetTotalAllocatedMemoryLong()) + " MB");
        }

        void Update()
        {
            float dt = Time.unscaledDeltaTime;
            frames++;
            frameSum += dt;
            if (dt > worstFrame) worstFrame = dt;

            ChunkManager manager = ChunkManager.Instance;
            if (readyAt < 0f && manager != null && manager.IsReady)
            {
                readyAt = Time.realtimeSinceStartup;
                Debug.Log("[probe] ring ready " + (readyAt - startedAt).ToString("F2") + " s after the probe started "
                          + "(ChunkManager says " + manager.SecondsToFirstRing.ToString("F2") + " s)");
            }

            if (readyAt >= 0f && nextSnapshot < snapshotsAfterRing.Length
                && Time.realtimeSinceStartup - readyAt >= snapshotsAfterRing[nextSnapshot])
            {
                Snapshot("ring + " + snapshotsAfterRing[nextSnapshot].ToString("F0") + " s");
                nextSnapshot++;
            }

            if (SnapshotKeyPressed()) Snapshot("F4");
        }

        void Snapshot(string label)
        {
            long before = GC.GetTotalMemory(false);
            long monoBefore = Profiler.GetMonoUsedSizeLong();
            long heap = Profiler.GetMonoHeapSizeLong();
            int gen0 = GC.CollectionCount(0);
            long after = before;
            string took = "";
            if (forceCollect)
            {
                var watch = System.Diagnostics.Stopwatch.StartNew();
                after = GC.GetTotalMemory(true);
                took = " (collection took " + watch.ElapsedMilliseconds + " ms)";
            }

            Debug.Log("[probe] " + label + ": GC.GetTotalMemory before collection " + Mb(before) + " MB"
                      + (forceCollect ? ", after " + Mb(after) + " MB (kept " + Mb(after - managedAtStart) + " MB more than at start)" : "")
                      + took + "; mono in use " + Mb(monoBefore) + " MB of " + Mb(heap) + " MB reserved"
                      + "; total allocated " + Mb(Profiler.GetTotalAllocatedMemoryLong()) + " MB"
                      + "; gen-0 collections " + gen0
                      + "; frames since start " + frames + ", average " + (frameSum / Mathf.Max(1, frames) * 1000f).ToString("F1")
                      + " ms, worst " + (worstFrame * 1000f).ToString("F0") + " ms"
                      + "; pool threads busy " + BusyPoolThreads());
        }

        static int BusyPoolThreads()
        {
            int maxWorkers, maxIo, freeWorkers, freeIo;
            ThreadPool.GetMaxThreads(out maxWorkers, out maxIo);
            ThreadPool.GetAvailableThreads(out freeWorkers, out freeIo);
            return maxWorkers - freeWorkers;
        }

        static string Mb(long bytes)
        {
            return (bytes / 1048576.0).ToString("F0");
        }

        static bool SnapshotKeyPressed()
        {
#if ENABLE_INPUT_SYSTEM && !ENABLE_LEGACY_INPUT_MANAGER
            var keyboard = UnityEngine.InputSystem.Keyboard.current;
            return keyboard != null && keyboard.f4Key.wasPressedThisFrame;
#else
            return Input.GetKeyDown(KeyCode.F4);
#endif
        }
    }
}
