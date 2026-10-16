import assert from "node:assert/strict";
import test from "node:test";
import { latestCompletedBacktest } from "./dashboard-backtest.ts";

test("latest completed lookup filters before limiting away older completed jobs", async () => {
  const queued = { id: 51, status: "queued" };
  const completed = { id: 1, status: "completed" };
  let requestedStatus;
  const latest = await latestCompletedBacktest(async status => {
    requestedStatus = status;
    return [completed];
  });

  assert.equal(requestedStatus, "completed");
  assert.equal(latest, completed);
  assert.notEqual(latest, queued);
});
