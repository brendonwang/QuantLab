import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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

test("dashboard strategy attribution uses the independently selected completed run", () => {
  const overview = readFileSync(new URL("./backtest-overview.tsx", import.meta.url), "utf8");

  assert.match(overview, /setLatestCompletedJob\(latestCompleted\)/);
  assert.match(overview, /!latestCompletedJob \? <span>Each backtest selects/);
  assert.doesNotMatch(overview, /jobs\.find\(job => job\.status === "completed"\)/);
});
