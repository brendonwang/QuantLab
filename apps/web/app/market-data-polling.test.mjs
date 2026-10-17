import assert from "node:assert/strict";
import test from "node:test";
import { waitForIngestion } from "./market-data-polling.mjs";

const job = status => ({ id: 7, status });

test("a nonterminal ingestion returns control after its wait window", async () => {
  let clock = 0;
  let requests = 0;
  const statuses = [];
  const result = await waitForIngestion(
    7,
    async id => {
      assert.equal(id, 7);
      requests += 1;
      return job("running");
    },
    status => statuses.push(status),
    {
      timeoutMs: 2_500,
      pollIntervalMs: 1_000,
      now: () => clock,
      sleep: async milliseconds => { clock += milliseconds; },
    },
  );

  assert.equal(result, null);
  assert.equal(clock, 2_500);
  assert.equal(requests, 3);
  assert.deepEqual(statuses, ["running", "running", "running"]);
});

test("a terminal ingestion result is returned within the wait window", async () => {
  let clock = 0;
  const replies = [job("queued"), job("running"), job("completed")];
  const statuses = [];
  const result = await waitForIngestion(
    7,
    async () => replies.shift(),
    status => statuses.push(status),
    {
      timeoutMs: 5_000,
      pollIntervalMs: 1_000,
      now: () => clock,
      sleep: async milliseconds => { clock += milliseconds; },
    },
  );

  assert.equal(result.status, "completed");
  assert.deepEqual(statuses, ["queued", "running"]);
  assert.equal(clock, 2_000);
});

test("failed ingestion remains distinguishable from a still-running timeout", async () => {
  const failure = { ...job("failed"), error: "market-data ingestion failed" };
  const result = await waitForIngestion(7, async () => failure, () => {}, { timeoutMs: 1_000 });

  assert.equal(result.status, "failed");
  assert.equal(result.error, "market-data ingestion failed");
});
