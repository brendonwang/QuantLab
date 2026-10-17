import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("./market-data-panel.tsx", import.meta.url), "utf8");

test("Market Data table headers declare their column scope", () => {
  const headers = [...source.matchAll(/<th\b([^>]*)>/g)];
  assert.ok(headers.length > 0);
  assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
  assert.match(source, /<th scope="col" aria-label="ACTIONS"><\/th>/);
});
