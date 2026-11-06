import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("strategy list loading and empty states are announced to assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(list);
  assert.match(list, /<div className="state" role="status" aria-live="polite">Loading strategies/);
  assert.match(list, /strategies\.length === 0 && listError \? <div className="state" role="status" aria-live="polite">Strategies could not be loaded/);
  assert.match(list, /<div className="state empty" role="status" aria-live="polite">/);
});

test("successful strategy creation reports a failed refresh and keeps loaded rows", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const saveStrategy = page.match(/async function saveStrategy\(event: FormEvent<HTMLFormElement>\) \{([\s\S]*?)\n  \}/)?.[1];
  const loadStrategies = page.match(/const loadStrategies = useCallback\(async \(\) => \{([\s\S]*?)\n  \}, \[\]\);/)?.[1];
  const listFailure = loadStrategies?.match(/catch \(err\) \{([\s\S]*?)\n    \} finally/)?.[1];
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(saveStrategy);
  assert.ok(listFailure);
  assert.ok(list);
  assert.match(saveStrategy, /if \(editingId === null\) await api\.createStrategy\(payload\);[\s\S]*?await loadStrategies\(\);/);
  assert.match(listFailure, /setListError\(/);
  assert.doesNotMatch(listFailure, /setStrategies\(/);
  assert.match(list, /strategies\.length === 0 && listError \?[\s\S]*?: <ul className="strategy-list">\{strategies\.map/);
});

test("only strategy-list failures show the list retry action", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const listError = page.match(/\{listError && <div className="error-banner" role="alert">([\s\S]*?)<\/div>\}/)?.[1];
  const operationError = page.match(/\{operationError && <div className="error-banner" role="alert">([\s\S]*?)<\/div>\}/)?.[1];

  assert.ok(listError);
  assert.match(listError, /<button onClick=\{\(\) => void loadStrategies\(\)\}>Retry<\/button>/);
  assert.ok(operationError);
  assert.doesNotMatch(operationError, /<button/);
  assert.match(page, /setOperationError\(err instanceof Error \? err\.message : "Could not save strategy\."\)/);
  assert.match(page, /setOperationError\(err instanceof Error \? err\.message : "Could not duplicate strategy\."\)/);
  assert.match(page, /setOperationError\(err instanceof Error \? err\.message : "Could not archive strategy\."\)/);
});

test("strategy draft controls stay locked while a save is pending", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const form = page.match(/<form onSubmit=\{saveStrategy\}>([\s\S]*?)<\/form>/)?.[1];

  assert.ok(form);
  for (const id of ["strategy-name", "strategy-description", "strategy-eligibility-csv", "strategy-config"]) {
    assert.match(form, new RegExp(`id="${id}"[\\s\\S]*?disabled=\\{saving\\}`));
  }
  assert.match(form, /id="strategy-model"[\s\S]*?disabled=\{saving \|\| models === null\}/);
  assert.match(form, /className="cancel-edit"[\s\S]*?disabled=\{saving\}/);
  assert.match(page, /aria-label=\{`Edit \$\{strategy\.name\}`\} disabled=\{saving\}/);
});

test("decorative strategy glyphs are hidden from assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(list);
  assert.match(list, /<div className="empty-icon" aria-hidden="true">⌁<\/div>/);
  assert.match(list, /<div className="strategy-icon" aria-hidden="true">⌁<\/div>/);
});

test("strategy model selector uses the dark form and focus styles", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /\.form-panel input,\.form-panel select,\.form-panel textarea\{[^}]*color-scheme:dark/);
  assert.match(css, /\.form-panel input:focus,\.form-panel select:focus,\.form-panel textarea:focus\{border-color:#52735b\}/);
});

test("Strategies imports exact operator-supplied CSV membership into the draft config", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /id="strategy-eligibility-csv" type="file" accept="\.csv,text\/csv"/);
  assert.match(page, /parseEligibilityCsv\(await file\.text\(\)\)/);
  assert.match(page, /eligibility_source: "Operator supplied CSV"/);
  assert.match(page, /eligible_symbols_by_session: membership/);
  assert.match(page, /provenance and complete point-in-time coverage are unverified/);
  assert.match(page, /Imported \{Object\.values\(eligibilityPreview\)/);
});

test("canceling strategy archive returns before the archive API call", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const archive = page.match(/async function archiveStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];

  assert.ok(archive);
  assert.match(archive, /actionBusy \|\| !window\.confirm\(`Archive "\$\{strategy\.name\}"\?/);
  assert.ok(archive.indexOf("window.confirm") < archive.indexOf("api.archiveStrategy(strategy.id)"));
});
