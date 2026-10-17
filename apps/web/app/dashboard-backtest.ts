import type { BacktestJob, BackgroundJobStatus, Experiment } from "./api-client";

export type DashboardAlert = {
  id: string;
  label: string;
  href: string;
  occurredAt: string;
};

export async function latestCompletedBacktest(
  listBacktests: (status?: BackgroundJobStatus) => Promise<BacktestJob[]>,
) {
  return (await listBacktests("completed"))[0];
}

export function recentDashboardAlerts(
  failedBacktests: Pick<BacktestJob, "id" | "status" | "finished_at" | "created_at">[],
  experiments: Pick<Experiment, "id" | "status" | "created_at">[],
): DashboardAlert[] {
  return [
    ...failedBacktests
      .filter(job => job.status === "failed")
      .map(job => ({
        id: `backtest-${job.id}`,
        label: `Backtest #${job.id} failed`,
        href: "#backtesting",
        occurredAt: job.finished_at ?? job.created_at,
      })),
    ...experiments
      .filter(experiment => experiment.status === "failed")
      .map(experiment => ({
        id: `experiment-${experiment.id}`,
        label: `Experiment #${experiment.id} failed`,
        href: "#research-models",
        occurredAt: experiment.created_at,
      })),
  ]
    .sort((left, right) => Date.parse(right.occurredAt) - Date.parse(left.occurredAt))
    .slice(0, 5);
}
