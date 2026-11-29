import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { marketDataErrorMessage } from "./market-data-errors.mjs";
import { operatorRightsReviewCoverage } from "./market-data-provenance.mjs";

const source = await readFile(new URL("./market-data-panel.tsx", import.meta.url), "utf8");
const apiClient = await readFile(new URL("./api-client.ts", import.meta.url), "utf8");
const styles = await readFile(new URL("./globals.css", import.meta.url), "utf8");
const marketPanelStyles = await readFile(new URL("./market-data-panel.module.css", import.meta.url), "utf8");

test("Market Data workflows and returned history have navigable headings", () => {
  for (const id of ["market-retrieval-title", "market-csv-title", "market-search-title"]) {
    assert.match(source, new RegExp(`<section className=\\{styles\\.workflow\\} aria-labelledby="${id}">[\\s\\S]*?<h3 id="${id}"`));
  }
  assert.match(source, /<section className=\{styles\.results\} aria-labelledby="market-results-title">[\s\S]*?<h3 id="market-results-title"/);
  assert.match(marketPanelStyles, /\.workflows\s*\{\s*display:\s*grid;/);
  assert.match(marketPanelStyles, /\.workflowTitle\s*\{\s*margin:/);
});

test("Market Data controls stack on narrow phone screens", () => {
  assert.match(styles, /@media\(max-width:400px\)\{\.market-controls\{grid-template-columns:minmax\(0,1fr\)\}\}/);
});

test("wide Market Data tables are named keyboard-scrollable regions", () => {
  const wrappers = [...source.matchAll(/<div className="table-scroll"([^>]*)>/g)];
  assert.equal(wrappers.length, 4);
  assert.ok(wrappers.every(([, attributes]) =>
    /\brole="region"/.test(attributes) && /\baria-label="[^"]+"/.test(attributes) && /\btabIndex=\{0\}/.test(attributes),
  ));
  assert.match(styles, /\.market-data-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/);
});

test("Market Data help text wraps long tokens", () => {
  assert.match(styles, /\.market-data-section \.market-help\{overflow-wrap:anywhere\}/);
  assert.match(source, /<div className="market-help" role="status">Quality report unavailable:/);
});

test("default ingestion end date is the previous UTC calendar day", () => {
  assert.match(source, /const yesterday = new Date\(today\);\s*yesterday\.setUTCDate\(yesterday\.getUTCDate\(\) - 1\);/);
  assert.match(source, /const \[end, setEnd\] = useState\(yesterday\.toISOString\(\)\.slice\(0, 10\)\);/);
});

test("daily chart reserves room for price labels before plotting bars", () => {
  const start = source.indexOf("function priceChart(");
  const end = source.indexOf("\nexport default function MarketDataPanel", start);
  assert.ok(start >= 0 && end > start);
  const compiled = ts.transpileModule(`exports.priceChart = ${source.slice(start, end)};`, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const exports = {};
  runInNewContext(compiled, { exports, require: createRequire(import.meta.url) });
  const bars = Array.from({ length: 250 }, (_, index) => ({
    symbol: "SPY", session: new Date(Date.UTC(2026, 0, index + 1)).toISOString().slice(0, 10),
    open: 99, high: 101, low: 98, close: 100, volume: 100,
  }));
  const chart = renderToStaticMarkup(exports.priceChart(bars));
  const firstWickX = Number(chart.match(/<line x1="([\d.]+)" x2="\1" y1="/)?.[1]);

  assert.ok(firstWickX > 60, `first candle x=${firstWickX} should clear the left price labels`);
});

test("a refreshed bar set does not retain its previous quality report", () => {
  const start = source.indexOf("async function loadStoredData(");
  const end = source.indexOf("async function pollIngestion(", start);
  assert.ok(start >= 0 && end > start);
  assert.match(source.slice(start, end), /setBars\(retrieved\);\s*setQuality\(null\);[\s\S]*?api\.getMarketDataQuality/);
});

test("synthetic demo quality only loads after its persisted bars load", () => {
  const start = source.indexOf("  async function loadDemo()");
  const end = source.indexOf("\n  const providers", start);
  assert.ok(start >= 0 && end > start);
  const loadDemo = source.slice(start, end);
  const barsTry = loadDemo.indexOf("try {\n        setBars(await api.getMarketData");
  const qualityRequest = loadDemo.indexOf("setQuality(await api.getMarketDataQuality");
  const barsCatch = loadDemo.indexOf("} catch (err) {\n        setError(`Demo and strategy were saved");
  assert.ok(barsTry >= 0 && qualityRequest > barsTry && barsCatch > qualityRequest);
});

test("ingestion warns when browser storage cannot preserve recovery state", () => {
  assert.match(source, /recoverySaved = savePendingIngestion\(activeIngestion\)/);
  assert.match(source, /Browser storage could not save this job's recovery state; keep this page open to check status\./);
  assert.match(source, /pollIngestion\(pending, recoverySaved\)/);
});

test("pending-job notice only promises refresh when the selected history matches", () => {
  assert.match(source, /if \(symbol\.trim\(\) === pending\.symbol && start === pending\.start && end === pending\.end\) \{\s*await loadStoredData\(pending\);/);
  assert.match(source, /Use Check status to follow this job\. When a status check confirms completion, the persisted history and quality report refresh automatically if the selected symbol and date range match the job\./);
  assert.doesNotMatch(source, /Its results will be reported when it finishes\./);
  assert.doesNotMatch(source, /The persisted history and quality report will refresh when it finishes\./);
});

test("selection changes clear stale operation feedback without losing pending-job status", () => {
  assert.match(source, /function clearSelectedHistory\(\) \{\s*clearLoadedData\(\);\s*if \(!pendingIngestion\) setIngestionStatus\(""\);\s*\}/);
  assert.match(source, /onChange=\{\(event\) => \{ clearSelectedHistory\(\); setSymbol\(event\.target\.value\); \}\}/);
  assert.match(source, /onClick=\{\(\) => \{ clearSelectedHistory\(\); setSymbol\(instrument\.symbol\); \}\}/);
});

test("pending-ingestion rights and 503 failures do not retain loaded fixture rows", async () => {
  const clearStart = source.indexOf("  function clearLoadedData()");
  const clearEnd = source.indexOf("  async function searchStored(", clearStart);
  const checkStart = source.indexOf("  async function checkPendingIngestion()");
  const checkEnd = source.indexOf("  function submit(", checkStart);
  assert.ok(clearStart >= 0 && clearEnd > clearStart && checkStart >= 0 && checkEnd > checkStart);
  const handlers = `${source.slice(clearStart, clearEnd)}\n${source.slice(checkStart, checkEnd)}`;
  for (const detail of [
    "Alpaca rights review is not configured.",
    "provider review must permit persistent market-data retention",
    "Alpaca service unavailable (503).",
  ]) {
    const state = { bars: [{ symbol: "D077_FIXTURE" }], quality: { valid: true }, error: "", qualityError: "old report error", ingestionStatus: "", busy: "" };
    let refreshes = 0;
    await runInNewContext(`${handlers}\ncheckPendingIngestion();`, {
      pendingIngestion: { id: 77, symbol: "QQQ", start: "2026-01-01", end: "2026-01-02" },
      pendingRecoverySaved: true,
      pollIngestion: async () => { throw new Error(JSON.stringify({ detail })); },
      marketDataErrorMessage,
      setBars: (value) => { state.bars = value; },
      setQuality: (value) => { state.quality = value; },
      setError: (value) => { state.error = value; },
      setQualityError: (value) => { state.qualityError = value; },
      setIngestionStatus: (value) => { state.ingestionStatus = value; },
      setBusy: (value) => { state.busy = value; },
      loadStoredData: async () => { refreshes += 1; },
    });
    assert.equal(state.bars, null, detail);
    assert.equal(state.quality, null, detail);
    assert.equal(state.qualityError, "");
    assert.equal(state.error, detail);
    assert.match(state.ingestionStatus, /Could not confirm the status of market data job #77/);
    assert.doesNotMatch(state.ingestionStatus, /completed|imported|generated/i);
    assert.equal(refreshes, 0);
    assert.equal(state.busy, "");
  }
});

test("Market Data table headers declare their column scope", () => {
  const headers = [...source.matchAll(/<th\b([^>]*)>/g)];
  assert.ok(headers.length > 0);
  assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
  assert.match(source, /<th scope="col" aria-label="ACTIONS"><\/th>/);
});

test("stored daily bars render raw and adjusted OHLCV with scoped headers", () => {
  const tableStart = source.indexOf("<caption>Persisted daily bars");
  const tableEnd = source.indexOf("</table>", tableStart);
  assert.ok(tableStart >= 0 && tableEnd > tableStart);
  const table = source.slice(tableStart, tableEnd);
  for (const header of [
    "Session",
    "Raw open",
    "Raw high",
    "Raw low",
    "Raw close",
    "Raw volume (shares)",
    "Adjusted open",
    "Adjusted high",
    "Adjusted low",
    "Adjusted close",
    "Adjusted volume (shares)",
  ]) {
    assert.ok(table.includes(`<th scope="col">${header}</th>`), `missing column header: ${header}`);
  }
  for (const field of ["session", "open", "high", "low", "close", "volume"]) {
    assert.ok(table.includes(`<td>{bar.${field}}</td>`), `raw ${field} is not rendered`);
  }
  for (const field of ["adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close", "adjusted_volume"]) {
    assert.ok(table.includes(`<td>{bar.${field} ?? "—"}</td>`), `adjusted ${field} is not rendered`);
  }
});

test("stored-symbol and corporate-action tables have identifying captions", () => {
  assert.match(source, /<caption>Locally stored symbols matching the search<\/caption>/);
  assert.match(source, /<caption>Corporate actions reported in persisted daily bars<\/caption>/);
  assert.match(source, /<th scope="col">CASH DISTRIBUTION \/ POST-SPLIT SHARE · CURRENCY UNSPECIFIED<\/th>/);
});

test("stored-symbol actions identify the selected instrument", () => {
  assert.match(source, /aria-label=\{`Use \$\{instrument\.symbol\} as instrument symbol`\}/);
});

test("stored-symbol search reports matches only after the current request completes", async () => {
  const start = source.indexOf("  async function searchStored(");
  const end = source.indexOf("  async function loadStoredData(", start);
  assert.ok(start >= 0 && end > start);
  const handler = ts.transpileModule(`${source.slice(start, end)}\nsearchStored;`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;

  for (const results of [[], [{ symbol: "SPY" }]]) {
    let finishSearch;
    const response = new Promise((resolve) => { finishSearch = resolve; });
    const state = { didSearch: true, instruments: [{ symbol: "OLD" }], error: "old error" };
    const searchStored = runInNewContext(handler, {
      instrumentQuery: "SP",
      storedSearchId: { current: 0 },
      api: { searchStoredInstruments: () => response },
      marketDataErrorMessage,
      setDidSearch: (value) => { state.didSearch = value; },
      setStoredInstruments: (value) => { state.instruments = value; },
      setSearchError: (value) => { state.error = value; },
    });

    const pending = searchStored({ preventDefault() {} });
    assert.equal(state.didSearch, false, "pending searches must not announce a result count");
    assert.equal(state.instruments.length, 0, "previous matches must not remain during the new search");
    assert.equal(state.error, "");
    finishSearch(results);
    await pending;
    assert.equal(state.didSearch, true);
    assert.equal(state.instruments, results);
  }
});

test("stored-symbol search keeps an empty status region mounted before announcing results", () => {
  const status = source.split("\n").find((line) => line.includes('role="status"') && line.includes("storedInstruments.length"));
  assert.ok(status);
  const compiled = ts.transpileModule(`exports.render = ({ didSearch, searchError, storedInstruments }) => <>${status.trim()}</>;`, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const exports = {};
  runInNewContext(compiled, { exports, require: createRequire(import.meta.url) });

  for (const [didSearch, searchError, storedInstruments, message] of [
    [false, "", [], ""],
    [false, "", [{ symbol: "OLD" }], ""],
    [true, "Search unavailable", [], ""],
    [true, "", [], "No locally stored symbols matched this search."],
    [true, "", [{ symbol: "SPY" }], "1 locally stored symbol matched."],
    [true, "", [{ symbol: "SPY" }, { symbol: "QQQ" }], "2 locally stored symbols matched."],
  ]) {
    const html = renderToStaticMarkup(exports.render({ didSearch, searchError, storedInstruments }));
    assert.equal(html, `<p class="market-help" role="status">${message}</p>`);
  }
});

test("provider action provenance is typed and rendered as escaped event fields", () => {
  assert.match(apiClient, /corporate_action_events: CorporateActionEvent\[\]/);
  assert.match(apiClient, /record_sha256: string/);
  assert.match(source, /bars\?\.flatMap\(\(bar\) => bar\.corporate_action_events\)/);
  assert.match(source, /<caption>Persisted provider corporate-action event provenance<\/caption>/);
  assert.match(source, /\{event\.event_id\}[\s\S]*?\{event\.record_sha256\}/);
  assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
});

test("Market Data reports action-coverage counts without treating attestation as proof", () => {
  assert.match(source, /quality\.corporate_actions_status_counts\.verified[\s\S]*?quality\.corporate_actions_status_counts\.snapshot[\s\S]*?quality\.corporate_actions_status_counts\.unknown/);
  assert.match(source, /“verified” is an operator attestation, not independent proof/);
  assert.match(source, /Raw action-sensitive calculations require verified coverage for the full interval/);
});

test("empty results do not imply verified corporate-action coverage", () => {
  assert.match(source, /bars\.length === 0 \? "Corporate-action coverage cannot be assessed because no bars were returned\." : bars\.every\(\(bar\) => bar\.corporate_actions_status === "verified"\)/);
});

test("verified coverage does not claim no actions when provider event records are present", () => {
  assert.match(source, /bars\.every\(\(bar\) => bar\.corporate_actions_status === "verified"\) \? actions\.length === 0 && actionEvents\.length === 0 \? "No action values or provider events are reported for rows marked verified\." : "Reported action values or provider events are shown for rows marked verified\."/);
});

test("unverified coverage wording distinguishes reported events from missing records", () => {
  assert.match(source, /: actions\.length === 0 && actionEvents\.length === 0 \? "Corporate-action status is unverified for some or all rows\. No action values or provider events are reported, and their absence does not confirm that none occurred\." : "Corporate-action status is unverified for some or all rows\. Reported action values or provider events are shown, but coverage is unverified\."/);
});

test("operator-review coverage counts attested and legacy bars without a rights claim", () => {
  const coverage = operatorRightsReviewCoverage([
    { operator_rights_attestation: { provider: "fixture" } },
    { operator_rights_attestation: null },
  ]);
  assert.deepEqual(coverage, { reviewed: 1, total: 2, missing: 1 });
  assert.match(source, /Stored operator-review metadata: \{reviewCoverage\.reviewed\} of \{reviewCoverage\.total\} returned bars have an attestation; \{reviewCoverage\.missing\} have none/);
  assert.match(source, /This metadata does not establish legal clearance/);
});

test("operator rights v2 shows all six unverified scopes and legacy v1 stays incomplete", () => {
  assert.match(apiClient, /export type RightsReviewV1 = \{[\s\S]*rights_review_version\?: undefined;[\s\S]*personal_research_allowed\?: undefined;[\s\S]*local_visualization_allowed\?: undefined;[\s\S]*redistribution_allowed\?: undefined/);
  assert.match(apiClient, /export type RightsReviewV2 = \{\s*rights_review_version: 2;[\s\S]*personal_research_allowed: boolean;[\s\S]*local_visualization_allowed: boolean;[\s\S]*redistribution_allowed: boolean/);
  assert.match(source, /function rightsReviewSummary\(review: RightsReview\)/);
  assert.match(source, /review\.rights_review_version === 2/);
  for (const scope of ["local retention", "derived artifacts", "cloud processing", "personal research", "local visualization", "redistribution"]) {
    assert.ok(source.includes(scope), `missing displayed scope: ${scope}`);
  }
  assert.match(source, /legacy rights review v1 is incomplete[\s\S]*remain unknown/);
  assert.match(source, /unknown \(not recorded\)/);
  assert.match(source, /Unverified operator attestation\. This does not establish legal clearance\./);
});

test("stored rights attestations display the reviewed feed when present", () => {
  assert.match(source, /\{review\.plan_tier\}\{review\.feed \? <> · feed \{review\.feed\}<\/> : null\}/);
});

test("CSV import exposes provenance labels and the local retention boundary", () => {
  assert.match(source, /const \[csvProvider, setCsvProvider\] = useState<HistoricalDataProvider>\("alpaca"\)/);
  assert.match(source, /aria-label="Daily market data CSV" type="file" accept="\.csv,text\/csv"/);
  assert.match(source, /aria-label="CSV provider"/);
  assert.match(source, /aria-label="CSV license label"/);
  assert.match(source, /Import requires a configured v2 Tiingo or Alpaca review with local retention allowed/);
  assert.match(source, /plan-tier label must match that review/);
  assert.match(source, /select its reviewed feed/);
  assert.match(source, /operator attestation, not independent proof of provider rights/);
  assert.match(source, /csvProvider === "alpaca" \? csvFeed : undefined/);
  assert.match(source, /api\.importMarketDataCsv\(/);
  assert.match(apiClient, /importMarketDataCsv:[\s\S]*feed\?: AlpacaMarketDataFeed[\s\S]*provider === "alpaca" && feed/);
});

test("changing the CSV provider or Alpaca feed clears the prior plan-tier label", () => {
  const providerSelect = source.match(/<select aria-label="CSV provider"[\s\S]*?<\/select>/)?.[0];
  const feedSelect = source.match(/<select aria-label="Alpaca CSV feed"[\s\S]*?<\/select>/)?.[0];

  assert.ok(providerSelect);
  assert.ok(feedSelect);
  assert.match(providerSelect, /setCsvProvider\(event\.target\.value as HistoricalDataProvider\); setCsvLicense\(""\);/);
  assert.match(feedSelect, /setCsvFeed\(event\.target\.value as AlpacaMarketDataFeed\); setCsvLicense\(""\);/);
});

test("data origin uses persisted path metadata rather than operator labels", () => {
  assert.match(source, /if \(bar\.data_origin === "operator_csv"\) return "Operator-supplied CSV \(unverified\)"/);
  assert.match(source, /if \(bar\.data_origin === "provider_api"\) return "Provider API path \(source and rights not independently validated\)"/);
  assert.match(source, /if \(bar\.data_origin === "synthetic_generated"\) return "Synthetic \/ test data"/);
  assert.doesNotMatch(source, /\btiingo\b.*Provider-reported historical data/i);
});

test("dataset version is distinguished from the stored content fingerprint", () => {
  assert.match(source, /<span>STORED RANGE FINGERPRINT<\/span>/);
  assert.match(source, /<span>DATASET VERSION<\/span><strong>Unavailable — the API exposes a content fingerprint, not a dataset-version identifier\.<\/strong>/);
});
