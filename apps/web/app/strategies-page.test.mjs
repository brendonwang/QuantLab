import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

test("strategy list loading and empty states are announced to assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(list);
  assert.match(list, /<div className="state" role="status" aria-live="polite">Loading strategies/);
  assert.match(list, /strategies\.length === 0 && listError \? <div className="state" role="status" aria-live="polite">Strategies could not be loaded/);
  assert.match(list, /<div className="state empty" role="status" aria-live="polite">/);
});

test("strategy list errors do not present an unknown count as zero", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /<SectionHeading index="03" title="Strategies" id="strategies" aside=\{<span className="count">\{loading \|\| listError \? "—"/);
});

test("strategy editor is a named region for landmark navigation", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const editor = page.match(/<section className="form-panel" aria-labelledby="strategy-form-heading">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(editor);
  assert.match(editor, /<h2 id="strategy-form-heading">\{editingId === null \? "New strategy" : "Edit strategy"\}<\/h2>/);
});

test("invalid configuration identifies its textarea and describes the error", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const configInput = page.match(/<textarea id="strategy-config"[\s\S]*?\/>/)?.[0];

  assert.ok(configInput);
  assert.match(configInput, /onChange=\{\(event\) => \{\s*setConfigText\(event\.target\.value\);\s*setFormError\(""\);/);
  assert.match(configInput, /aria-invalid=\{Boolean\(formError\)\}/);
  assert.match(configInput, /aria-describedby=\{formError \? "strategy-config-help strategy-config-error" : "strategy-config-help"\}/);
  assert.match(page, /formError && <div id="strategy-config-error" className="form-error" role="alert">\{formError\}<\/div>/);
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
  assert.match(saveStrategy, /await api\.createStrategy\(payload\)[\s\S]*?await api\.updateStrategy\(editingId, payload\);[\s\S]*?await loadStrategies\(\);/);
  assert.match(listFailure, /setListError\(/);
  assert.doesNotMatch(listFailure, /setStrategies\(/);
  assert.match(list, /strategies\.length === 0 && listError \?[\s\S]*?: <ul className="strategy-list">\{strategies\.map/);
});

for (const operation of ["create", "update", "duplicate"]) {
  test(`confirmed strategy ${operation} remains visible when the list refresh fails`, async () => {
    const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
    const handlerName = operation === "duplicate" ? "duplicateStrategy" : "saveStrategy";
    const handler = page.match(new RegExp(`async function ${handlerName}\\([^\\n]*\\) \\{[\\s\\S]*?\\n  \\}`))?.[0];
    const loadStrategies = page.match(/const loadStrategies = useCallback\(async \(\) => \{[\s\S]*?\n  \}, \[\]\);/)?.[0];
    assert.ok(handler);
    assert.ok(loadStrategies);

    const existing = { id: 2, version: 1, name: "Original", description: null, config: {}, archived: false };
    const unrelated = { ...existing, id: 1, name: "Keep this row" };
    const saved = { ...existing, id: operation === "update" ? 2 : 3, version: operation === "update" ? 2 : 1, name: "Server-confirmed name", config: { confirmed: true } };
    const state = { strategies: [unrelated, existing], strategiesLoaded: false, listError: "", operationError: "", status: "" };
    const invocation = operation === "duplicate" ? "duplicateStrategy(existing)" : "saveStrategy({ preventDefault() {} })";
    const compiled = ts.transpileModule(`${loadStrategies}\n${handler}\n${invocation};`, {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText;
    const noop = () => {};
    await runInNewContext(compiled, {
      Error, existing,
      api: {
        createStrategy: async () => saved,
        updateStrategy: async () => saved,
        duplicateStrategy: async () => saved,
        listStrategies: async () => { throw new Error("Refresh unavailable"); },
      },
      useCallback: callback => callback, strategyRequest: { current: 0 },
      saving: false, actionBusy: false, eligibilityImportBusy: { current: false },
      editingId: operation === "update" ? existing.id : null,
      name: "Draft name", description: "", configText: "{}", modelArtifactId: "",
      setStrategies: value => { state.strategies = typeof value === "function" ? value(state.strategies) : value; },
      setStrategiesLoaded: value => { state.strategiesLoaded = value; },
      setListError: value => { state.listError = value; },
      setOperationError: value => { state.operationError = value; },
      setStrategySaveStatus: value => { state.status = value; },
      setLoading: noop, setSaving: noop, setActionBusy: noop, setFormError: noop, resetStrategyForm: noop,
    });

    assert.equal(state.strategies.find(strategy => strategy.id === saved.id), saved);
    assert.equal(state.strategies.filter(strategy => strategy.id === saved.id).length, 1);
    assert.equal(state.strategies.find(strategy => strategy.id === unrelated.id), unrelated);
    if (operation !== "update") assert.equal(state.strategies.find(strategy => strategy.id === existing.id), existing);
    assert.equal(state.strategiesLoaded, true);
    assert.equal(state.listError, "Refresh unavailable");
    assert.equal(state.operationError, "");
    if (operation !== "duplicate") assert.equal(state.status, operation === "create" ? "Strategy created." : "Strategy updated.");
  });
}

test("strategy creation and updates announce accurate success and clear stale status", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const saveStrategy = page.match(/async function saveStrategy\(event: FormEvent<HTMLFormElement>\) \{([\s\S]*?)\n  \}/)?.[1];
  const editStrategy = page.match(/function editStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];
  const resetStrategyForm = page.match(/function resetStrategyForm\(\) \{([\s\S]*?)\n  \}/)?.[1];
  const draftChange = page.match(/<form onSubmit=\{saveStrategy\} onChange=\{\(\) => \{([^}]+)\}\}>/)?.[1];

  assert.ok(saveStrategy);
  assert.ok(editStrategy);
  assert.ok(resetStrategyForm);
  assert.ok(draftChange);
  assert.match(draftChange, /setStrategySaveStatus\(""\)/);
  assert.match(draftChange, /setOperationError\(""\)/);
  assert.match(saveStrategy, /setStrategySaveStatus\(""\)/);
  assert.match(saveStrategy, /setOperationError\(""\);[\s\S]*?JSON\.parse\(configText\)/);
  assert.match(saveStrategy, /const successStatus = editingId === null \? "Strategy created\." : "Strategy updated\."/);
  assert.match(saveStrategy, /await loadStrategies\(\);\s*setStrategySaveStatus\(successStatus\)/);
  assert.match(editStrategy, /setStrategySaveStatus\(""\)/);
  assert.match(editStrategy, /setOperationError\(""\)/);
  assert.match(resetStrategyForm, /setStrategySaveStatus\(""\)/);
  assert.match(resetStrategyForm, /setOperationError\(""\)/);
  assert.match(page, /const \[strategySaveStatus, setStrategySaveStatus\] = useState\(""\)/);
  assert.match(page, /<div className="config-help" role="status" aria-live="polite">\{strategySaveStatus\}<\/div>/);
  assert.doesNotMatch(page, /strategySaveStatus &&/);
});

test("long strategy names wrap within their list card", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const nameInput = page.split('<input id="strategy-name"')[1]?.split("/>")[0];

  assert.ok(nameInput);
  assert.match(nameInput, /maxLength=\{200\}/);
  assert.match(css, /\.strategy-copy strong\{[^}]*overflow-wrap:\s*anywhere/);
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

test("strategy draft controls stay locked while a save or list action is pending", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const form = page.match(/<form onSubmit=\{saveStrategy\}([\s\S]*?)<\/form>/)?.[1];

  assert.ok(form);
  for (const id of ["strategy-name", "strategy-description", "strategy-eligibility-csv", "strategy-config"]) {
    assert.match(form, new RegExp(`id="${id}"[\\s\\S]*?disabled=\\{saving \\|\\| actionBusy \\|\\| eligibilityImporting\\}`));
  }
  assert.match(form, /id="strategy-model"[\s\S]*?disabled=\{saving \|\| actionBusy \|\| eligibilityImporting \|\| models === null\}/);
  assert.match(form, /className="cancel-edit"[\s\S]*?disabled=\{saving \|\| actionBusy \|\| eligibilityImporting\}/);
  assert.match(page, /aria-label=\{`Edit \$\{strategy\.name\}`\} disabled=\{saving \|\| actionBusy \|\| eligibilityImporting\}/);
});

test("strategy CRUD actions are serialized", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const save = page.match(/async function saveStrategy\(event: FormEvent<HTMLFormElement>\) \{([\s\S]*?)\n  \}/)?.[1];
  const duplicate = page.match(/async function duplicateStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];
  const archive = page.match(/async function archiveStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];
  const list = page.match(/<div className="strategy-actions">([\s\S]*?)<\/div>/)?.[1];

  assert.ok(save);
  assert.ok(duplicate);
  assert.ok(archive);
  assert.ok(list);
  assert.match(save, /if \(saving \|\| eligibilityImportBusy\.current \|\| actionBusy \|\| !name\.trim\(\)\) return;/);
  assert.match(duplicate, /if \(saving \|\| actionBusy \|\| eligibilityImportBusy\.current\) return;/);
  assert.match(archive, /if \(saving \|\| actionBusy \|\| eligibilityImportBusy\.current \|\| !window\.confirm/);
  assert.match(list, /aria-label=\{`Edit \$\{strategy\.name\}`\} disabled=\{saving \|\| actionBusy \|\| eligibilityImporting\}/);
  assert.match(list, /aria-label=\{`Duplicate \$\{strategy\.name\}`\} disabled=\{saving \|\| actionBusy \|\| eligibilityImporting\}/);
  assert.match(list, /aria-label=\{`Archive \$\{strategy\.name\}`\} disabled=\{saving \|\| actionBusy \|\| eligibilityImporting\}/);
  assert.match(page, /className="submit" type="submit" disabled=\{saving \|\| actionBusy \|\| eligibilityImporting/);
});

test("decorative strategy glyphs are hidden from assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const list = page.match(/<section className="list-panel" aria-label="Strategies list">([\s\S]*?)<\/section>/)?.[1];

  assert.ok(list);
  assert.match(list, /<div className="empty-icon" aria-hidden="true">⌁<\/div>/);
  assert.match(list, /<div className="strategy-icon" aria-hidden="true">⌁<\/div>/);
  assert.match(page, /<span className="plus" aria-hidden="true">\{editingId === null \? "\+" : "✎"\}<\/span>/);
});

test("strategy editor controls use a dark form and visible keyboard focus styles", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /\.form-panel input,\.form-panel select,\.form-panel textarea\{[^}]*color-scheme:dark/);
  assert.match(css, /\.form-panel input:focus,\.form-panel select:focus,\.form-panel textarea:focus\{border-color:#52735b\}/);
  assert.match(css, /\.form-panel input:focus-visible,\.form-panel select:focus-visible,\.form-panel textarea:focus-visible\{outline:2px solid var\(--green\);outline-offset:1px\}/);
});

test("strategy editor footer uses the accessible muted text token", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /\.form-foot\{[^}]*color:var\(--muted\)/);
});

test("strategy model catalog loading is announced only in the Strategies section", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /activeSection === "strategies" && models === null && !modelsError && <div className="config-help" role="status" aria-live="polite">Loading registered models…<\/div>/);
});

test("strategy model choices enforce rights and preserve blocked saved artifacts", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const selector = page.match(/<select id="strategy-model"[\s\S]*?<\/select>/)?.[0];
  const eligibility = page.match(/const isBacktestEligibleModel = \(model: RegisteredModel\) =>[\s\S]*?;\n/)?.[0];
  assert.ok(selector);
  assert.ok(eligibility);
  const compiled = ts.transpileModule(`${eligibility}\n(${selector});`, {
    compilerOptions: { jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const compatibleModel = { target: "absolute_five_session_open_to_open_return", model_type: "ridge", registry_version: 1 };
  const providerModel = { ...compatibleModel, artifact_id: "provider-model", rights_status: "affirmative" };
  const syntheticModel = { ...compatibleModel, artifact_id: "synthetic-model", rights_status: "synthetic_only_not_market_evidence" };
  const renderSelector = (models, modelArtifactId = "stored-artifact") => runInNewContext(compiled, {
    React: { createElement },
    modelArtifactId,
    selectedModel: models?.find((model) => model.artifact_id === modelArtifactId),
    models,
    saving: false, actionBusy: false, eligibilityImporting: false, setModelArtifactId() {},
  });
  const options = (element) => [...renderToStaticMarkup(element).matchAll(/<option([^>]*)>([^<]*)<\/option>/g)].map(([, attributes, label]) => ({ attributes, label, value: attributes.match(/value="([^"]*)"/)?.[1] ?? "" }));

  for (const [models, expectedLabel, fallbackDisabled] of [
    [null, "Saved artifact (catalog not loaded) · stored-artifact", false],
    [[], "Unavailable artifact · stored-artifact", true],
    [[{ ...providerModel, target: "other_target" }], "Unavailable artifact · provider-model", true],
    [[providerModel], "provider-model · ridge · registry v1", false],
  ]) {
    const element = renderSelector(models, models?.length && models[0].artifact_id === "provider-model" ? "provider-model" : "stored-artifact");
    const renderedOptions = options(element);
    const selected = renderedOptions.find((option) => option.attributes.includes('selected=""'));
    assert.equal(selected?.label, expectedLabel);
    assert.equal(Boolean(selected?.attributes.includes('disabled=""')), fallbackDisabled);
    assert.equal(element.props.disabled, models === null);
  }

  const blockedModel = { ...compatibleModel, artifact_id: "blocked-model", rights_status: "incomplete" };
  const nonaffirmativeModel = { ...compatibleModel, artifact_id: "nonaffirmative-model", rights_status: "nonaffirmative" };
  const wrongTargetModel = { ...providerModel, artifact_id: "wrong-target-model", target: "other_target" };
  const catalogOptions = options(renderSelector([providerModel, syntheticModel, blockedModel, nonaffirmativeModel, wrongTargetModel], "blocked-model"));
  const blockedFallback = catalogOptions.find((option) => option.value === "blocked-model");

  assert.equal(blockedFallback?.label, "Unavailable artifact · rights status incomplete · blocked-model");
  assert.match(blockedFallback?.attributes ?? "", /disabled=""/);
  assert.match(blockedFallback?.attributes ?? "", /selected=""/);
  assert.deepEqual(catalogOptions.filter((option) => option.value && option.value !== "blocked-model").map((option) => option.value), ["provider-model", "synthetic-model"]);
  assert.equal(catalogOptions.find((option) => option.value === "synthetic-model")?.label, "synthetic-model · ridge · synthetic only · not market evidence · registry v1");
});

test("Strategies imports exact operator-supplied CSV membership into the draft config", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /id="strategy-eligibility-csv" type="file" accept="\.csv,text\/csv"/);
  assert.match(page, /parseEligibilityCsv\(await file\.text\(\)\)/);
  assert.match(page, /eligibility_source: "Operator supplied CSV"/);
  assert.match(page, /eligible_symbols_by_session: membership/);
  assert.match(page, /provenance and complete point-in-time coverage are unverified/);
  assert.match(page, /Imported \{Object\.values\(eligibilityPreview\)/);
  assert.match(page, /delete next\.universe_id/);
});

test("Strategies preset is loaded from the API and clearly labels its eligibility limits", async () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const handler = page.match(/async function loadDefaultETFUniverse\(\) \{[\s\S]*?\n  \}/)?.[0];
  assert.ok(handler);
  assert.match(page, /onClick=\{\(\) => void loadDefaultETFUniverse\(\)\}/);
  assert.match(page, /Membership starts no earlier than each issuer's inception date/);
  assert.match(page, /does not claim survivorship-free ETF history/);
  assert.match(page, /required bars are checked for every requested and warm-up session and missing bars fail closed/);
  assert.doesNotMatch(page, /SPY|IWM|EFA|EEM|TLT|GLD|AGG/);

  const state = { configText: "", universe: null, error: "", activity: "", importing: false };
  const response = {
    universe_id: "core-etfs-v1", version: 1, name: "Core ETF set", eligibility_source: "QuantLab core ETF universe v1",
    eligibility_rule: "XNYS sessions on or after each issuer-reported inception date",
    default_max_weight: 0.2, instruments: [{ symbol: "SPY", name: "Large cap", inception_date: "1993-01-22", source_url: "https://example.test/spy" }],
    note: "Fixed selected ETF set.",
  };
  const compiled = ts.transpileModule(`${handler}\nreturn loadDefaultETFUniverse();`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const load = new Function("saving", "actionBusy", "eligibilityImportBusy", "configText", "window", "api", "setFormError", "setEligibilityImporting", "setEligibilityActivity", "setEligibilityError", "setConfigText", "setEligibilityPreview", "setDefaultUniverse", compiled);
  const confirmations = [];
  await load(false, false, { current: false }, JSON.stringify({ threshold: 0.1, risk_aversion: 2, allocation_method: "mean_variance", eligibility_source: "old", eligible_symbols_by_session: { "2024-01-02": ["OLD"] }, sector_exposures_by_session: {}, max_sector_exposure: 0.4 }), { confirm: message => { confirmations.push(message); return true; } }, { getDefaultETFUniverse: async () => response }, () => {}, value => { state.importing = value; }, value => { state.activity = value; }, value => { state.error = value; }, value => { state.configText = value; }, () => {}, value => { state.universe = value; });
  const config = JSON.parse(state.configText);
  assert.equal(config.universe_id, "core-etfs-v1");
  assert.equal(config.threshold, 0.1);
  assert.equal(config.risk_aversion, 2);
  assert.equal(config.max_weight, 0.2);
  assert.equal(config.allocation_method, "mean_variance");
  assert.equal("eligibility_source" in config, false);
  assert.equal("eligible_symbols_by_session" in config, false);
  assert.equal("sector_exposures_by_session" in config, false);
  assert.equal("max_sector_exposure" in config, false);
  assert.match(confirmations[0], /stock sector exposure constraints/);
  assert.equal(state.universe, response);
  assert.equal(state.importing, false);

  const cancelDraft = JSON.stringify({
    allocation_method: "mean_variance",
    sector_exposures_by_session: {},
    max_sector_exposure: 0.4,
  });
  state.configText = cancelDraft;
  let fetchedAfterCancel = false;
  await load(false, false, { current: false }, cancelDraft, { confirm: () => false }, {
    getDefaultETFUniverse: async () => { fetchedAfterCancel = true; return response; },
  }, () => {}, value => { state.importing = value; }, value => { state.activity = value; }, value => { state.error = value; }, value => { state.configText = value; }, () => {}, value => { state.universe = value; });
  assert.equal(state.configText, cancelDraft);
  assert.equal(fetchedAfterCancel, false);
  assert.equal(state.importing, false);
});

test("invalid default ETF metadata preserves the current strategy draft", async () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const handler = page.match(/async function loadDefaultETFUniverse\(\) \{[\s\S]*?\n  \}/)?.[0];
  assert.ok(handler);
  const compiled = ts.transpileModule(`${handler}\nreturn loadDefaultETFUniverse();`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const load = new Function("saving", "actionBusy", "eligibilityImportBusy", "configText", "window", "api", "setFormError", "setEligibilityImporting", "setEligibilityActivity", "setEligibilityError", "setConfigText", "setEligibilityPreview", "setDefaultUniverse", compiled);
  const valid = { symbol: "SPY", name: "Large cap", inception_date: "1993-01-22", source_url: "https://example.test/spy" };

  for (const [instrument, version] of [
    [{ ...valid, inception_date: "2024-02-30" }, 1],
    [{ ...valid, source_url: "http://example.test/spy" }, 1],
    [{ symbol: "SPY", name: "Large cap", inception_date: "1993-01-22" }, 1],
    [valid, 2],
  ]) {
    const state = { configText: JSON.stringify({ eligibility_source: "Keep me", eligible_symbols_by_session: { "2024-01-02": ["OLD"] } }), universe: null, error: "", importing: false };
    const originalConfig = state.configText;
    const response = {
      universe_id: "core-etfs-v1", version, name: "Core ETF set", eligibility_source: "QuantLab core ETF universe v1",
      eligibility_rule: "XNYS sessions on or after each issuer-reported inception date",
      default_max_weight: 0.2, instruments: [instrument], note: "Fixed selected ETF set.",
    };
    await load(false, false, { current: false }, originalConfig, { confirm: () => true }, { getDefaultETFUniverse: async () => response }, () => {}, value => { state.importing = value; }, () => {}, value => { state.error = value; }, value => { state.configText = value; }, () => {}, value => { state.universe = value; });
    assert.equal(state.configText, originalConfig);
    assert.equal(state.universe, null);
    assert.match(state.error, /default ETF universe response is invalid/);
    assert.equal(state.importing, false);
  }
});

test("eligibility CSV reads lock the current draft until import finishes", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const importer = page.match(/async function importEligibilityCsv\(event: ChangeEvent<HTMLInputElement>\) \{([\s\S]*?)\n  \}/)?.[1];

  assert.ok(importer);
  assert.match(importer, /eligibilityImportBusy\.current = true;[\s\S]*?await file\.text\(\)/);
  assert.match(importer, /finally \{[\s\S]*?eligibilityImportBusy\.current = false;[\s\S]*?setEligibilityImporting\(false\);/);
  assert.match(page, /async function saveStrategy\(event: FormEvent<HTMLFormElement>\) \{\s*event\.preventDefault\(\);\s*if \(saving \|\| eligibilityImportBusy\.current \|\| actionBusy \|\| !name\.trim\(\)\) return;/);
  assert.match(page, /async function archiveStrategy\(strategy: Strategy\) \{\s*if \(saving \|\| actionBusy \|\| eligibilityImportBusy\.current \|\| !window\.confirm/);
  assert.match(page, /className="submit" type="submit" disabled=\{saving \|\| actionBusy \|\| eligibilityImporting \|\| !name\.trim\(\)\}/);
  assert.match(page, /aria-label=\{`Archive \$\{strategy\.name\}`\} disabled=\{saving \|\| actionBusy \|\| eligibilityImporting\}/);
  assert.match(page, /role="status" aria-live="polite">\{eligibilityActivity \|\| "Importing membership CSV…"\}/);
});

test("canceling strategy archive returns before the archive API call", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const archive = page.match(/async function archiveStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];

  assert.ok(archive);
  assert.match(archive, /saving \|\| actionBusy \|\| eligibilityImportBusy\.current \|\| !window\.confirm\(`Archive "\$\{strategy\.name\}"\?/);
  assert.ok(archive.indexOf("window.confirm") < archive.indexOf("api.archiveStrategy(strategy.id)"));
});

test("successful archive removes the strategy before a possibly failed list refresh", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const archive = page.match(/async function archiveStrategy\(strategy: Strategy\) \{([\s\S]*?)\n  \}/)?.[1];

  assert.ok(archive);
  const archiveSucceeded = archive.indexOf("await api.archiveStrategy(strategy.id)");
  const localRemoval = archive.indexOf("setStrategies(current => current.filter(item => item.id !== strategy.id))");
  const refresh = archive.indexOf("await loadStrategies()");

  assert.ok(archiveSucceeded >= 0);
  assert.ok(localRemoval > archiveSucceeded);
  assert.ok(refresh > localRemoval);
});
