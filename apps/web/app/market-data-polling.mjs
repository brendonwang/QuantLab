/**
 * @typedef {import("./api-client").MarketDataIngestion} MarketDataIngestion
 * @typedef {import("./api-client").BackgroundJobStatus} BackgroundJobStatus
 */

/**
 * Poll one persisted ingestion job for a bounded interval.
 *
 * @param {number} jobId
 * @param {(jobId: number) => Promise<MarketDataIngestion>} getJob
 * @param {(status: BackgroundJobStatus) => void} onStatus
 * @param {{timeoutMs?: number, pollIntervalMs?: number, now?: () => number, sleep?: (ms: number) => Promise<void>}} [options]
 * @returns {Promise<MarketDataIngestion | null>} null means the job is still nonterminal.
 */
export async function waitForIngestion(
  jobId,
  getJob,
  onStatus,
  {
    timeoutMs = 60_000,
    pollIntervalMs = 1_000,
    now = Date.now,
    sleep = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds)),
  } = {},
) {
  const deadline = now() + timeoutMs;
  let job = await getJob(jobId);

  while (job.status === "queued" || job.status === "running") {
    onStatus(job.status);
    const remainingMs = deadline - now();
    if (remainingMs <= 0) return null;
    await sleep(Math.min(pollIntervalMs, remainingMs));
    if (now() >= deadline) return null;
    job = await getJob(jobId);
  }

  return job;
}
