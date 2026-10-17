import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("supervised paper client uses the session API contract", () => {
  const source = readFileSync(new URL("./api-client.ts", import.meta.url), "utf8");
  assert.match(source, /listSupervisedPaperSessions: \(accountId: string\).*\/api\/paper-trading\/sessions\?account_id=\$\{encodeURIComponent\(accountId\)\}/);
  assert.match(source, /startSupervisedPaperSession: \(account_id: string, strategy_id: number\).*JSON\.stringify\(\{ account_id, strategy_id \}\)/);
  assert.match(source, /generateSupervisedPaperSignal: \(sessionId: string \| number, signal_session: string\).*\/signals.*JSON\.stringify\(\{ signal_session \}\)/);
  assert.match(source, /stopSupervisedPaperSession: \(sessionId: string \| number\).*\/stop.*method: "POST"/);
});

test("session UI identifies replayed local execution and refreshes orders after a queued signal resolves", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  assert.match(source, /local worker generates signals from replayed historical bars/);
  assert.match(source, /does not use live market data or send broker orders/);
  assert.match(source, /Start session/);
  assert.match(source, /Generate signal/);
  assert.match(source, /<button type="submit" className="market-button" disabled=\{[^}]*session\.connection_state === "disconnected"[^}]*\}>Generate signal<\/button>/);
  assert.match(source, /Stop session/);
  assert.match(source, /session\.last_signal_status === "queued"[\s\S]*?next\.last_signal_status !== "queued"[\s\S]*?await loadDetail\(accountId\)/);
  assert.match(source, /last_reconciliation_at/);
  assert.match(source, /local_paper_max_symbol_weight/);
});

test("a failed session poll keeps the last snapshot visible but pauses signal generation until recovery", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  assert.match(source, /catch \(error\) \{\s*if \(requestId === supervisedRequestId\.current && accountId === supervisedAccountId\.current\) setSupervisedSessionsStale\(true\);\s*throw error;\s*\}/);
  assert.match(source, /setSupervisedSessions\(rows\);\s*setSupervisedSessionsStale\(false\);/);
  assert.match(source, /STATUS STALE · LAST KNOWN/);
  assert.match(source, /Latest worker status is unavailable\. Generate signal is paused until a fresh poll succeeds\./);
  assert.match(source, /disabled=\{supervisedBusy \|\| supervisedSessionsStale \|\| session\.connection_state === "disconnected"/);
  assert.match(source, /Stop session<\/button>/);
  assert.doesNotMatch(source, /supervisedSessionsStale\) onClick=\{\(\) => void stopSupervisedSession/);
});

test("stale supervised poll failures cannot overwrite state after an account revisit", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const accountLoad = source.slice(source.indexOf("supervisedRequestId.current += 1; supervisedSessionsRef.current"), source.indexOf("useEffect(() => { void api.listStrategies"));
  const poll = source.slice(source.indexOf("const timer = window.setInterval"), source.indexOf("return () => window.clearInterval(timer)", source.indexOf("const timer = window.setInterval")));
  for (const handler of [accountLoad, poll]) {
    assert.match(handler, /const request = refreshSupervisedSessions\(\);\s*const requestId = supervisedRequestId\.current;/);
    assert.match(handler, /requestId === supervisedRequestId\.current && accountId === supervisedAccountId\.current/);
  }
});

test("confirmed supervised mutations stay successful when follow-up refreshes fail", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const refresh = source.slice(source.indexOf("async function refreshAfterSupervisedMutation"), source.indexOf("async function startSupervisedSession"));
  assert.match(refresh, /if \(accountIdAtStart !== supervisedAccountId\.current\) return;[\s\S]*?await refreshSupervisedSessions\(\);[\s\S]*?if \(refreshAccount\) await loadDetail\(accountIdAtStart\);/);
  assert.match(refresh, /setSupervisedNotice\(refreshAccount \? `\$\{success\} Local paper account orders refreshed\.` : success\);/);
  assert.match(refresh, /Follow-up refresh failed; check the latest session\/account state/);
  assert.doesNotMatch(refresh, /setSupervisedError/);
  assert.match(source, /await api\.startSupervisedPaperSession\(accountIdAtStart,[\s\S]*?await refreshAfterSupervisedMutation\(accountIdAtStart, "Local supervised paper session started\."\)/);
  assert.match(source, /await api\.generateSupervisedPaperSignal\([\s\S]*?await refreshAfterSupervisedMutation\(accountIdAtStart, success, updated\.last_signal_status === "generated"\)/);
  assert.match(source, /updated\.last_signal_status === "generated"\s*\? "Generated signal finished\."/);
  assert.match(source, /await api\.stopSupervisedPaperSession\([\s\S]*?await refreshAfterSupervisedMutation\(accountIdAtStart, "Local supervised paper session stopped\."\)/);
});

test("supervised mutation responses and feedback are scoped to the account where they started", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  for (const name of ["startSupervisedSession", "generateSupervisedSignal", "stopSupervisedSession"]) {
    const start = source.indexOf(`async function ${name}`);
    const end = source.indexOf("\n  async function ", start + 1);
    const handler = source.slice(start, end < 0 ? source.indexOf("\n  async function run<", start) : end);
    assert.match(handler, /const accountIdAtStart = accountId/);
    assert.match(handler, /if \(accountIdAtStart !== supervisedAccountId\.current\) return;/);
    assert.match(handler, /if \(accountIdAtStart === supervisedAccountId\.current\) setSupervisedError/);
    assert.match(handler, /if \(accountIdAtStart === supervisedAccountId\.current\) setSupervisedBusy\(false\)/);
  }
  assert.match(source, /requestId === supervisedRequestId\.current && accountId === supervisedAccountId\.current\) setSupervisedError/);
  assert.match(source, /setSupervisedBusy\(false\); setSupervisedError\(""\); setSupervisedNotice\(""\)/);
});
