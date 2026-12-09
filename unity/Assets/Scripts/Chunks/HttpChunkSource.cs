using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;

namespace Blackout.Chunks
{
    /// <summary>
    /// Service mode: GET /manifest and GET /chunk/{cx}/{cy} from the FastAPI service.
    /// Every chunk is kept in a disk cache together with its ETag. The next request sends
    /// If-None-Match, and when the service answers 304 (not modified) the cached copy is used.
    /// </summary>
    public sealed class HttpChunkSource : IChunkSource
    {
        readonly string baseUrl;
        readonly string cacheFolder;
        readonly HttpClient client;

        /// <param name="serviceUrl">For example http://127.0.0.1:8000</param>
        /// <param name="cacheFolder">Folder for cached chunks, or null for no cache.</param>
        public HttpChunkSource(string serviceUrl, string cacheFolder, float timeoutSeconds)
        {
            baseUrl = serviceUrl.TrimEnd('/');
            this.cacheFolder = cacheFolder;
            var handler = new HttpClientHandler();
            if (handler.SupportsAutomaticDecompression)
                handler.AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate;
            client = new HttpClient(handler);
            client.Timeout = TimeSpan.FromSeconds(Math.Max(1f, timeoutSeconds));
        }

        public string Description { get { return "service: " + baseUrl; } }

        public async Task<byte[]> ReadManifestAsync(CancellationToken cancel)
        {
            using (HttpResponseMessage response = await client.GetAsync(baseUrl + "/manifest", cancel).ConfigureAwait(false))
            {
                if (!response.IsSuccessStatusCode)
                    throw new IOException("GET /manifest returned " + (int)response.StatusCode);
                return await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
            }
        }

        public async Task<byte[]> ReadChunkAsync(ManifestChunk chunk, CancellationToken cancel)
        {
            string url = baseUrl + "/chunk/" + chunk.cx + "/" + chunk.cy;
            string dataPath = null, etagPath = null, cachedEtag = null;
            if (cacheFolder != null)
            {
                dataPath = Path.Combine(cacheFolder, "c_" + chunk.cx + "_" + chunk.cy + ".dat");
                etagPath = dataPath + ".etag";
                if (File.Exists(dataPath) && File.Exists(etagPath))
                    cachedEtag = File.ReadAllText(etagPath).Trim();
            }

            using (var request = new HttpRequestMessage(HttpMethod.Get, url))
            {
                if (!string.IsNullOrEmpty(cachedEtag))
                    request.Headers.TryAddWithoutValidation("If-None-Match", cachedEtag);

                using (HttpResponseMessage response = await client.SendAsync(request, cancel).ConfigureAwait(false))
                {
                    if (response.StatusCode == HttpStatusCode.NotModified && dataPath != null)
                        return File.ReadAllBytes(dataPath);
                    if (!response.IsSuccessStatusCode)
                        throw new IOException("GET /chunk/" + chunk.cx + "/" + chunk.cy + " returned " + (int)response.StatusCode);

                    byte[] body = await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
                    string etag = FirstHeader(response, "ETag");
                    if (dataPath != null && !string.IsNullOrEmpty(etag))
                        TryStore(dataPath, etagPath, body, etag);
                    return body;
                }
            }
        }

        public void Dispose()
        {
            client.Dispose();
        }

        static string FirstHeader(HttpResponseMessage response, string name)
        {
            IEnumerable<string> values;
            if (response.Headers.TryGetValues(name, out values))
                foreach (string value in values)
                    return value;
            return null;
        }

        // The cache is only a speed-up: if writing fails, the chunk is simply downloaded again later.
        static void TryStore(string dataPath, string etagPath, byte[] body, string etag)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(dataPath));
                if (File.Exists(etagPath)) File.Delete(etagPath);
                File.WriteAllBytes(dataPath, body);
                File.WriteAllText(etagPath, etag);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }
}
