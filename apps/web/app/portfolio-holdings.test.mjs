import assert from "node:assert/strict";
import test from "node:test";
import { api } from "./api-client.ts";
import { endingShareState, equityWeight, fetchPaperAccountDetail, preferredPaperAccountId } from "./portfolio-holdings.ts";

test("distinguishes an all-cash result from unavailable ending positions", () => {
  assert.equal(endingShareState({}), "all-cash");
  assert.equal(endingShareState({ AAA: 2 }), "holdings");
  assert.equal(endingShareState(undefined), "unavailable");
});

test("preserves a selected local paper account or falls back to the first available", () => {
  const accounts = [{ id: "first" }, { id: "selected" }];

  assert.equal(preferredPaperAccountId(accounts, "selected"), "selected");
  assert.equal(preferredPaperAccountId(accounts, "removed"), "first");
  assert.equal(preferredPaperAccountId([], "removed"), "");
});

test("a broken detail snapshot does not block selecting another local account", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async input => {
    const path = String(input);
    calls.push(path);
    if (path === "/api/accounts") {
      return new Response(JSON.stringify([
        { id: "broken", mode: "local_simulated", currency: "USD", cash_usd: 100, equity_usd: 100, positions: [] },
        { id: "available", mode: "local_simulated", currency: "USD", cash_usd: 100, equity_usd: 100, positions: [] },
      ]), { status: 200 });
    }
    if (path.endsWith("/broken")) return new Response("paper_ledger_data_unavailable", { status: 409 });
    if (path.endsWith("/available")) return new Response(JSON.stringify({ account: { id: "available" } }), { status: 200 });
    throw new Error(`Unexpected request: ${path}`);
  };

  try {
    const accounts = await api.listPaperAccountReferences();
    assert.equal(preferredPaperAccountId(accounts, ""), "broken");
    await assert.rejects(fetchPaperAccountDetail("broken", api.getPaperTradingAccount));
    assert.equal(preferredPaperAccountId(accounts, "available"), "available");
    const detail = await fetchPaperAccountDetail("available", api.getPaperTradingAccount);
    assert.equal(detail.account.id, "available");
    assert.deepEqual(calls, [
      "/api/accounts",
      "/api/paper-trading/accounts/broken",
      "/api/paper-trading/accounts/available",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("leaves allocation unavailable when values are invalid or equity is nonpositive", () => {
  assert.equal(equityWeight(25, 100), 0.25);
  assert.equal(equityWeight(0, 100), 0);
  assert.equal(equityWeight(25, 0), null);
  assert.equal(equityWeight(25, -100), null);
  assert.equal(equityWeight(Number.NaN, 100), null);
  assert.equal(equityWeight(25, Number.POSITIVE_INFINITY), null);
});
