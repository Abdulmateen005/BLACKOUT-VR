using System.Text;
using Blackout.Chunks;
using UnityEngine;
using UnityEngine.Profiling;

namespace Blackout.DebugTools
{
    /// <summary>
    /// On-screen numbers for development (guide Phase 2, step 9): FPS, frame time, chunk states,
    /// queue length, triangles, memory and the time of the last chunk read, build and upload.
    /// Add it to any GameObject. F3 shows or hides it.
    /// </summary>
    public sealed class DebugOverlay : MonoBehaviour
    {
        public bool visible = true;
        [Tooltip("Seconds between refreshes of the text.")]
        public float refreshInterval = 0.25f;

        readonly StringBuilder text = new StringBuilder(512);
        string shown = "";
        float timer, frameSum, worstFrame;
        int frames;
        GUIStyle style;
        long monoAtStart;

        void Start()
        {
            monoAtStart = Profiler.GetMonoUsedSizeLong();
        }

        void Update()
        {
            if (OverlayKeyPressed()) visible = !visible;

            float dt = Time.unscaledDeltaTime;
            frameSum += dt;
            frames++;
            if (dt > worstFrame) worstFrame = dt;
            timer += dt;
            if (timer < refreshInterval) return;

            float average = frameSum / Mathf.Max(1, frames);
            if (visible) shown = Compose(average, worstFrame);
            timer = 0f;
            frameSum = 0f;
            worstFrame = 0f;
            frames = 0;
        }

        string Compose(float averageFrame, float worst)
        {
            text.Length = 0;
            text.Append("FPS ").Append((1f / Mathf.Max(averageFrame, 1e-5f)).ToString("F0"))
                .Append("   frame ").Append((averageFrame * 1000f).ToString("F1")).Append(" ms")
                .Append("   worst ").Append((worst * 1000f).ToString("F1")).Append(" ms\n");

            ChunkManager manager = ChunkManager.Instance;
            if (manager == null)
            {
                text.Append("No ChunkManager in the scene\n");
            }
            else
            {
                int lod0, lod1, lod2, placeholders, failed;
                manager.CountChunks(out lod0, out lod1, out lod2, out placeholders, out failed);
                text.Append("Source ").Append(manager.SourceDescription).Append('\n');
                text.Append("Status ").Append(manager.Status).Append("   baker v").Append(manager.BakerVersion);
                if (manager.IsReady) text.Append("   first ring ").Append(manager.SecondsToFirstRing.ToString("F1")).Append(" s");
                text.Append('\n');
                text.Append("Chunks ").Append(manager.LoadedChunks)
                    .Append("   LOD0 ").Append(lod0).Append("  LOD1 ").Append(lod1).Append("  LOD2 ").Append(lod2)
                    .Append("  placeholder ").Append(placeholders).Append("  failed ").Append(failed).Append('\n');
                text.Append("Queue ").Append(manager.PendingJobs).Append("   running ").Append(manager.RunningJobs)
                    .Append("   cached ").Append(manager.CachedChunks)
                    .Append("   failed loads ").Append(manager.FailedLoads).Append('\n');
                text.Append("Triangles ").Append(manager.TotalTriangles.ToString("N0"))
                    .Append("   skipped shapes ").Append(manager.SkippedShapes).Append('\n');
                text.Append("Last chunk: read ").Append(manager.LastReadMs.ToString("F1"))
                    .Append("  parse ").Append(manager.LastDecodeMs.ToString("F1"))
                    .Append("  build ").Append(manager.LastBuildMs.ToString("F1"))
                    .Append("  upload ").Append(manager.LastUploadMs.ToString("F2"))
                    .Append(" (max ").Append(manager.MaxUploadMs.ToString("F2")).Append(")")
                    .Append("  collider ").Append(manager.LastColliderMs.ToString("F2")).Append(" ms\n");
                if (manager.player != null)
                {
                    Vector3 p = manager.player.position;
                    Vector2Int c = ChunkGrid.ChunkOf(p, manager.ChunkSize);
                    text.Append("Player ").Append(p.x.ToString("F0")).Append(", ").Append(p.z.ToString("F0"))
                        .Append("   chunk ").Append(c.x).Append(", ").Append(c.y).Append('\n');
                }
            }

            long monoUsed = Profiler.GetMonoUsedSizeLong();
            text.Append("Memory total ").Append((Profiler.GetTotalAllocatedMemoryLong() / 1048576f).ToString("F0"))
                .Append(" MB   managed in use ").Append((monoUsed / 1048576f).ToString("F0"))
                .Append(" MB (").Append(monoUsed >= monoAtStart ? "+" : "").Append(((monoUsed - monoAtStart) / 1048576f).ToString("F0"))
                .Append(" since start) of ").Append((Profiler.GetMonoHeapSizeLong() / 1048576f).ToString("F0")).Append(" MB reserved\n");
            text.Append("GC.GetTotalMemory ").Append((System.GC.GetTotalMemory(false) / 1048576f).ToString("F0"))
                .Append(" MB   gen-0 collections ").Append(System.GC.CollectionCount(0));
            if (Application.isEditor) text.Append("   (in the Editor these include the Editor's own memory)");
            return text.ToString();
        }

        void OnGUI()
        {
            if (!visible || shown.Length == 0) return;
            if (style == null)
            {
                style = new GUIStyle(GUI.skin.label);
                style.fontSize = 14;
                style.normal.textColor = Color.white;
            }
            var area = new Rect(8f, 8f, 760f, 212f);
            GUI.color = new Color(0f, 0f, 0f, 0.6f);
            GUI.DrawTexture(area, Texture2D.whiteTexture);
            GUI.color = Color.white;
            GUI.Label(new Rect(area.x + 8f, area.y + 6f, area.width - 16f, area.height - 12f), shown, style);
        }

        static bool OverlayKeyPressed()
        {
#if ENABLE_INPUT_SYSTEM && !ENABLE_LEGACY_INPUT_MANAGER
            var keyboard = UnityEngine.InputSystem.Keyboard.current;
            return keyboard != null && keyboard.f3Key.wasPressedThisFrame;
#else
            return Input.GetKeyDown(KeyCode.F3);
#endif
        }
    }
}
