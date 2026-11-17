/**
 * @param {unknown} error
 * @param {string} fallback
 */
export function marketDataErrorMessage(error, fallback) {
  if (typeof DOMException !== "undefined" && error instanceof DOMException && error.name === "AbortError") {
    return "The market data status request timed out.";
  }
  if (!(error instanceof Error)) return fallback;
  try {
    const { detail } = JSON.parse(error.message);
    if (typeof detail === "string") return detail;
  } catch {
    // Preserve plain-text errors as received.
  }
  // shortcut: non-string API details stay raw, add formatting if Market Data starts returning them.
  return error.message;
}
