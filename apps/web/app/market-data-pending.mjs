/** @typedef {{ id: number, symbol: string, start: string, end: string }} PendingIngestion */

const storageKey = "quantlab:market-data-ingestion:v1";
const datePattern = /^\d{4}-\d{2}-\d{2}$/;

function validDate(value) {
  if (!datePattern.test(value)) return false;
  const [year, month, day] = value.split("-").map(Number);
  if (year < 1) return false;
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  return date.getUTCFullYear() === year
    && date.getUTCMonth() === month - 1
    && date.getUTCDate() === day;
}

function validPendingIngestion(value) {
  return value !== null
    && typeof value === "object"
    && Number.isSafeInteger(value.id)
    && value.id > 0
    && typeof value.symbol === "string"
    && value.symbol.length > 0
    && value.symbol.length <= 16
    && typeof value.start === "string"
    && validDate(value.start)
    && typeof value.end === "string"
    && validDate(value.end)
    && value.start <= value.end;
}

/** @param {Storage} [storage] @returns {PendingIngestion | null} */
export function readPendingIngestion(storage) {
  try {
    const store = storage ?? globalThis.localStorage;
    const raw = store.getItem(storageKey);
    if (raw === null) return null;
    const value = JSON.parse(raw);
    if (validPendingIngestion(value)) return value;
    store.removeItem(storageKey);
  } catch {
    return null;
  }
  return null;
}

/** @param {PendingIngestion} pending @param {Storage} [storage] @returns {boolean} */
export function savePendingIngestion(pending, storage) {
  try {
    (storage ?? globalThis.localStorage).setItem(storageKey, JSON.stringify(pending));
    return true;
  } catch {
    // Keep the active request usable when browser storage is unavailable.
    return false;
  }
}

/** @param {number} [expectedId] @param {Storage} [storage] */
export function clearPendingIngestion(expectedId, storage) {
  try {
    const store = storage ?? globalThis.localStorage;
    const pending = readPendingIngestion(store);
    if (expectedId === undefined || pending?.id === expectedId) store.removeItem(storageKey);
  } catch {
    // A stale job can still be checked on the next visit.
  }
}
