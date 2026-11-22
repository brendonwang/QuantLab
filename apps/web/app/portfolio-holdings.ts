export function endingShareState(positions: Record<string, number> | undefined) {
  if (positions == null) return "unavailable";
  return Object.keys(positions).length ? "holdings" : "all-cash";
}

export function preferredPaperAccountId(accounts: readonly { id: string }[], preferredId: string) {
  return accounts.some(account => account.id === preferredId) ? preferredId : accounts[0]?.id ?? "";
}

export async function fetchPaperAccountDetail<T extends { account: { id: string } }>(
  accountId: string,
  getAccount: (id: string) => Promise<T>,
) {
  const detail = await getAccount(accountId);
  if (detail.account.id !== accountId) throw new Error("Account mismatch");
  return detail;
}

function validatePaperTargetAllocation(weights: unknown, cashWeight: unknown) {
  // Match the server's one-trillionth reconciliation tolerance so a static UI
  // fails closed when it receives a malformed or version-skewed target payload.
  const reconciliationTolerance = 1e-12;
  if (typeof weights !== "object" || weights == null || Array.isArray(weights)) {
    throw new Error("Invalid target allocation");
  }
  let total = 0;
  const normalizedSymbols = new Set<string>();
  for (const [symbol, weight] of Object.entries(weights)) {
    const normalizedSymbol = symbol.toUpperCase();
    const validSymbol = symbol.length > 0
      && symbol === symbol.trim()
      && /^[\x00-\x7F]+$/.test(symbol)
      && symbol.replaceAll(".", "").replaceAll("-", "").match(/^[A-Za-z0-9]+$/) != null;
    if (!validSymbol || normalizedSymbols.has(normalizedSymbol) || typeof weight !== "number" || !Number.isFinite(weight) || weight < 0 || weight > 1) {
      throw new Error("Invalid target allocation");
    }
    normalizedSymbols.add(normalizedSymbol);
    total += weight;
  }
  if (!Number.isFinite(total) || typeof cashWeight !== "number" || !Number.isFinite(cashWeight) || cashWeight < 0 || cashWeight > 1 || Math.abs(total + cashWeight - 1) > reconciliationTolerance) {
    throw new Error("Invalid target allocation");
  }
}

export async function fetchPaperAccountTarget<T extends {
  account_id: string;
  weights: Record<string, number> | null;
  cash_weight: number | null;
  rights_status: string;
}>(
  accountId: string,
  getTarget: (id: string) => Promise<T | null>,
) {
  const target = await getTarget(accountId);
  if (target && target.account_id !== accountId) throw new Error("Account mismatch");
  if (target && (target.weights == null) !== (target.cash_weight == null)) {
    throw new Error("Incomplete target allocation");
  }
  if (target && (target.weights == null
    ? target.rights_status !== "not_applicable"
    : target.rights_status !== "affirmative" && target.rights_status !== "synthetic_only_not_market_evidence")) {
    throw new Error("Target rights unavailable");
  }
  if (target?.weights != null && target.cash_weight != null) {
    validatePaperTargetAllocation(target.weights, target.cash_weight);
  }
  return target;
}

export function paperAllocationRows(
  positions: readonly { symbol: string; quantity: number; market_value_usd: number }[],
  cashUsd: number,
  equityUsd: number,
  target: { weights: Record<string, number> | null; cash_weight: number | null } | null,
) {
  const actual = new Map(positions.map(position => [position.symbol, position]));
  const symbols = [...new Set([...actual.keys(), ...Object.keys(target?.weights ?? {})])].sort();
  const targetAvailable = target?.weights != null && target.cash_weight != null;
  return [
    ...symbols.map(symbol => {
      const position = actual.get(symbol);
      return {
        symbol,
        shares: position?.quantity ?? 0,
        actualValueUsd: position?.market_value_usd ?? 0,
        actualWeight: equityWeight(position?.market_value_usd ?? 0, equityUsd),
        targetWeight: targetAvailable ? target.weights![symbol] ?? 0 : null,
      };
    }),
    {
      symbol: "Cash",
      shares: null,
      actualValueUsd: cashUsd,
      actualWeight: equityWeight(cashUsd, equityUsd),
      targetWeight: targetAvailable ? target.cash_weight : null,
    },
  ];
}

export function equityWeight(value: number | undefined, equity: number | undefined) {
  return value != null && equity != null && Number.isFinite(value) && Number.isFinite(equity) && equity > 0
    ? value / equity
    : null;
}
