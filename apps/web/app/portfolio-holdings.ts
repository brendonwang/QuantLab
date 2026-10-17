export function endingShareState(positions: Record<string, number> | undefined) {
  if (positions == null) return "unavailable";
  return Object.keys(positions).length ? "holdings" : "all-cash";
}
