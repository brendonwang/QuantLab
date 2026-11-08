import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

test("Backtesting form fields stack at narrow phone widths", () => {
  assert.match(
    styles,
    /@media\(max-width:400px\)\{\.bt-fields\{grid-template-columns:minmax\(0,1fr\)\}\}/,
  );
});

test("long strategy and model JSON previews wrap inside the content column", () => {
  assert.match(
    styles,
    /\.content pre\{max-width:100%;white-space:pre-wrap;overflow-wrap:anywhere\}/,
  );
});
