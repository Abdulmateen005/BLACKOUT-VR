using System;
using System.Collections.Generic;
using System.Threading;

namespace Blackout.Chunks
{
    /// <summary>
    /// A few dedicated background threads that run chunk jobs, one after the other from a queue.
    /// Chunk loading used to run on the shared .NET thread pool. In the Unity Editor that pool is
    /// also used by the Editor itself, and when it is busy a job can wait a long time for a free
    /// thread (the pool adds roughly one thread per half second under load). Threads of our own
    /// never wait for anybody else, and there is exactly one ChunkBuilder per thread.
    /// </summary>
    public sealed class ChunkWorkerPool : IDisposable
    {
        readonly Queue<Action> queue = new Queue<Action>();
        readonly Thread[] threads;
        bool stopping;

        public ChunkWorkerPool(int count, string name)
        {
            threads = new Thread[Math.Max(1, count)];
            for (int i = 0; i < threads.Length; i++)
            {
                var thread = new Thread(Loop);
                thread.IsBackground = true;                 // never keeps the Editor or the player alive
                thread.Name = name + " " + (i + 1);
                thread.Priority = ThreadPriority.BelowNormal;   // the render and main threads come first
                threads[i] = thread;
                thread.Start();
            }
        }

        public int Count { get { return threads.Length; } }

        public void Enqueue(Action work)
        {
            lock (queue)
            {
                if (stopping) return;
                queue.Enqueue(work);
                Monitor.Pulse(queue);
            }
        }

        /// <summary>Stops the threads after their current job. Queued jobs are dropped.</summary>
        public void Dispose()
        {
            lock (queue)
            {
                stopping = true;
                queue.Clear();
                Monitor.PulseAll(queue);
            }
        }

        void Loop()
        {
            while (true)
            {
                Action work;
                lock (queue)
                {
                    while (queue.Count == 0 && !stopping) Monitor.Wait(queue);
                    if (stopping) return;
                    work = queue.Dequeue();
                }
                try { work(); }
                catch (Exception) { /* a job reports its own errors; a worker must never die */ }
            }
        }
    }
}
