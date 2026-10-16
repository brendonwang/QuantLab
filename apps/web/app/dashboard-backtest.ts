import type { BacktestJob, BackgroundJobStatus } from "./api-client";

export async function latestCompletedBacktest(
  listBacktests: (status?: BackgroundJobStatus) => Promise<BacktestJob[]>,
) {
  return (await listBacktests("completed"))[0];
}
