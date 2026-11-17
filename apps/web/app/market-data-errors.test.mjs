import assert from "node:assert/strict";
import test from "node:test";
import { marketDataErrorMessage } from "./market-data-errors.mjs";

test("market-data API errors show the response detail without JSON wrapping", () => {
  assert.equal(
    marketDataErrorMessage(new Error('{"detail":"provider review must permit persistent market-data retention"}'), "fallback"),
    "provider review must permit persistent market-data retention",
  );
});

test("market-data errors preserve plain text and use fallbacks for non-errors", () => {
  assert.equal(marketDataErrorMessage(new Error("network unavailable"), "fallback"), "network unavailable");
  assert.equal(marketDataErrorMessage(null, "fallback"), "fallback");
});

test("market-data status aborts keep their specific timeout message", () => {
  assert.equal(marketDataErrorMessage(new DOMException("aborted", "AbortError"), "fallback"), "The market data status request timed out.");
});
