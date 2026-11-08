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
  return (await listBacktests("completed")).reduce<BacktestJob | undefined>((latest, job) => {
    if (!latest) return job;
    const completedAt = Date.parse(job.finished_at ?? job.created_at);
    const latestCompletedAt = Date.parse(latest.finished_at ?? latest.created_at);
    return completedAt > latestCompletedAt || (completedAt === latestCompletedAt && job.id > latest.id)
      ? job
      : latest;
  }, undefined);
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

export function dashboardAlertSummary(
  failedBacktests: Pick<BacktestJob, "id" | "status" | "finished_at" | "created_at">[] | null,
  experiments: Pick<Experiment, "id" | "status" | "created_at">[] | null,
): { alerts: DashboardAlert[] | null; incomplete: boolean } {
  if (failedBacktests === null && experiments === null) return { alerts: null, incomplete: false };
  return {
    alerts: recentDashboardAlerts(failedBacktests ?? [], experiments ?? []),
    incomplete: failedBacktests === null || experiments === null,
  };
}
