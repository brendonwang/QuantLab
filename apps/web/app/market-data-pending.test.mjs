import assert from "node:assert/strict";
import test from "node:test";
import {
  clearPendingIngestion,
  readPendingIngestion,
  savePendingIngestion,
} from "./market-data-pending.mjs";

function memoryStorage() {
  const values = new Map();
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
}

test("pending ingestion can be restored after page reload and cleared when resolved", () => {
  const storage = memoryStorage();
  const pending = { id: 17, symbol: "QQQ", start: "2025-01-01", end: "2025-12-31" };

  savePendingIngestion(pending, storage);
  assert.deepEqual(readPendingIngestion(storage), pending);
  clearPendingIngestion(pending.id, storage);
  assert.equal(readPendingIngestion(storage), null);
});

test("resolving an older ingestion does not clear a newer pending job", () => {
  const storage = memoryStorage();
  const newer = { id: 18, symbol: "SPY", start: "2025-01-01", end: "2025-12-31" };

  savePendingIngestion(newer, storage);
  clearPendingIngestion(17, storage);
  assert.deepEqual(readPendingIngestion(storage), newer);
});

test("malformed pending ingestion state is discarded", () => {
  const storage = memoryStorage();
  storage.setItem("quantlab:market-data-ingestion:v1", '{"id":"not-an-id"}');

  assert.equal(readPendingIngestion(storage), null);
  assert.equal(storage.getItem("quantlab:market-data-ingestion:v1"), null);
});

test("pending ingestion dates must be real calendar dates", () => {
  const storage = memoryStorage();
  const key = "quantlab:market-data-ingestion:v1";
  const valid = { id: 19, symbol: "SPY", start: "2024-02-29", end: "2025-03-01" };
  storage.setItem(key, JSON.stringify(valid));
  assert.deepEqual(readPendingIngestion(storage), valid);

  storage.setItem(key, JSON.stringify({ ...valid, start: "2025-02-29" }));
  assert.equal(readPendingIngestion(storage), null);
  assert.equal(storage.getItem(key), null);

  storage.setItem(key, JSON.stringify({ ...valid, start: "0000-01-01" }));
  assert.equal(readPendingIngestion(storage), null);
  assert.equal(storage.getItem(key), null);
});

test("pending ingestion reports when browser storage cannot save recovery state", () => {
  const unavailableStorage = { setItem() { throw new Error("storage disabled"); } };
  const pending = { id: 19, symbol: "SPY", start: "2025-01-01", end: "2025-12-31" };

  assert.equal(savePendingIngestion(pending, unavailableStorage), false);
});
