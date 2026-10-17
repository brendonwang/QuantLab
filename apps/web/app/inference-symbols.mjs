export function hasInvalidInferenceSymbols(symbols) {
  return symbols.some(symbol => !/^[A-Za-z0-9.-]+$/.test(symbol) || !/^[A-Za-z0-9]+$/.test(symbol.replace(/[.-]/g, "")))
    || new Set(symbols.map(symbol => symbol.toUpperCase())).size !== symbols.length;
}
