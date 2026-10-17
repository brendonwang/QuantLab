import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("sidebar navigation remains reachable when its contents exceed viewport height", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /\.sidebar\s*\{[^}]*overflow-y:\s*auto/);
});

test("desktop and mobile shells use the QuantLab identity and document metadata", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const layout = readFileSync(new URL("./layout.tsx", import.meta.url), "utf8");

  assert.match(page, /brand-mark">Q<\/span><span>QuantLab<\/span>/);
  assert.match(page, /mobile-brand">QuantLab<\/div>/);
  assert.doesNotMatch(page, /TRADE|\/LAB/);
  assert.match(layout, /title:\s*"QuantLab"/);
  assert.match(layout, /description:\s*"Local quantitative trading research and paper trading workspace\."/);
});
