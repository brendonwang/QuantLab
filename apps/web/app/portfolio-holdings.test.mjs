import assert from "node:assert/strict";
import test from "node:test";
import { endingShareState } from "./portfolio-holdings.ts";

test("distinguishes an all-cash result from unavailable ending positions", () => {
  assert.equal(endingShareState({}), "all-cash");
  assert.equal(endingShareState({ AAA: 2 }), "holdings");
  assert.equal(endingShareState(undefined), "unavailable");
});
