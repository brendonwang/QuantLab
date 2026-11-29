import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("./settings-panel.tsx", import.meta.url), "utf8");

test("risk limit input is disabled while its save is pending", () => {
  const input = source.match(/<input id="local-paper-symbol-weight"[^>]*>/)?.[0];
  assert.ok(input, "risk limit input must exist");
  assert.match(input, /disabled=\{riskBusy \|\| maxSymbolWeight === null\}/);
});

test("editing the risk limit clears a stale validation error", () => {
  assert.match(source, /onChange=\{event => \{ setRiskWeight\(event\.target\.value\); setRiskError\(""\); setRiskSaved\(false\); \}\}/);
});

test("settings diagnostics loading state is announced to assistive technology", () => {
  assert.match(source, /<div className="settings-state" role="status" aria-live="polite">Loading local diagnostics/);
});

test("calculated storage totals update a persistent status region", () => {
  assert.match(source, /<div role="status">\{storageUsage && <p className="settings-state">Managed storage total:/);
});

test("failed diagnostics refresh labels the retained snapshot as stale", () => {
  assert.match(source, /\{logRefreshError && <p className="error-banner" role="alert">\{logRefreshError\} Showing the last successful diagnostics and service log; they may be stale\.<\/p>\}/);
});

test("clearing saved credentials also clears the matching password drafts", () => {
  const clear = source.match(/async function clearCredentials[\s\S]*?\n  }\n/)?.[0];
  assert.ok(clear, "credential clearing handler must exist");
  assert.match(clear, /await api\.clearProviderCredentials\(provider\);\s*if \(provider === "tiingo"\) \{\s*setTiingoToken\(""\);\s*\} else \{\s*setAlpacaApiKey\(""\);\s*setAlpacaSecretKey\(""\);\s*\}/);
});

test("storage table has an accessible caption and column headers", () => {
  const wrapper = source.match(/<div className="table-scroll"([^>]*)><table>(.*?)<\/table><\/div>/s);
  assert.ok(wrapper, "storage table must have a scroll wrapper");
  assert.match(wrapper[1], /role="region"/);
  assert.match(wrapper[1], /aria-label="Managed storage locations and usage table"/);
  assert.match(wrapper[1], /tabIndex=\{0\}/);
  const table = wrapper[2];
  assert.ok(table, "storage table must exist");
  assert.match(table, /<caption>Managed storage locations and usage<\/caption>/);
  assert.equal((table.match(/<th scope="col">/g) ?? []).length, 4);
});

test("storage table scroll region has a visible keyboard focus cue", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  assert.match(styles, /\.settings-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});

test("recent service log is a named, keyboard-scrollable region with a focus cue", () => {
  assert.match(source, /<pre className="settings-log" role="region" aria-label="Latest 100 service log lines" tabIndex=\{0\}>\{diagnostics\.log\.lines\.join\("\\n"\)\}<\/pre>/);
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  assert.match(styles, /\.settings-section \.settings-log:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});

test("backup, restore, and reset command blocks are named keyboard-scrollable regions", () => {
  for (const [label, command] of [["Backup commands", "backup"], ["Restore commands", "restore"], ["Reset commands", "reset"]]) {
    assert.match(source, new RegExp(`<pre className="settings-log" role="region" aria-label="${label}" tabIndex=\\{0\\}>\\{commands\\?\\.${command}`));
  }
});

test("missing paper risk settings leave diagnostics visible and risk editing disabled", () => {
  assert.match(source, /maxSymbolWeight === null \? "Unavailable"/);
  assert.match(source, /Paper trading remains blocked until this risk limit is restored\./);
  assert.match(source, /disabled=\{riskBusy \|\| maxSymbolWeight === null \|\| credentialBusy/);
});

test("settings shows background worker health and explains degraded service state", () => {
  assert.match(source, /<dt>BACKTEST WORKER THREAD<\/dt><dd>\{diagnostics\.workers\.backtest\}<\/dd>/);
  assert.match(source, /<dt>SUPERVISED PAPER WORKER THREAD<\/dt><dd>\{diagnostics\.workers\.supervised_paper_sessions\}<\/dd>/);
  assert.match(source, /diagnostics\.status === "degraded"/);
  assert.match(source, /A background worker thread is unavailable\./);
  assert.match(source, /Worker status reports thread liveness only/);
});

test("Alpaca settings describe local raw, adjusted, and action snapshots without claims", () => {
  const alpaca = source.match(/<h3>Alpaca historical data<\/h3>(.*?)<\/section>/s)?.[1];
  assert.ok(alpaca, "Alpaca historical data section must exist");
  assert.match(alpaca, /stores raw and all-adjusted bars plus a corporate-action snapshot locally/);
  assert.match(alpaca, /Provider rights and action completeness remain unverified/);
  assert.match(alpaca, /does not upload market data to Colab/);
  assert.doesNotMatch(alpaca, /does not import corporate actions, adjusted history/);
});

test("Settings distinguishes complete v2 reviews from v1 reviews with unknown scopes", () => {
  assert.match(source, /function rightsReviewCompleteness\(review: RightsReview\)/);
  assert.match(source, /review\.rights_review_version === 2[\s\S]*"v2 complete schema"/);
  assert.match(source, /"v1 incomplete: personal research, local visualization, and redistribution are unknown"/);
  assert.match(source, /\["Personal research", review\.personal_research_allowed\]/);
  assert.match(source, /\["Local visualization", review\.local_visualization_allowed\]/);
  assert.match(source, /\["Redistribution", review\.redistribution_allowed\]/);
  assert.match(source, /<dt>REVIEW VERSION<\/dt><dd>\{rightsReviewCompleteness\(diagnostics\.alpaca_market_data\.rights_review\)\}<\/dd>/);
});
