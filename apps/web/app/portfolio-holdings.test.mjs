import assert from "node:assert/strict";
import test from "node:test";
import { api } from "./api-client.ts";
import { endingShareState, equityWeight, fetchPaperAccountDetail, fetchPaperAccountTarget, paperAllocationRows, preferredPaperAccountId } from "./portfolio-holdings.ts";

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

test("actual and target allocation rows union symbols and keep cash separate", () => {
  const rows = paperAllocationRows(
    [{ symbol: "AAA", quantity: 2, market_value_usd: 40 }],
    60,
    100,
    { weights: { BBB: 0.25 }, cash_weight: 0.75 },
  );

  assert.deepEqual(rows, [
    { symbol: "AAA", shares: 2, actualValueUsd: 40, actualWeight: 0.4, targetWeight: 0 },
    { symbol: "BBB", shares: 0, actualValueUsd: 0, actualWeight: 0, targetWeight: 0.25 },
    { symbol: "Cash", shares: null, actualValueUsd: 60, actualWeight: 0.6, targetWeight: 0.75 },
  ]);
  assert.equal(paperAllocationRows([], 100, 100, { weights: {}, cash_weight: 1 })[0].targetWeight, 1);
  assert.equal(paperAllocationRows([], 100, 100, { weights: null, cash_weight: null })[0].targetWeight, null);
  assert.equal(paperAllocationRows([], 100, 100, null)[0].targetWeight, null);
});

test("target lookup stays account-scoped and accepts the endpoint's empty snapshot", async () => {
  let path = "";
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async input => {
    path = String(input);
    return new Response("null", { status: 200 });
  };
  try {
    assert.equal(await fetchPaperAccountTarget("paper-account", api.getPaperAccountTarget), null);
    assert.equal(path, "/api/paper-trading/accounts/paper-account/target");
  } finally {
    globalThis.fetch = originalFetch;
  }

  await assert.rejects(
    fetchPaperAccountTarget("paper-account", async () => ({ account_id: "another-account" })),
    /Account mismatch/,
  );
  const synthetic = await fetchPaperAccountTarget("paper-account", async () => ({
    account_id: "paper-account",
    weights: { AAA: 0.25 },
    cash_weight: 0.75,
    rights_status: "synthetic_only_not_market_evidence",
  }));
  assert.equal(synthetic.rights_status, "synthetic_only_not_market_evidence");
  await assert.rejects(
    fetchPaperAccountTarget("paper-account", async () => ({
      account_id: "paper-account",
      weights: { AAA: 0.25 },
      cash_weight: 0.75,
      rights_status: "nonaffirmative",
    })),
    /Target rights unavailable/,
  );
  await assert.rejects(
    fetchPaperAccountTarget("paper-account", async () => ({
      account_id: "paper-account",
      weights: null,
      cash_weight: null,
      rights_status: "affirmative",
    })),
    /Target rights unavailable/,
  );
});

test("target lookup rejects malformed allocations before Portfolio can display them", async () => {
  const target = overrides => fetchPaperAccountTarget("paper-account", async () => ({
    account_id: "paper-account",
    weights: { AAA: 0.25 },
    cash_weight: 0.75,
    rights_status: "synthetic_only_not_market_evidence",
    ...overrides,
  }));

  for (const overrides of [
    { weights: [] },
    { weights: true },
    { weights: { AAA: true }, cash_weight: 0.75 },
    { weights: { AAA: Number.NaN }, cash_weight: 0.75 },
    { weights: { AAA: -0.01 }, cash_weight: 1.01 },
    { weights: { "bad symbol": 0.25 }, cash_weight: 0.75 },
    { weights: { AAA: 0.25, aaa: 0.25 }, cash_weight: 0.5 },
    { weights: { AAA: 0.8 }, cash_weight: 0.8 },
  ]) {
    await assert.rejects(target(overrides), /Invalid target allocation/);
  }

  const toleratedRoundoff = await target({ weights: { AAA: 0.6, BBB: 0.4000000000005 }, cash_weight: 0 });
  assert.deepEqual(toleratedRoundoff.weights, { AAA: 0.6, BBB: 0.4000000000005 });
});

test("a forbidden target snapshot leaves the account's actual allocation available", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("target unavailable", { status: 403 });
  try {
    await assert.rejects(fetchPaperAccountTarget("paper-account", api.getPaperAccountTarget));
  } finally {
    globalThis.fetch = originalFetch;
  }

  const [actual] = paperAllocationRows(
    [{ symbol: "AAA", quantity: 1, market_value_usd: 40 }],
    60,
    100,
    null,
  );
  assert.equal(actual.actualWeight, 0.4);
  assert.equal(actual.targetWeight, null);
});

test("leaves allocation unavailable when values are invalid or equity is nonpositive", () => {
  assert.equal(equityWeight(25, 100), 0.25);
  assert.equal(equityWeight(0, 100), 0);
  assert.equal(equityWeight(25, 0), null);
  assert.equal(equityWeight(25, -100), null);
  assert.equal(equityWeight(Number.NaN, 100), null);
  assert.equal(equityWeight(25, Number.POSITIVE_INFINITY), null);
});
