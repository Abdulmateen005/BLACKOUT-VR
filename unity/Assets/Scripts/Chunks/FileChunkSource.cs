using System;
using System.IO;
using System.Threading;
using System.Threading.Tasks;

namespace Blackout.Chunks
{
    /// <summary>
    /// Offline mode: reads baked chunks from a folder, normally
    /// Assets/StreamingAssets/baked/v&lt;version&gt;/ (copied there from data/baked/).
    /// The read methods do their work on the calling thread; call them from a worker thread.
    /// </summary>
    public sealed class FileChunkSource : IChunkSource
    {
        public const string ManifestName = "manifest.json";

        readonly string folder;

        /// <param name="bakedRoot">Folder that contains the v0, v1, ... folders.</param>
        /// <param name="bakerVersion">Version to load, or a negative number for the newest one.</param>
        public FileChunkSource(string bakedRoot, int bakerVersion)
        {
            folder = ResolveFolder(bakedRoot, bakerVersion);
        }

        public string Description { get { return "files: " + folder; } }

        public Task<byte[]> ReadManifestAsync(CancellationToken cancel)
        {
            return ReadFile(Path.Combine(folder, ManifestName), cancel);
        }

        public Task<byte[]> ReadChunkAsync(ManifestChunk chunk, CancellationToken cancel)
        {
            if (string.IsNullOrEmpty(chunk.file) || chunk.file != Path.GetFileName(chunk.file))
                throw new InvalidDataException("Bad chunk file name in the manifest: " + chunk.file);
            return ReadFile(Path.Combine(folder, chunk.file), cancel);
        }

        // Reads on the calling thread and returns a finished task. Callers are the chunk worker
        // threads, so there is nothing to gain from queueing a second job on the .NET thread pool.
        static Task<byte[]> ReadFile(string path, CancellationToken cancel)
        {
            try
            {
                cancel.ThrowIfCancellationRequested();
                return Task.FromResult(File.ReadAllBytes(path));
            }
            catch (Exception e)
            {
                var failed = new TaskCompletionSource<byte[]>();
                if (e is OperationCanceledException) failed.SetCanceled(); else failed.SetException(e);
                return failed.Task;
            }
        }

        public void Dispose() { }

        static string ResolveFolder(string bakedRoot, int bakerVersion)
        {
            if (bakerVersion >= 0)
                return Path.Combine(bakedRoot, "v" + bakerVersion);

            int best = -1;
            if (Directory.Exists(bakedRoot))
            {
                foreach (string dir in Directory.GetDirectories(bakedRoot, "v*"))
                {
                    int version;
                    string name = Path.GetFileName(dir);
                    if (int.TryParse(name.Substring(1), out version) && version > best
                        && File.Exists(Path.Combine(dir, ManifestName)))
                        best = version;
                }
            }
            if (best < 0)
                throw new DirectoryNotFoundException(
                    "No baked chunks found. Expected " + Path.Combine(bakedRoot, "v1", ManifestName)
                    + " - copy the folder data/baked/v1 into Assets/StreamingAssets/baked/.");
            return Path.Combine(bakedRoot, "v" + best);
        }
    }
}
