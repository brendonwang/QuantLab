import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { loadLatestPortfolioResult } from "./portfolio-result.mjs";

test("portfolio loading state is announced to assistive technology", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /loading \? <div className="state" role="status" aria-live="polite">Loading persisted backtest/);
});

test("portfolio account and target regions expose their refresh state", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /className="portfolio-detail portfolio-current" aria-labelledby="portfolio-paper-title" aria-busy=\{paperLoading\}/);
  assert.match(source, /className="portfolio-target" aria-labelledby="portfolio-target-title" aria-busy=\{paperTargetLoading\}/);
  assert.match(source, /paperTargetLoading \? "Loading…" : percent\(row\.targetWeight\)/);
});

test("portfolio account switching and competing refreshes cannot reuse stale targets", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");
  const targetLoader = source.split("const loadPaperTarget = useCallback(async (accountId: string) => {")[1]?.split("}, []);")[0] ?? "";
  const selection = source.split("function selectPaperAccount(accountId: string)")[1]?.split("\n  useEffect(() => {")[0] ?? "";
  const historyEffect = source.split("  useEffect(() => {\n    let cancelled = false;\n    setLoading(true);")[1]?.split("\n  }, [refreshKey, retryKey]);")[0] ?? "";

  assert.match(selection, /paperAccountIdRef\.current = accountId/);
  assert.match(selection, /setPaperDetail\(null\)/);
  assert.match(selection, /const requestId = \+\+paperDetailRequestId\.current/);
  assert.match(selection, /requestId !== paperDetailRequestId\.current/);
  assert.match(selection, /void loadPaperTarget\(accountId\)/);
  assert.match(targetLoader, /setPaperTarget\(null\)/);
  assert.match(targetLoader, /requestId !== paperTargetRequestId\.current/);
  assert.match(targetLoader, /requestId === paperTargetRequestId\.current/);
  assert.match(historyEffect, /api\.listBacktests\("failed"\)[\s\S]*if \(!cancelled\) setLatestFailure/);
  assert.match(historyEffect, /if \(!cancelled && result\) setArtifact\(result\)/);
  assert.match(historyEffect, /if \(!cancelled\) setError/);
  assert.match(historyEffect, /return \(\) => \{\s*cancelled = true;\s*\}/);
  assert.match(source, /paperTarget\.status === "blocked" \|\| paperTarget\.status === "failed"/);
  assert.match(source, /Signal processing did not complete/);
  assert.match(source, /paperTargetError \? <p className="portfolio-muted" role="alert">/);
  assert.match(source, /error \? <div className="state empty" role="alert">/);
});

test("retrying the account list preserves the preferred account after a temporary failure", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");
  const listFailure = source.split("accounts = await api.listPaperAccountReferences();")[1]?.split("return;")[0] ?? "";

  assert.match(listFailure, /setPaperAccounts\(\[\]\)/);
  assert.doesNotMatch(listFailure, /paperAccountIdRef\.current\s*=/);
  assert.doesNotMatch(listFailure, /savePaperAccountId/);
  assert.match(source, /paperAccountIdRef\.current \|\| storedPaperAccountId\(\)/);
  assert.match(source, /preferredPaperAccountId\(accounts, preferredId\)/);
});

test("portfolio restores the saved account only when it remains available", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");
  const selection = source.split("function selectPaperAccount(accountId: string)")[1]?.split("useEffect(() =>")[0] ?? "";

  assert.match(source, /window\.localStorage\.getItem\(PAPER_ACCOUNT_PREFERENCE_KEY\)/);
  assert.match(source, /window\.localStorage\.setItem\(PAPER_ACCOUNT_PREFERENCE_KEY, accountId\)/);
  assert.match(source, /const preferredId = paperAccountIdRef\.current \|\| storedPaperAccountId\(\)/);
  assert.match(source, /preferredPaperAccountId\(accounts, preferredId\)/);
  assert.match(source, /savePaperAccountId\(accountId\)/);
  assert.match(selection, /savePaperAccountId\(accountId\)/);
});

test("portfolio empty state is announced to assistive technology", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /<div className="state empty" role="status" aria-live="polite">No completed backtest results yet/);
});

test("portfolio displays the loaded artifact run identifier", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /<span>BACKTEST RUN<\/span>/);
  assert.match(source, /\{artifact\.run_id\}/);
});

test("portfolio table scroll regions have a visible keyboard focus style", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const regions = [...source.matchAll(/<div className="table-scroll"([^>]*)>/g)];

  assert.equal(regions.length, 3);
  for (const [, attributes] of regions) {
    assert.match(attributes, /role="region"/);
    assert.match(attributes, /aria-label="[^"]+"/);
    assert.match(attributes, /tabIndex=\{0\}/);
  }
  assert.match(styles, /\.portfolio-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});

test("portfolio separates a stale-aware local simulated account from backtest history", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  for (const label of ["Local paper account", "LOCAL SIMULATED", "Selected account", "MARKED EQUITY", "CASH ALLOCATION", "Actual value (USD)", "Actual weight", "Target weight", "Actual data status", "Actual data session", "Supervised target allocation", "Target signal session", "Historical backtest portfolio"]) {
    assert.ok(source.includes(label), `missing ${label}`);
  }
  assert.match(source, /api\.listPaperAccountReferences\(\)/);
  assert.match(source, /fetchPaperAccountDetail\(accountId, api\.getPaperTradingAccount\)/);
  assert.match(source, /fetchPaperAccountTarget\(accountId, api\.getPaperAccountTarget\)/);
  assert.match(source, /setPaperTarget\(null\)/);
  assert.match(source, /requestId !== paperTargetRequestId\.current/);
  assert.match(source, /Previous supervised session snapshot/);
  assert.match(source, /No supervised target snapshot for this account yet/);
  assert.match(source, /Target snapshot is unavailable/);
  assert.match(source, /do not confirm that orders were accepted or filled/);
  assert.match(source, /Synthetic-only target · not market evidence/);
  assert.doesNotMatch(source, /paperTarget\.(?:planned_order_ids|durable_order_intent_ids)/);
  assert.match(source, /latest common stored close and may be stale/);
  assert.match(source, /not broker or live account data/);
  assert.match(source, /detailRequestId !== paperDetailRequestId\.current/);
  assert.match(source, /setPaperDetail\(null\)/);
  assert.match(source, /No local simulated accounts yet/);
  assert.match(source, /Local simulated account data is unavailable/);
  assert.match(source, /Loading local simulated account/);
  assert.match(source, /paperAllocationRows\(paperDetail\.account\.positions, paperDetail\.account\.cash_usd, paperDetail\.account\.equity_usd, paperTarget\)/);
  assert.match(source, /Use Refresh account after changes in Paper Trading to fetch a new snapshot/);
  assert.ok(source.indexOf("Target signal session ·") < source.indexOf('aria-label="Actual and target allocation table"'));
});

test("portfolio shows persisted signal-time optimizer diagnostics without implying fills", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  for (const label of ["EXPECTED RETURN (5 SESSIONS)", "EXPECTED RISK (5 SESSIONS)", "GROSS TURNOVER", "MODELED COST", "Applied constraints ·", "Actual sector exposure ·", "Target sector exposure ·"]) {
    assert.ok(source.includes(label), `missing ${label}`);
  }
  assert.match(source, /paperTarget\?\.optimizer_diagnostics/);
  assert.match(source, /paperTarget\?\.optimizer_inputs/);
  assert.match(source, /\{targetDiagnostics \? <>/);
  assert.match(source, /value == null \|\| !Number\.isFinite\(value\) \? "Unavailable"/);
  assert.match(source, /Expected risk is the unannualized standard deviation of five-session returns/);
  assert.match(source, /Modeled cost is based on assumptions, not observed fills/);
  assert.match(source, /commission \$\{decimal\(targetCostModel\.commission_bps\)\} bps/);
  assert.match(source, /slippage \$\{decimal\(targetCostModel\.slippage_bps\)\} bps/);
  assert.match(source, /Sector exposure reflects operator-supplied mappings/);
  assert.match(source, /Optimizer diagnostics are unavailable for this target/);
  assert.match(source, /Signal processing did not complete\. See Paper Trading for session status/);
  assert.doesNotMatch(source, /paperTarget\.error/);
});

test("portfolio labels liquidity and sector constraints unavailable when their inputs are incomplete", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /constraints\.average_daily_dollar_volume != null && constraints\.portfolio_equity != null/);
  assert.match(source, /constraints\.average_daily_dollar_volume == null && constraints\.portfolio_equity == null/);
  assert.match(source, /"Liquidity limit unavailable"/);
  assert.match(source, /constraints\.sector_exposures != null[\s\S]*diagnostics\?\.sector_classifications != null/);
  assert.match(source, /constraints\.max_sector_exposure != null && hasClassifications/);
  assert.match(source, /"Sector cap unavailable"/);
  assert.match(source, /optimizerConstraintText\(targetOptimizerInputs, targetDiagnostics\)/);
});

test("portfolio reports no sector cap when exposure mappings exist without a cap", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /const noSectorCap = constraints\.max_sector_exposure == null;/);
});

test("local account identifiers wrap inside the mobile metrics grid", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(styles, /\.portfolio-current-metrics>div:first-child\{min-width:0\}/);
  assert.match(styles, /\.portfolio-current-metrics>div:first-child strong\{overflow-wrap:anywhere\}/);
});

test("portfolio fact grid keeps the separator before its final single card", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  for (const label of ["BACKTEST RUN", "FINAL SNAPSHOT DATE", "FINAL SIMULATED TOTAL EQUITY", "FINAL SIMULATED CASH", "ALLOCATION METHOD"]) {
    assert.match(source, new RegExp(`<div><span>${label}</span>`));
  }
  assert.match(styles, /\.portfolio-facts>div:last-child\{border-bottom:0\}/);
});

test("portfolio labels and table headings meet normal-text contrast", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const root = styles.match(/:root\{([^}]+)\}/)?.[1] ?? "";
  const variable = name => root.match(new RegExp(`--${name}:(#[0-9a-f]{6})`, "i"))?.[1];
  const muted = variable("muted");
  const panel = variable("panel");
  const background = variable("bg");
  const covered = [
    /\.portfolio-facts span,.portfolio-detail dt\{[^}]*\}/,
    /\.portfolio-detail h3 span\{[^}]*\}/,
    /\.portfolio-detail caption\{[^}]*\}/,
    /\.portfolio-history-title span\{[^}]*\}/,
    /\.portfolio-section th\{[^}]*\}/,
  ];
  const channel = hex => {
    const value = Number.parseInt(hex, 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  const luminance = hex => [1, 3, 5].reduce((total, start, index) => total + channel(hex.slice(start, start + 2)) * [0.2126, 0.7152, 0.0722][index], 0);
  const contrast = (first, second) => {
    const [lighter, darker] = [luminance(first), luminance(second)].sort((a, b) => b - a);
    return (lighter + 0.05) / (darker + 0.05);
  };

  assert.ok(muted && panel && background);
  for (const selector of covered) assert.match(styles.match(selector)?.[0] ?? "", /color:var\(--muted\)/);
  assert.ok(contrast(muted, panel) >= 4.5);
  assert.ok(contrast(muted, background) >= 4.5);
});

test("portfolio marks invalid final cash percentages unavailable", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  assert.match(source, /Number\.isFinite\(final\.cash\).*Number\.isFinite\(final\.equity\)/);
  assert.match(source, /cashPercent == null \|\| !Number\.isFinite\(cashPercent\)/);
});

test("portfolio presents historical actual and target weights with diagnostics and constraints", () => {
  const source = readFileSync(new URL("./portfolio-panel.tsx", import.meta.url), "utf8");

  for (const label of ["Signal-close actual allocation", "Next-session target allocation", "Expected return (5 sessions)", "Expected risk (5 sessions)", "Gross turnover", "Estimated cost", "Actual sector exposure", "Target sector exposure", "Configured constraints:"]) {
    assert.ok(source.includes(label), `missing ${label}`);
  }
  assert.match(source, /allocationRows\(event\.actual_weights, event\.weights\)/);
  assert.match(source, /allocationRows\(event\.weights, event\.actual_weights\)/);
  assert.match(source, /symbols = \[\.\.\.new Set/);
  assert.match(source, /weights\[symbol\] \?\? 0/);
  assert.match(source, /: "Cash only"/);
  assert.match(source, /Sector exposure reflects operator-supplied mappings used at each signal date/);
  assert.match(source, /These are not live holdings or current portfolio weights/);
  assert.match(source, /Latest failed backtest #/);
  assert.match(source, /api\.listBacktests\("failed"\)/);
  assert.match(source, /function grossTurnover\(/);
  assert.match(source, /grossTurnover\(event\.actual_weights, event\.weights\)/);
  assert.match(source, /if \(weights == null\) return "Unavailable"/);
  assert.match(source, /diagnostics\?\.actual_sector_exposure/);
});

test("portfolio retries a failed result request for the same completed backtest", async () => {
  const jobs = [{ id: 42, status: "completed" }];
  const loadedIds = [];
  let failedJobId = null;
  let listCalls = 0;
  let resultCalls = 0;
  const list = async () => { listCalls += 1; return jobs; };
  const getResult = async id => {
    loadedIds.push(id);
    resultCalls += 1;
    if (resultCalls === 1) throw new Error("temporary failure");
    return { run_id: "run-42" };
  };
  const onJobId = id => { failedJobId = id; };

  await assert.rejects(loadLatestPortfolioResult(list, getResult, onJobId, null));
  const result = await loadLatestPortfolioResult(list, getResult, onJobId, failedJobId);

  assert.equal(result.run_id, "run-42");
  assert.equal(listCalls, 1);
  assert.deepEqual(loadedIds, [42, 42]);
});
