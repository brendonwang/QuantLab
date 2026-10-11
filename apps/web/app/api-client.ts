export type Strategy = { id: number; name: string; description: string | null };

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
  createStrategy: (strategy: { name: string; description?: string }) =>
    request<Strategy>("/api/strategies", {
      method: "POST",
      body: JSON.stringify(strategy),
    }),
};
