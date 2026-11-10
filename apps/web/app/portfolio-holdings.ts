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

export function equityWeight(value: number | undefined, equity: number | undefined) {
  return value != null && equity != null && Number.isFinite(value) && Number.isFinite(equity) && equity > 0
    ? value / equity
    : null;
}
