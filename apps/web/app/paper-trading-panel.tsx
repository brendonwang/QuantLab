"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, AlpacaPaperSnapshot, AlpacaPaperSnapshotResponse, PaperOrderActionResult, PaperOrderReconciliation, PaperTradingAccount, PaperTradingAccountDetail, PaperTradingOrder, Strategy, SupervisedPaperSession } from "./api-client";
import { EquityChart } from "./backtesting-panel";
import SectionHeading from "./section-heading";

const money = (value: number | null | undefined) => value == null || !Number.isFinite(value) ? "Unavailable" : `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const quantity = (value: number) => value.toLocaleString(undefined, { maximumFractionDigits: 6 });
const localTime = (value: string | null) => value ? new Date(value).toLocaleString() : "Not recorded";
const terminal = new Set(["filled", "canceled", "rejected"]);
const reconciliationMessage = (result: PaperOrderReconciliation) => `Reconciliation · ${result.updated_order_ids.length} updated · ${result.canceled_order_ids.length} canceled${result.discrepancies.length ? ` · discrepancies: ${result.discrepancies.join(", ")}` : " · no discrepancies"}${result.failures.length ? ` · failures: ${result.failures.map(failure => `${failure.order_id}: ${failure.code}`).join(", ")}` : ""}`;
const emergencyStopMessage = (result: PaperOrderActionResult) => `Emergency stop active · ${result.canceled_order_ids.length} orders canceled${result.failures.length ? ` · cancellation failures: ${result.failures.map(failure => `${failure.order_id}: ${failure.code}`).join(", ")}` : ""}`;
const pendingOrderStoragePrefix = "quantlab:paper-order-retry:v1:";
const clientOrderIdPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
function pendingClientOrderId(fingerprint: string) {
  const storageKey = `${pendingOrderStoragePrefix}${encodeURIComponent(fingerprint)}`;
  const stored = localStorage.getItem(storageKey);
  if (stored) {
    try {
      const entry = JSON.parse(stored);
      if (entry?.version === 1 && entry.fingerprint === fingerprint && typeof entry.client_order_id === "string" && clientOrderIdPattern.test(entry.client_order_id)) {
        return { storageKey, clientOrderId: entry.client_order_id as string };
      }
    } catch { /* Replace malformed entries before submitting. */ }
  }
  const clientOrderId = crypto.randomUUID();
  localStorage.setItem(storageKey, JSON.stringify({ version: 1, fingerprint, client_order_id: clientOrderId }));
  return { storageKey, clientOrderId };
}
function clearPendingClientOrderId(storageKey: string) {
  try { localStorage.removeItem(storageKey); } catch { /* Keep the ID if browser storage cannot be updated. */ }
}
function isStaleAlpacaSignalDataError(error: unknown) {
  if (!(error instanceof Error)) return false;
  try { return (JSON.parse(error.message) as { detail?: unknown }).detail === "stale_signal_data"; }
  catch { return false; }
}

export default function PaperTradingPanel({ strategies }: { strategies: Strategy[] }) {
  const [accounts, setAccounts] = useState<PaperTradingAccount[]>([]);
  const [accountId, setAccountId] = useState("");
  const [detail, setDetail] = useState<PaperTradingAccountDetail | null>(null);
  const [cash, setCash] = useState("10000");
  const [symbol, setSymbol] = useState("");
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [shares, setShares] = useState("1");
  const [signalSession, setSignalSession] = useState("");
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [supervisedSessions, setSupervisedSessions] = useState<SupervisedPaperSession[]>([]);
  const [supervisedSessionsStale, setSupervisedSessionsStale] = useState(false);
  const [supervisedStrategyId, setSupervisedStrategyId] = useState("");
  const [supervisedSignalSession, setSupervisedSignalSession] = useState("");
  const [supervisedBusy, setSupervisedBusy] = useState(false);
  const [supervisedError, setSupervisedError] = useState("");
  const [supervisedNotice, setSupervisedNotice] = useState("");
  const supervisedSessionsRef = useRef<SupervisedPaperSession[]>([]);
  const supervisedRequestId = useRef(0);
  const supervisedAccountId = useRef(accountId);
  supervisedAccountId.current = accountId;
  const [alpacaError, setAlpacaError] = useState("");
  const [alpacaNotice, setAlpacaNotice] = useState("");
  const [alpacaStatus, setAlpacaStatus] = useState<"loading" | "not_configured" | "misconfigured" | "unavailable" | "connected">("loading");
  const [alpacaStateKnown, setAlpacaStateKnown] = useState(false);
  const [alpacaSnapshot, setAlpacaSnapshot] = useState<AlpacaPaperSnapshot | null>(null);
  const [alpacaIntents, setAlpacaIntents] = useState<AlpacaPaperSnapshotResponse["intents"]>([]);
  const [alpacaStoppedAccounts, setAlpacaStoppedAccounts] = useState<string[]>([]);
  const [alpacaSymbol, setAlpacaSymbol] = useState("");
  const [alpacaSide, setAlpacaSide] = useState<"buy" | "sell">("buy");
  const [alpacaShares, setAlpacaShares] = useState("1");
  const [alpacaSignalSession, setAlpacaSignalSession] = useState("");
  const [alpacaBusy, setAlpacaBusy] = useState(true);
  const [accountCreateUnconfirmed, setAccountCreateUnconfirmed] = useState(false);
  const detailRequestId = useRef(0);
  const accountRefreshId = useRef(0);
  const alpacaRequestId = useRef(0);

  const loadDetail = useCallback(async (id: string) => {
    const requestId = ++detailRequestId.current;
    setDetailLoading(true);
    if (!id) { setDetail(null); setDetailLoading(false); return; }
    try {
      const value = await api.getPaperTradingAccount(id);
      if (requestId === detailRequestId.current) setDetail(value);
    } catch (e) {
      if (requestId === detailRequestId.current) setError(e instanceof Error ? e.message : "Could not load paper account.");
      throw e;
    } finally {
      if (requestId === detailRequestId.current) setDetailLoading(false);
    }
  }, []);

  const refreshAlpaca = useCallback(async () => {
    const requestId = ++alpacaRequestId.current;
    setAlpacaError("");
    setAlpacaNotice("");
    setAlpacaBusy(true);
    setAlpacaStatus("loading");
    setAlpacaStateKnown(false);
    setAlpacaSnapshot(null);
    setAlpacaIntents([]);
    setAlpacaStoppedAccounts([]);
    try {
      const result = await api.getAlpacaPaperSnapshot();
      if (requestId !== alpacaRequestId.current) return true;
      setAlpacaStatus(result.status);
      setAlpacaStateKnown(true);
      setAlpacaSnapshot(result.snapshot);
      setAlpacaIntents(result.intents);
      setAlpacaStoppedAccounts(result.emergency_stopped_account_ids);
      return true;
    } catch {
      if (requestId !== alpacaRequestId.current) return true;
      setAlpacaStatus("unavailable");
      setAlpacaSnapshot(null);
      setAlpacaIntents([]);
      setAlpacaStoppedAccounts([]);
      return false;
    } finally {
      if (requestId === alpacaRequestId.current) setAlpacaBusy(false);
    }
  }, []);

  async function runAlpaca<T>(action: () => Promise<T>, message: string | ((result: T) => string)) {
    const accountId = alpacaSnapshot?.account.account_id;
    if (!accountId || alpacaBusy || alpacaStatus !== "connected") return;
    setAlpacaBusy(true); setAlpacaError(""); setAlpacaNotice("");
    try {
      const result = await action();
      const refreshed = await refreshAlpaca();
      const success = typeof message === "function" ? message(result) : message;
      setAlpacaNotice(refreshed ? success : `${success} The snapshot refresh failed; the latest order state could not be verified.`);
    }
    catch (e) {
      const message = e instanceof Error ? e.message : "Alpaca paper request failed.";
      const refreshed = await refreshAlpaca();
      setAlpacaError(refreshed ? message : `${message} The latest account/order state could not be verified.`);
    }
    finally { setAlpacaBusy(false); }
  }

  async function stopAlpacaAccount(accountId: string) {
    if (alpacaBusy) return;
    setAlpacaBusy(true); setAlpacaError(""); setAlpacaNotice("");
    try {
      const result = await api.stopAlpacaPaperAccount(accountId);
      const refreshed = await refreshAlpaca();
      const success = `Alpaca paper account ${accountId} · ${emergencyStopMessage(result)}`;
      setAlpacaNotice(refreshed ? success : `${success} The snapshot refresh failed; use Refresh account to verify the latest state.`);
    }
    catch (e) {
      const message = e instanceof Error ? e.message : "Alpaca emergency stop failed.";
      const refreshed = await refreshAlpaca();
      setAlpacaError(refreshed ? message : `${message} The latest account/order state could not be verified.`);
    }
    finally { setAlpacaBusy(false); }
  }

  async function submitAlpacaOrder(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const amount = Number(alpacaShares), ticker = alpacaSymbol.trim().toUpperCase();
    const accountId = alpacaSnapshot?.account.account_id;
    if (!accountId || !ticker || !Number.isSafeInteger(amount) || amount < 1 || !alpacaSignalSession || alpacaBusy) return;
    let pending: ReturnType<typeof pendingClientOrderId>;
    try { pending = pendingClientOrderId(JSON.stringify(["alpaca", accountId, ticker, alpacaSide, amount, alpacaSignalSession])); }
    catch { setAlpacaError("Could not save a retry-safe order ID in browser storage; no order was submitted."); return; }
    await runAlpaca(async () => {
      const request = {
        client_order_id: pending.clientOrderId,
        symbol: ticker,
        side: alpacaSide,
        quantity: amount,
        signal_session: alpacaSignalSession,
      };
      try {
        const order = await api.submitAlpacaPaperOrder(accountId, request);
        clearPendingClientOrderId(pending.storageKey);
        return order;
      } catch (error) {
        try {
          const snapshot = await api.getAlpacaPaperSnapshot();
          const intent = snapshot.intents.find(
            row => row.broker_account_id === accountId && row.client_order_id === pending.clientOrderId,
          );
          if (
            intent?.status === "rejected" &&
            intent.request.client_order_id === request.client_order_id &&
            intent.request.symbol === request.symbol &&
            intent.request.side === request.side &&
            intent.request.quantity === request.quantity &&
            intent.request.signal_session === request.signal_session &&
            intent.snapshot?.mode === "alpaca_paper" &&
            intent.snapshot.client_order_id === pending.clientOrderId &&
            intent.snapshot.status === "rejected"
          ) {
            clearPendingClientOrderId(pending.storageKey);
          }
        } catch { /* Keep the ID unless a fresh persisted rejection is confirmed. */ }
        if (isStaleAlpacaSignalDataError(error)) throw new Error("Alpaca bar needs a verified refresh after 7 p.m. ET before retrying this order.");
        throw error;
      }
    }, "Alpaca paper order submitted.");
  }

  const refresh = useCallback(async (preferredId: string) => {
    const requestId = ++accountRefreshId.current;
    ++detailRequestId.current;
    setError("");
    setNotice("");
    setDetail(null);
    setDetailLoading(true);
    let rows: PaperTradingAccount[];
    try {
      rows = await api.listPaperTradingAccounts();
    } catch (error) {
      if (requestId === accountRefreshId.current) setDetailLoading(false);
      throw error;
    }
    if (requestId !== accountRefreshId.current) return;
    setAccounts(rows);
    const selected = rows.find(row => row.id === preferredId) ?? rows[0];
    setAccountId(selected?.id ?? "");
    await loadDetail(selected?.id ?? "");
  }, [loadDetail]);

  const refreshSupervisedSessions = useCallback(async () => {
    if (!accountId) { supervisedSessionsRef.current = []; setSupervisedSessions([]); setSupervisedSessionsStale(false); return; }
    const requestId = ++supervisedRequestId.current;
    let rows: SupervisedPaperSession[];
    try { rows = await api.listSupervisedPaperSessions(accountId); }
    catch (error) {
      if (requestId === supervisedRequestId.current && accountId === supervisedAccountId.current) setSupervisedSessionsStale(true);
      throw error;
    }
    if (requestId !== supervisedRequestId.current || accountId !== supervisedAccountId.current) return;
    const previous = supervisedSessionsRef.current;
    supervisedSessionsRef.current = rows;
    setSupervisedSessions(rows);
    setSupervisedSessionsStale(false);
    setSupervisedError("");
    const completedSignal = previous.map(session => rows.find(next => next.id === session.id &&
      session.last_signal_status === "queued" && next.last_signal_status !== "queued")).find(Boolean);
    if (completedSignal) {
      await loadDetail(accountId);
      if (requestId !== supervisedRequestId.current || accountId !== supervisedAccountId.current) return;
      setSupervisedNotice(`Signal processing ${completedSignal.last_signal_status}; local paper account orders refreshed.`);
    }
  }, [accountId, loadDetail]);

  useEffect(() => { refresh("").catch(e => setError(e instanceof Error ? e.message : "Could not load paper accounts.")).finally(() => setLoading(false)); }, [refresh]);
  useEffect(() => {
    supervisedRequestId.current += 1; supervisedSessionsRef.current = []; setSupervisedSessions([]); setSupervisedSessionsStale(false); setSupervisedBusy(false); setSupervisedError(""); setSupervisedNotice("");
    const request = refreshSupervisedSessions();
    const requestId = supervisedRequestId.current;
    void request.catch(e => { if (requestId === supervisedRequestId.current && accountId === supervisedAccountId.current) setSupervisedError(e instanceof Error ? e.message : "Could not load supervised sessions."); });
  }, [accountId, refreshSupervisedSessions]);
  useEffect(() => { void refreshAlpaca(); }, [refreshAlpaca]);

  const hasActiveSupervisedSession = supervisedSessions.some(session => session.status === "active");
  useEffect(() => {
    if (!accountId || !hasActiveSupervisedSession) return;
    const timer = window.setInterval(() => {
      const request = refreshSupervisedSessions();
      const requestId = supervisedRequestId.current;
      void request.catch(e => { if (requestId === supervisedRequestId.current && accountId === supervisedAccountId.current) setSupervisedError(e instanceof Error ? e.message : "Could not refresh supervised session."); });
    }, 2500);
    return () => window.clearInterval(timer);
  }, [accountId, hasActiveSupervisedSession, refreshSupervisedSessions]);

  async function refreshAfterSupervisedMutation(accountIdAtStart: string, success: string, refreshAccount = false) {
    if (accountIdAtStart !== supervisedAccountId.current) return;
    try {
      await refreshSupervisedSessions();
      if (accountIdAtStart !== supervisedAccountId.current) return;
      if (refreshAccount) await loadDetail(accountIdAtStart);
      if (accountIdAtStart !== supervisedAccountId.current) return;
      setSupervisedNotice(refreshAccount ? `${success} Local paper account orders refreshed.` : success);
    } catch {
      if (accountIdAtStart !== supervisedAccountId.current) return;
      setSupervisedNotice(`${success} Follow-up refresh failed; check the latest session/account state.`);
    }
  }

  async function startSupervisedSession() {
    const selectedStrategy = strategies.find(strategy => String(strategy.id) === supervisedStrategyId && !strategy.archived);
    if (!accountId || !selectedStrategy || hasActiveSupervisedSession || supervisedBusy) return;
    const accountIdAtStart = accountId;
    setSupervisedBusy(true); setSupervisedError(""); setSupervisedNotice("");
    try {
      const session = await api.startSupervisedPaperSession(accountIdAtStart, selectedStrategy.id);
      if (accountIdAtStart !== supervisedAccountId.current) return;
      supervisedSessionsRef.current = [session, ...supervisedSessionsRef.current.filter(row => row.id !== session.id)];
      setSupervisedSessions(supervisedSessionsRef.current);
      await refreshAfterSupervisedMutation(accountIdAtStart, "Local supervised paper session started.");
    } catch (e) { if (accountIdAtStart === supervisedAccountId.current) setSupervisedError(e instanceof Error ? e.message : "Could not start supervised paper session."); }
    finally { if (accountIdAtStart === supervisedAccountId.current) setSupervisedBusy(false); }
  }

  async function generateSupervisedSignal(event: FormEvent<HTMLFormElement>, session: SupervisedPaperSession) {
    event.preventDefault();
    if (!supervisedSignalSession || session.status !== "active" || session.last_signal_status === "queued" || supervisedBusy) return;
    const accountIdAtStart = accountId;
    if (!accountIdAtStart) return;
    setSupervisedBusy(true); setSupervisedError(""); setSupervisedNotice("");
    try {
      const updated = await api.generateSupervisedPaperSignal(session.id, supervisedSignalSession);
      if (accountIdAtStart !== supervisedAccountId.current) return;
      supervisedSessionsRef.current = supervisedSessionsRef.current.map(row => row.id === updated.id ? updated : row);
      setSupervisedSessions(supervisedSessionsRef.current);
      const success = updated.last_signal_status === "generated"
        ? "Generated signal finished."
        : updated.last_signal_status === "queued"
          ? "Signal queued for the local worker using replayed historical bars."
          : `Signal ${updated.last_signal_status} on the local worker.`;
      await refreshAfterSupervisedMutation(accountIdAtStart, success, updated.last_signal_status === "generated");
    } catch (e) { if (accountIdAtStart === supervisedAccountId.current) setSupervisedError(e instanceof Error ? e.message : "Could not queue supervised signal."); }
    finally { if (accountIdAtStart === supervisedAccountId.current) setSupervisedBusy(false); }
  }

  async function stopSupervisedSession(session: SupervisedPaperSession) {
    if (session.status !== "active" || supervisedBusy) return;
    const accountIdAtStart = accountId;
    if (!accountIdAtStart) return;
    setSupervisedBusy(true); setSupervisedError(""); setSupervisedNotice("");
    try {
      const updated = await api.stopSupervisedPaperSession(session.id);
      if (accountIdAtStart !== supervisedAccountId.current) return;
      supervisedSessionsRef.current = supervisedSessionsRef.current.map(row => row.id === updated.id ? updated : row);
      setSupervisedSessions(supervisedSessionsRef.current);
      await refreshAfterSupervisedMutation(accountIdAtStart, "Local supervised paper session stopped.");
    } catch (e) { if (accountIdAtStart === supervisedAccountId.current) setSupervisedError(e instanceof Error ? e.message : "Could not stop supervised paper session."); }
    finally { if (accountIdAtStart === supervisedAccountId.current) setSupervisedBusy(false); }
  }

  async function run<T>(action: () => Promise<T>, message: string | ((result: T) => string)) {
    if (!accountId || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await action();
      const success = typeof message === "function" ? message(result) : message;
      try { await refresh(accountId); setNotice(success); }
      catch { setError(""); setNotice(`${success} The account view could not refresh; reload to verify its latest state.`); }
    }
    catch (e) {
      await refresh(accountId).catch(() => undefined);
      setError(e instanceof Error ? e.message : "Paper trading request failed.");
    }
    finally { setBusy(false); }
  }

  async function createAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const amount = Number(cash);
    if (!Number.isFinite(amount) || amount <= 0 || loading || busy) return;
    setBusy(true); setError(""); setNotice("");
    let created: PaperTradingAccount;
    try { created = await api.createPaperTradingAccount(amount); }
    catch (e) {
      await refresh(accountId).catch(() => undefined);
      setError(e instanceof Error ? e.message : "Could not create paper account.");
      setAccountCreateUnconfirmed(true);
      setNotice("Account creation could not be confirmed. Reload before retrying to avoid creating a duplicate account.");
      setBusy(false);
      return;
    }
    setAccounts(current => current.some(row => row.id === created.id) ? current : [...current, created]);
    setAccountId(created.id);
    setDetail(null);
    try { await refresh(created.id); setNotice("Local simulated paper account created."); }
    catch { setError(""); setNotice("Local simulated paper account created, but its current view could not refresh. Reload to load the account."); }
    finally { setBusy(false); }
  }

  async function submitOrder(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const amount = Number(shares), ticker = symbol.trim().toUpperCase();
    if (!accountId || !ticker || !Number.isFinite(amount) || amount <= 0 || !signalSession || busy) return;
    let pending: ReturnType<typeof pendingClientOrderId>;
    try { pending = pendingClientOrderId(JSON.stringify(["local", accountId, ticker, side, amount, signalSession])); }
    catch { setError("Could not save a retry-safe order ID in browser storage; no order was submitted."); return; }
    await run(async () => {
      const request = {
        client_order_id: pending.clientOrderId,
        symbol: ticker,
        side,
        quantity: amount,
        signal_session: signalSession,
      };
      try {
        const order = await api.submitPaperTradingOrder(accountId, request);
        clearPendingClientOrderId(pending.storageKey);
        return order;
      } catch (error) {
        try {
          const detail = await api.getPaperTradingAccount(accountId);
          if (
            detail.orders.some(
              order =>
                order.client_order_id === pending.clientOrderId &&
                order.symbol === request.symbol &&
                order.side === request.side &&
                order.quantity === request.quantity &&
                order.signal_session === request.signal_session &&
                order.status === "rejected",
            )
          ) {
            clearPendingClientOrderId(pending.storageKey);
          }
        } catch { /* Keep the ID unless a fresh persisted rejection is confirmed. */ }
        throw error;
      }
    }, "Order submitted for next-session processing.");
  }

  const orders = detail?.orders ?? [];
  const alpacaAccountIds = [...new Set([...alpacaIntents.map(intent => intent.broker_account_id), ...alpacaStoppedAccounts, ...(alpacaSnapshot ? [alpacaSnapshot.account.account_id] : [])])];
  const fills = useMemo(() => orders.filter(order => order.filled_quantity > 0), [orders]);
  const latestOrder = orders[orders.length - 1];
  const riskStatus = !latestOrder ? "No order checked" : latestOrder.status === "rejected" ? `Rejected · ${latestOrder.rejection_reason ?? "check failed"}` : "Passed for latest order";
  const sessionStatus = orders.some(order => order.status === "accepted" || order.status === "partially_filled") ? "Pending · manual processing" : "Idle · manual processing";

  return <section className="paper-section" id="paper-trading" aria-labelledby="paper-title">
    <SectionHeading index="07" title="Paper Trading" titleId="paper-title" aside={<span className="count">LOCAL + ALPACA PAPER</span>} />
    <div className="paper-banner"><strong>Paper trading modes</strong><span>Local simulation uses replayed bars. Alpaca orders are sent to the paper account only. Live-money trading is not supported.</span></div>
    <section className="paper-box paper-orders" aria-labelledby="alpaca-paper-title" aria-busy={alpacaBusy}>
      <div className="paper-section-heading"><h3 id="alpaca-paper-title">Alpaca paper account</h3><button className="market-button secondary" onClick={() => void refreshAlpaca()} disabled={alpacaBusy}>{alpacaBusy ? "Refreshing…" : "Refresh account"}</button></div>
      {alpacaStatus === "loading" && <p className="paper-muted" role="status">Loading Alpaca paper snapshot…</p>}
      {alpacaStatus === "not_configured" && <p className="paper-muted" role="status">Alpaca paper credentials are not configured.</p>}
      {alpacaStatus === "misconfigured" && <p className="paper-muted" role="status">Alpaca paper credentials are incomplete.</p>}
      {alpacaStatus === "unavailable" && <p className="paper-muted" role="status">Alpaca paper snapshot is unavailable. Refresh to try again.</p>}
      {alpacaSnapshot && <>
        <p className="paper-muted" role="status">Connected · paper execution only · account {alpacaSnapshot.account.account_id}</p>
        <div className="paper-metrics"><div><span>CASH</span><strong>{money(alpacaSnapshot.account.cash_usd)}</strong></div><div><span>EQUITY</span><strong>{money(alpacaSnapshot.account.equity_usd)}</strong></div><div><span>POSITIONS</span><strong>{alpacaSnapshot.positions.length}</strong></div><div><span>MODE</span><strong>ALPACA PAPER</strong></div></div>
        <h3 className="paper-subheading">Positions</h3>
        {alpacaSnapshot.positions.length ? <div className="table-scroll" role="region" aria-label="Alpaca paper account positions table" tabIndex={0}><table><caption>Alpaca paper account positions</caption><thead><tr><th scope="col">SYMBOL</th><th scope="col">QUANTITY</th><th scope="col">MARKET VALUE</th></tr></thead><tbody>{alpacaSnapshot.positions.map(position => <tr key={position.symbol}><td>{position.symbol}</td><td>{quantity(position.quantity)}</td><td>{money(position.market_value_usd)}</td></tr>)}</tbody></table></div> : <p className="paper-muted">No open positions.</p>}
        <h3 className="paper-subheading">Orders</h3>
        {alpacaSnapshot.orders.length ? <div className="table-scroll" role="region" aria-label="Alpaca paper account orders table" tabIndex={0}><table><caption>Alpaca paper account orders</caption><thead><tr><th scope="col">CLIENT ID</th><th scope="col">SYMBOL</th><th scope="col">SIDE</th><th scope="col">REQUESTED</th><th scope="col">FILLED</th><th scope="col">REMAINING</th><th scope="col">AVERAGE FILL</th><th scope="col">STATUS</th><th scope="col">ELIGIBLE</th><th scope="col">ACTION</th></tr></thead><tbody>{alpacaSnapshot.orders.map(order => <tr key={order.client_order_id}><td>{order.client_order_id}</td><td>{order.symbol}</td><td>{order.side}</td><td>{quantity(order.quantity)}</td><td>{quantity(order.filled_quantity)}</td><td>{quantity(order.quantity - order.filled_quantity)}</td><td>{money(order.average_fill_price_usd)}</td><td>{order.status}{order.rejection_reason ? ` · ${order.rejection_reason}` : ""}</td><td>{order.eligible_session}</td><td>{(order.status === "accepted" || order.status === "partially_filled") && alpacaIntents.some(intent => intent.broker_account_id === alpacaSnapshot.account.account_id && intent.client_order_id === order.client_order_id) ? <button className="paper-link" aria-label={`Cancel ${order.side} ${quantity(order.quantity)} ${order.symbol} order`} disabled={alpacaBusy} onClick={() => void runAlpaca(() => api.cancelAlpacaPaperOrder(alpacaSnapshot.account.account_id, order.client_order_id), "Alpaca cancellation requested.")}>Cancel</button> : "—"}</td></tr>)}</tbody></table></div> : <p className="paper-muted">No orders returned.</p>}
      </>}
      <>
        <h3 className="paper-subheading">Persisted Alpaca order intents</h3>
        {alpacaIntents.length ? <div className="table-scroll" role="region" aria-label="Persisted Alpaca paper order intents table" tabIndex={0}><table><caption>Persisted Alpaca paper order intents</caption><thead><tr><th scope="col">ACCOUNT</th><th scope="col">CLIENT ID</th><th scope="col">SYMBOL</th><th scope="col">SIDE</th><th scope="col">QUANTITY</th><th scope="col">STATUS</th></tr></thead><tbody>{alpacaIntents.map(intent => <tr key={`${intent.broker_account_id}:${intent.client_order_id}`}><td>{intent.broker_account_id}</td><td>{intent.client_order_id}</td><td>{intent.request.symbol}</td><td>{intent.request.side}</td><td>{quantity(intent.request.quantity)}</td><td>{intent.status}</td></tr>)}</tbody></table></div> : <p className="paper-muted">No persisted order intents.</p>}
        <p className="paper-muted" role="status">Emergency stop · {!alpacaStateKnown ? "state unavailable" : alpacaStoppedAccounts.length ? `active for ${alpacaStoppedAccounts.join(", ")}` : "not active for any Alpaca paper account"}</p>
      </>
      {alpacaStatus === "connected" && alpacaSnapshot && <>
        <div className="paper-controls"><button className="market-button secondary" disabled={alpacaBusy} onClick={() => void runAlpaca(() => api.reconcileAlpacaPaperAccount(alpacaSnapshot.account.account_id), reconciliationMessage)}>Reconcile Alpaca account</button><button className="market-button secondary" disabled={alpacaBusy || !alpacaStoppedAccounts.includes(alpacaSnapshot.account.account_id)} onClick={() => void runAlpaca(() => api.clearAlpacaPaperStop(alpacaSnapshot.account.account_id), "Alpaca emergency stop cleared after server checks.")}>Clear stop</button></div>
        <section className="paper-box"><h3>Submit Alpaca paper market-on-open order</h3><p>Whole shares only. Orders target the next eligible opening auction. Close-based risk checks do not guarantee broker acceptance or a fill.</p><form className="paper-order-form" onSubmit={submitAlpacaOrder}><label htmlFor="alpaca-paper-symbol">SYMBOL<input id="alpaca-paper-symbol" value={alpacaSymbol} onChange={e => setAlpacaSymbol(e.target.value)} maxLength={20} required placeholder="AAPL"/></label><label htmlFor="alpaca-paper-side">SIDE<select id="alpaca-paper-side" value={alpacaSide} onChange={e => setAlpacaSide(e.target.value as "buy" | "sell")}><option value="buy">Buy</option><option value="sell">Sell</option></select></label><label htmlFor="alpaca-paper-shares">WHOLE SHARES<input id="alpaca-paper-shares" type="number" min="1" step="1" value={alpacaShares} onChange={e => setAlpacaShares(e.target.value)} required/></label><label htmlFor="alpaca-paper-session">SIGNAL SESSION<input id="alpaca-paper-session" type="date" value={alpacaSignalSession} onChange={e => setAlpacaSignalSession(e.target.value)} required/></label><button className="market-button" disabled={alpacaBusy || alpacaStoppedAccounts.includes(alpacaSnapshot.account.account_id)}>Submit Alpaca paper order</button></form></section>
      </>}
      {alpacaAccountIds.length > 0 && <div className="paper-controls" role="group" aria-label="Alpaca paper account emergency stops">{alpacaAccountIds.map(id => <button key={id} className="market-button stop-button" disabled={alpacaBusy || alpacaStoppedAccounts.includes(id)} onClick={() => void stopAlpacaAccount(id)}>Emergency stop · {id}</button>)}</div>}
      {alpacaError && <div className="bt-error" role="alert">{alpacaError}</div>}{alpacaNotice && <p className="paper-notice" role="status">{alpacaNotice}</p>}
    </section>
    {error && <div className="bt-error" role="alert">{error}</div>}{notice && <p className="paper-notice" role="status">{notice}</p>}
    <div className="paper-toolbar">
      <label>ACCOUNT<select value={accountId} onChange={e => { const selectedId = e.target.value; accountRefreshId.current += 1; supervisedRequestId.current += 1; supervisedAccountId.current = selectedId; supervisedSessionsRef.current = []; setAccountId(selectedId); setDetail(null); setError(""); setNotice(""); setSupervisedSessions([]); setSupervisedSessionsStale(false); setSupervisedError(""); setSupervisedNotice(""); void loadDetail(selectedId).catch(() => undefined); }} disabled={loading || busy}><option value="">Select account</option>{accounts.map(row => <option key={row.id} value={row.id}>{row.id} · {money(row.equity_usd)}</option>)}</select></label>
      <form className="paper-create" onSubmit={createAccount}><label htmlFor="paper-initial-cash">INITIAL CASH USD</label><input id="paper-initial-cash" type="number" min="0.01" step="0.01" value={cash} onChange={e => setCash(e.target.value)} required/><button className="market-button secondary" disabled={loading || busy || accountCreateUnconfirmed}>Create account</button>{accountCreateUnconfirmed && <span role="status">Reload before retrying account creation.</span>}</form>
      <div className="paper-controls"><button className="market-button secondary" disabled={!accountId || busy} onClick={() => void refresh(accountId).catch(e => setError(e instanceof Error ? e.message : "Could not refresh paper account."))}>Refresh account</button><button className="market-button secondary" disabled={!accountId || busy} onClick={() => void run(() => api.processPaperTradingOrders(accountId), "Due orders processed.")}>Process due orders</button><button className="market-button secondary" disabled={!accountId || busy} onClick={() => void run(() => api.reconcilePaperTradingAccount(accountId), reconciliationMessage)}>Reconcile</button></div>
    </div>
    <section className="paper-box paper-orders" aria-labelledby="supervised-paper-title" aria-busy={supervisedBusy}>
      <h3 id="supervised-paper-title">Supervised local paper session</h3>
      <p className="paper-muted">A local worker generates signals from replayed historical bars. This session does not use live market data or send broker orders.</p>
      <div className="paper-toolbar">
        <label htmlFor="supervised-paper-strategy">STRATEGY<select id="supervised-paper-strategy" value={supervisedStrategyId} onChange={event => setSupervisedStrategyId(event.target.value)} disabled={supervisedBusy || hasActiveSupervisedSession}><option value="">Choose a saved strategy</option>{strategies.filter(strategy => !strategy.archived).map(strategy => <option key={strategy.id} value={strategy.id}>{strategy.name} · v{strategy.version}</option>)}</select></label>
        <button type="button" className="market-button" disabled={!accountId || !supervisedStrategyId || hasActiveSupervisedSession || supervisedBusy} onClick={() => void startSupervisedSession()}>Start session</button>
      </div>
      {!accountId && <p className="paper-muted" role="status">Select or create a local simulated account to start a session.</p>}
      {accountId && !supervisedSessions.length && <p className="paper-muted" role="status">No supervised sessions for this account.</p>}
      {supervisedSessions.map(session => <div className="paper-state" key={session.id}>
        <strong className={!supervisedSessionsStale && session.status === "active" && session.connection_state === "connected" ? "running" : "stopped"}>{supervisedSessionsStale ? `STATUS STALE · LAST KNOWN ${session.connection_state.toUpperCase()}` : `${session.status.toUpperCase()} · ${session.connection_state.toUpperCase()}`}</strong>
        {supervisedSessionsStale && <span role="status">Latest worker status is unavailable. Generate signal is paused until a fresh poll succeeds.</span>}
        <span>Strategy · {session.strategy_name} · version {session.strategy_version}</span>
        <span>Execution · local worker · replayed historical bars</span>
        <span>Worker PID · {session.process_id ?? "Not running"}</span>
        <span>Heartbeat · {localTime(session.heartbeat_at)}</span>
        <span>Maximum symbol weight · {(session.risk_limits.local_paper_max_symbol_weight * 100).toFixed(1)}% of equity</span>
        <span>Last account reconciliation · {localTime(session.last_reconciliation_at)}</span>
        <span>Last signal · {session.last_signal_status}{session.last_signal_session ? ` · ${session.last_signal_session}` : ""}{session.pending_signal_session ? ` · queued for ${session.pending_signal_session}` : ""}</span>
        <span>Last risk check · {session.last_risk_outcome}</span>
        {session.last_signal_order_ids.length > 0 && <span>Generated order IDs · {session.last_signal_order_ids.join(", ")}</span>}
        {session.last_signal_at && <span>Signal updated · {localTime(session.last_signal_at)}</span>}
        {session.last_error && <p className="bt-error" role="alert">{session.last_error}</p>}
        {session.status === "active" && <>
          <form className="paper-order-form" onSubmit={event => void generateSupervisedSignal(event, session)}>
            <label htmlFor={`supervised-signal-session-${session.id}`}>SIGNAL SESSION<input id={`supervised-signal-session-${session.id}`} type="date" value={supervisedSignalSession} onChange={event => setSupervisedSignalSession(event.target.value)} required disabled={supervisedBusy || session.last_signal_status === "queued"}/></label>
            <button type="submit" className="market-button" disabled={supervisedBusy || supervisedSessionsStale || session.connection_state === "disconnected" || session.last_signal_status === "queued" || !supervisedSignalSession}>Generate signal</button>
          </form>
          <button type="button" className="market-button stop-button" disabled={supervisedBusy} onClick={() => void stopSupervisedSession(session)}>Stop session</button>
        </>}
        <span>Started · {localTime(session.started_at)}{session.stopped_at ? ` · stopped ${localTime(session.stopped_at)}` : ""}</span>
      </div>)}
      {supervisedError && <div className="bt-error" role="alert">{supervisedError}</div>}{supervisedNotice && <p className="paper-notice" role="status">{supervisedNotice}</p>}
    </section>
    {detail && <>
      <div className="paper-state"><strong className={detail.emergency_stop ? "stopped" : "running"}>{detail.emergency_stop ? "EMERGENCY STOP ACTIVE" : "ORDERS ENABLED"}</strong><span>Session · {sessionStatus}</span><span>Data · {detail.data_status === "available" ? `replayed bars${detail.data_session ? ` · ${detail.data_session}` : ""}` : "unavailable"}</span><span>Active strategy · manual orders</span><span>Risk check · {riskStatus}</span><div className="paper-stop-actions"><button className="market-button stop-button" disabled={busy || detail.emergency_stop} onClick={() => void run(() => api.stopPaperTradingAccount(accountId), emergencyStopMessage)}>Emergency stop</button><button className="market-button secondary" disabled={busy || !detail.emergency_stop} onClick={() => void run(() => api.clearPaperTradingStop(accountId), "Emergency stop cleared after server checks.")}>Clear stop</button></div></div>
      <div className="paper-metrics"><div><span>CASH</span><strong>{money(detail.account.cash_usd)}</strong></div><div><span>EQUITY</span><strong>{money(detail.account.equity_usd)}</strong></div><div><span>POSITIONS</span><strong>{detail.account.positions.length}</strong></div><div><span>MODE</span><strong>LOCAL SIMULATED</strong></div></div>
      <p className="paper-assumptions">Execution assumptions · {detail.execution_assumptions.commission_bps} bps commission · {detail.execution_assumptions.slippage_bps} bps slippage · {detail.execution_assumptions.participation_rate * 100}% daily volume participation cap</p>
      <section className="paper-box paper-orders"><h3>Simulated equity history</h3><EquityChart portfolio={detail.equity_curve.map(({ session, equity_usd }) => ({ session, equity: equity_usd }))} benchmark={[]} /></section>
      <div className="paper-layout">
        <section className="paper-box"><h3>Submit market order</h3><p>Orders are validated and executed by the server. A signal session targets its next eligible session.</p><form className="paper-order-form" onSubmit={submitOrder}><label>SYMBOL<input value={symbol} onChange={e => setSymbol(e.target.value)} maxLength={20} required placeholder="AAPL"/></label><label>SIDE<select value={side} onChange={e => setSide(e.target.value as "buy" | "sell")}><option value="buy">Buy</option><option value="sell">Sell</option></select></label><label>QUANTITY<input type="number" min="0.000001" step="any" value={shares} onChange={e => setShares(e.target.value)} required/></label><label>SIGNAL SESSION<input type="date" value={signalSession} onChange={e => setSignalSession(e.target.value)} required/></label><button className="market-button" disabled={busy || !accountId || detail.emergency_stop}>Submit order</button></form></section>
        <section className="paper-box"><h3>Current positions</h3>{detail.account.positions.length ? <div className="table-scroll" role="region" aria-label="Local simulated account positions table" tabIndex={0}><table><caption>Local simulated account positions</caption><thead><tr><th scope="col">SYMBOL</th><th scope="col">QUANTITY</th><th scope="col">MARKET VALUE</th></tr></thead><tbody>{detail.account.positions.map(position => <tr key={position.symbol}><td>{position.symbol}</td><td>{quantity(position.quantity)}</td><td>{money(position.market_value_usd)}</td></tr>)}</tbody></table></div> : <p className="paper-muted">No open positions.</p>}</section>
      </div>
      <section className="paper-box paper-orders"><h3>Orders and history</h3>{orders.length ? <div className="table-scroll" role="region" aria-label="Local simulated order history table" tabIndex={0}><table><caption>Local simulated order history</caption><thead><tr><th scope="col">CLIENT ID</th><th scope="col">SYMBOL</th><th scope="col">SIDE</th><th scope="col">REQUESTED</th><th scope="col">FILLED</th><th scope="col">REMAINING</th><th scope="col">AVERAGE FILL</th><th scope="col">STATUS</th><th scope="col">ELIGIBLE</th><th scope="col">ACTION</th></tr></thead><tbody>{orders.map(order => <tr key={order.client_order_id}><td>{order.client_order_id}</td><td>{order.symbol}</td><td>{order.side}</td><td>{quantity(order.quantity)}</td><td>{quantity(order.filled_quantity)}</td><td>{quantity(order.quantity - order.filled_quantity)}</td><td>{money(order.average_fill_price_usd)}</td><td>{order.status}{order.rejection_reason ? ` · ${order.rejection_reason}` : ""}</td><td>{order.eligible_session}</td><td>{!terminal.has(order.status) ? <button className="paper-link" aria-label={`Cancel ${order.side} ${quantity(order.quantity)} ${order.symbol} order`} disabled={busy} onClick={() => void run(() => api.cancelPaperTradingOrder(accountId, order.client_order_id), "Cancellation requested.")}>Cancel</button> : "—"}</td></tr>)}</tbody></table></div> : <p className="paper-muted">No order history.</p>}</section>
      <section className="paper-box paper-orders"><h3>Recorded fills</h3><p className="paper-muted">Aggregate fill summaries from order snapshots; no per-execution records are exposed by this API.</p>{fills.length ? <div className="table-scroll" role="region" aria-label="Local simulated recorded fills table" tabIndex={0}><table><caption>Local simulated recorded fills</caption><thead><tr><th scope="col">SYMBOL</th><th scope="col">SIDE</th><th scope="col">ELIGIBLE SESSION</th><th scope="col">FILLED QUANTITY</th><th scope="col">AVERAGE PRICE</th></tr></thead><tbody>{fills.map(order => <tr key={order.client_order_id}><td>{order.symbol}</td><td>{order.side}</td><td>{order.eligible_session}</td><td>{quantity(order.filled_quantity)}</td><td>{money(order.average_fill_price_usd)}</td></tr>)}</tbody></table></div> : <p className="paper-muted">No fills recorded.</p>}</section>
    </>}
    {!detail && !loading && <div className="paper-empty" role={detailLoading && accountId ? "status" : undefined}>{accountId ? detailLoading ? "Loading account details…" : "Account details are unavailable. Reload to try again." : "Create a local simulated account to begin paper trading."}</div>}
  </section>;
}
