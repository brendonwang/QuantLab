import assert from "node:assert/strict";
import test from "node:test";
import { parseEligibilityCsv } from "./eligibility-csv.mjs";

test("parses explicit memberships, uppercases symbols, and sorts sessions and symbols", () => {
  assert.deepEqual(parseEligibilityCsv("\uFEFFsession,symbol\r\n2024-02-01,spy\r\n2024-01-31,BRK.B\r\n2024-02-01,aaa\r\n"), {
    "2024-01-31": ["BRK.B"],
    "2024-02-01": ["AAA", "SPY"],
  });
});

test("rejects an empty file and a header with no membership rows", () => {
  assert.throws(() => parseEligibilityCsv(""), /at least one membership row/);
  assert.throws(() => parseEligibilityCsv("session,symbol\n"), /at least one membership row/);
});

test("rejects duplicate membership after case normalization", () => {
  assert.throws(() => parseEligibilityCsv("session,symbol\n2024-01-01,spy\n2024-01-01,SPY"), /duplicate membership/);
});

test("rejects malformed headers, rows, dates, symbols, and silently padded values", () => {
  for (const csv of [
    "session, symbol\n2024-01-01,SPY",
    "session,symbol\n2024-01-01,SPY,extra",
    "session,symbol\n2024-02-30,SPY",
    "session,symbol\n2024-1-01,SPY",
    "session,symbol\n2024-01-01, SPY",
    "session,symbol\n2024-01-01,SPY ",
    "session,symbol\n2024-01-01,ÄBC",
    "session,symbol\n",
  ]) assert.throws(() => parseEligibilityCsv(csv));
});
