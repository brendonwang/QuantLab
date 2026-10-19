/**
 * Parse explicitly supplied session membership from the `session,symbol` CSV schema.
 * @param {string} csv
 * @returns {Record<string, string[]>}
 */
export function parseEligibilityCsv(csv) {
  if (typeof csv !== "string") throw new Error("CSV must be text");
  csv = csv.replace(/^\uFEFF/, "");
  if (csv === "") throw new Error("CSV must contain at least one membership row");
  const lines = csv.split("\n");
  if (lines.length > 1 && lines.at(-1) === "") lines.pop();
  if (lines.shift()?.replace(/\r$/, "") !== "session,symbol") throw new Error("CSV header must be session,symbol");
  if (lines.length === 0) throw new Error("CSV must contain at least one membership row");

  const grouped = new Map();
  for (const rawLine of lines) {
    const line = rawLine.replace(/\r$/, "");
    const fields = line.split(",");
    if (fields.length !== 2 || !fields[0] || !fields[1]) throw new Error("CSV rows must contain session and symbol");
    const [session, rawSymbol] = fields;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(session)) throw new Error("session must be an ISO calendar date");
    const [year, month, day] = session.split("-").map(Number);
    if (year < 1) throw new Error("session must be an ISO calendar date");
    const date = new Date(0);
    date.setUTCFullYear(year, month - 1, day);
    if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) {
      throw new Error("session must be an ISO calendar date");
    }
    if (!/^[\x00-\x7F]+$/.test(rawSymbol) || !rawSymbol || !/^[A-Za-z0-9]+$/.test(rawSymbol.replace(/[.-]/g, ""))) {
      throw new Error("symbol must be a non-empty ASCII ticker");
    }
    const symbol = rawSymbol.toUpperCase();
    const symbols = grouped.get(session) ?? new Set();
    if (symbols.has(symbol)) throw new Error("duplicate membership");
    symbols.add(symbol);
    grouped.set(session, symbols);
  }

  return Object.fromEntries([...grouped]
    .sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0)
    .map(([session, symbols]) => [session, [...symbols].sort()]));
}
