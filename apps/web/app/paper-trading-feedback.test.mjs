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

test("switching local accounts clears account-scoped feedback and session results", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const selectorStart = source.indexOf("<label>ACCOUNT<select");
  const selectorEnd = source.indexOf("</select>", selectorStart);
  const accountSelector = source.slice(selectorStart, selectorEnd);

  assert.notEqual(selectorStart, -1);
  for (const statement of [
    'setError("")',
    'setNotice("")',
    'setSupervisedSessions([])',
    'setSupervisedSessionsStale(false)',
    'setSupervisedError("")',
    'setSupervisedNotice("")',
  ]) {
    assert.ok(accountSelector.includes(statement), `missing ${statement} on account switch`);
  }
  assert.match(
    source,
    /await loadDetail\(accountId\);\s*if \(requestId !== supervisedRequestId\.current \|\| accountId !== supervisedAccountId\.current\) return;/,
  );
});

test("an unavailable Alpaca snapshot does not report emergency stops as inactive", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const smoke = readFileSync(new URL("../../../scripts/colab_browser_smoke.py", import.meta.url), "utf8");
  const refresh = source.slice(source.indexOf("const refreshAlpaca"), source.indexOf("async function runAlpaca"));

  assert.match(refresh, /setAlpacaStateKnown\(false\)/);
  assert.match(refresh, /setAlpacaStateKnown\(true\)/);
  assert.match(source, /Emergency stop · \{!alpacaStateKnown \? "state unavailable" : alpacaStoppedAccounts\.length/);
  assert.match(smoke, /Alpaca paper snapshot is unavailable\.[\s\S]*?Emergency stop · state unavailable/);
  assert.doesNotMatch(smoke, /Emergency stop · not active for any Alpaca paper account/);
});

test("refreshing Alpaca clears old feedback but preserves a new action failure", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const refresh = source.slice(source.indexOf("const refreshAlpaca"), source.indexOf("async function runAlpaca"));
  const actions = source.slice(source.indexOf("async function runAlpaca"), source.indexOf("async function submitAlpacaOrder"));

  assert.match(refresh, /setAlpacaError\(""\);\s*setAlpacaNotice\(""\);\s*setAlpacaBusy\(true\)/);
  assert.equal((actions.match(/setAlpacaError\(refreshed \? message : `\$\{message\} The latest account\/order state could not be verified\.`\)/g) ?? []).length, 2);
});

test("refreshing local accounts clears stale action feedback before loading", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const refresh = source.slice(source.indexOf("const refresh = useCallback"), source.indexOf("const refreshSupervisedSessions"));

  assert.match(refresh, /setError\(""\);\s*setNotice\(""\);\s*setDetail\(null\)/);
});

test("Alpaca emergency stop reports when its follow-up snapshot cannot be verified", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const stop = source.slice(source.indexOf("async function stopAlpacaAccount"), source.indexOf("async function submitAlpacaOrder"));

  assert.match(stop, /const refreshed = await refreshAlpaca\(\)/);
  assert.match(stop, /setAlpacaNotice\(refreshed \? success : `\$\{success\} The snapshot refresh failed; use Refresh account to verify the latest state\.`\)/);
});

test("stale Alpaca signal data tells the operator to refresh the bar before retrying", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const order = source.slice(source.indexOf("async function submitAlpacaOrder"), source.indexOf("\n  const refresh = useCallback"));

  assert.match(order, /isStaleAlpacaSignalDataError\(error\)/);
  assert.match(order, /Alpaca bar needs a verified refresh after 7 p\.m\. ET before retrying this order\./);
});

test("Paper Trading tables have accessible captions and column headers", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const tables = [...source.matchAll(/<table>([\s\S]*?)<\/table>/g)].map(([, table]) => table);
  const scrollRegions = [...source.matchAll(/<div className="table-scroll"([^>]*)>/g)];

  assert.equal(tables.length, 6);
  assert.equal((source.match(/<table>/g) ?? []).length, tables.length);
  assert.equal(scrollRegions.length, tables.length);
  scrollRegions.forEach(([, attributes], index) => {
    const caption = tables[index].match(/<caption>([^<]+)<\/caption>/)?.[1];
    assert.match(attributes, /role="region"/);
    assert.match(attributes, /tabIndex=\{0\}/);
    assert.equal(attributes.match(/aria-label="([^"]+)"/)?.[1], `${caption} table`);
  });
  for (const table of tables) {
    assert.match(table, /<caption>[^<]+<\/caption>/);
    const headers = [...table.matchAll(/<th\b([^>]*)>/g)];
    assert.ok(headers.length > 0);
    assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
  }
});

test("Paper Trading table scroll regions show keyboard focus", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(styles, /\.paper-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});
