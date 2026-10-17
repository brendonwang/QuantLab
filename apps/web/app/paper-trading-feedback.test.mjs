import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("paper and Alpaca actions keep their feedback in separate regions", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const alpacaActions = source.slice(source.indexOf("async function runAlpaca"), source.indexOf("const refresh = useCallback"));
  const localActions = source.slice(source.indexOf("async function run<T>"), source.indexOf("const orders = detail"));

  assert.match(alpacaActions, /setAlpacaError\(/);
  assert.match(alpacaActions, /setAlpacaNotice\(/);
  assert.doesNotMatch(alpacaActions, /setError\(|setNotice\(/);
  assert.match(localActions, /setError\(/);
  assert.match(localActions, /setNotice\(/);
  assert.match(source, /\{alpacaError && <div className="bt-error" role="alert">\{alpacaError\}/);
  assert.match(source, /\{alpacaNotice && <p className="paper-notice" role="status">\{alpacaNotice\}/);
});
