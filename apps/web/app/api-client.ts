export type Strategy = { id: number; name: string; description: string | null; config: Record<string, unknown>; archived: boolean };
export type DailyBar = {
  symbol: string; session: string; open: number; high: number; low: number; close: number;
  volume: number; provider: string; license: string; adjusted_open: number | null;
  adjusted_high: number | null; adjusted_low: number | null; adjusted_close: number | null;
  adjusted_volume: number | null; dividend_cash: number; split_factor: number;
};
export type BacktestJob = { id: number; status: string; created_at: string; started_at: string | null; finished_at: string | null; error: string | null; artifact_id: string | null; strategy_id: number | null; strategy_version: number | null };
export type BacktestArtifact = { run_id: string; manifest: Record<string, unknown>; result: { daily: { session: string; equity: number; cash: number; positions: Record<string, number> }[]; final_ledger: { fills: { fill: { symbol: string; session: string; side: string; requested_quantity: number; filled_quantity: number; unfilled_quantity: number; fill_price: number | null }; fee: number; cash_change: number }[] } }; performance: { strategy: Record<string, number | null>; benchmark: Record<string, number | null>; benchmark_equity: { session: string; equity: number }[] } };

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/$/, "");

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return response.json();
}

export const api = {
  health: () => request<{ status?: string }>("/api/health"),
  listStrategies: () => request<Strategy[]>("/api/strategies"),
  createStrategy: (strategy: { name: string; description?: string | null; config?: Record<string, unknown> }) =>
    request<Strategy>("/api/strategies", {
      method: "POST",
      body: JSON.stringify(strategy),
    }),
  updateStrategy: (id: number, strategy: { name: string; description?: string | null; config: Record<string, unknown> }) =>
    request<Strategy>(`/api/strategies/${id}`, { method: "PATCH", body: JSON.stringify(strategy) }),
  archiveStrategy: (id: number) =>
    request<Strategy>(`/api/strategies/${id}/archive`, { method: "POST" }),
  duplicateStrategy: (strategy: { name: string; description?: string; config: Record<string, unknown> }) =>
    request<Strategy>("/api/strategies", { method: "POST", body: JSON.stringify(strategy) }),
  getMarketData: (symbol: string, start: string, end: string) =>
    request<DailyBar[]>(`/api/market-data/${encodeURIComponent(symbol)}?start=${start}&end=${end}`),
  ingestMarketData: (symbol: string, start: string, end: string) =>
    request<DailyBar[]>(`/api/market-data/${encodeURIComponent(symbol)}/ingest?start=${start}&end=${end}`, { method: "POST" }),
  listBacktests: () => request<BacktestJob[]>("/api/backtests"),
  submitBacktest: (payload: { strategy_id: number; start: string; end: string; initial_cash: number; participation_rate: number; commission_bps: number; slippage_bps: number }) => request<{ id: number; status: string }>("/api/backtests", { method: "POST", body: JSON.stringify(payload) }),
  getBacktestResult: (id: number) => request<BacktestArtifact>(`/api/backtests/${id}/result`),
};
