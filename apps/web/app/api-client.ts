export type Strategy = { id: number; name: string; description: string | null; config: Record<string, unknown>; archived: boolean };
export type DailyBar = {
  symbol: string; session: string; open: number; high: number; low: number; close: number;
  volume: number; provider: string; license: string; adjusted_open: number | null;
  adjusted_high: number | null; adjusted_low: number | null; adjusted_close: number | null;
  adjusted_volume: number | null; dividend_cash: number; split_factor: number;
};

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
};
