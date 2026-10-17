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

test("confirmed supervised mutations stay successful when follow-up refreshes fail", () => {
  const source = readFileSync(new URL("./paper-trading-panel.tsx", import.meta.url), "utf8");
  const refresh = source.slice(source.indexOf("async function refreshAfterSupervisedMutation"), source.indexOf("async function startSupervisedSession"));
  assert.match(refresh, /await refreshSupervisedSessions\(\);[\s\S]*?if \(refreshAccount\) await loadDetail\(accountId\);/);
  assert.match(refresh, /setSupervisedNotice\(refreshAccount \? `\$\{success\} Local paper account orders refreshed\.` : success\);/);
  assert.match(refresh, /Follow-up refresh failed; check the latest session\/account state/);
  assert.doesNotMatch(refresh, /setSupervisedError/);
  assert.match(source, /await api\.startSupervisedPaperSession\([\s\S]*?await refreshAfterSupervisedMutation\("Local supervised paper session started\."\)/);
  assert.match(source, /await api\.generateSupervisedPaperSignal\([\s\S]*?await refreshAfterSupervisedMutation\(success, updated\.last_signal_status === "generated"\)/);
  assert.match(source, /updated\.last_signal_status === "generated"\s*\? "Generated signal finished\."/);
  assert.match(source, /await api\.stopSupervisedPaperSession\([\s\S]*?await refreshAfterSupervisedMutation\("Local supervised paper session stopped\."\)/);
});
