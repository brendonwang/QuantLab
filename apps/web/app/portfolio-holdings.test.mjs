import assert from "node:assert/strict";
import test from "node:test";
import { endingShareState, equityWeight, preferredPaperAccountId } from "./portfolio-holdings.ts";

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

test("leaves allocation unavailable when values are invalid or equity is nonpositive", () => {
  assert.equal(equityWeight(25, 100), 0.25);
  assert.equal(equityWeight(0, 100), 0);
  assert.equal(equityWeight(25, 0), null);
  assert.equal(equityWeight(25, -100), null);
  assert.equal(equityWeight(Number.NaN, 100), null);
  assert.equal(equityWeight(25, Number.POSITIVE_INFINITY), null);
});
