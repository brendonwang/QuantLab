export async function loadLatestPortfolioResult(listBacktests, getBacktestResult, onJobId, jobId) {
  const id = jobId ?? (await listBacktests()).find(job => job.status === "completed")?.id;
  if (id == null) return null;
  onJobId(id);
  return getBacktestResult(id);
}
