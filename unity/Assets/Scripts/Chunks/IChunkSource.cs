using System;
using System.Threading;
using System.Threading.Tasks;

namespace Blackout.Chunks
{
    /// <summary>
    /// Where chunk bytes come from. Two implementations, one interface (guide Phase 2, step 5):
    /// FileChunkSource reads the files shipped inside the build, HttpChunkSource asks the service.
    /// Both methods may be called from worker threads and return gzip or plain JSON bytes.
    /// </summary>
    public interface IChunkSource : IDisposable
    {
        /// <summary>Short text for the debug overlay, for example "files: .../baked/v1".</summary>
        string Description { get; }

        Task<byte[]> ReadManifestAsync(CancellationToken cancel);

        Task<byte[]> ReadChunkAsync(ManifestChunk chunk, CancellationToken cancel);
    }
}
