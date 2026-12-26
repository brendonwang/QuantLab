import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import { isValidElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { hasInvalidInferenceSymbols } from "./inference-symbols.mjs";
import { hasInvalidInferenceSource } from "./inference-source.mjs";
import { parseDatasetManifestBytes } from "./training-dataset-manifest.mjs";
import { manifestProviderLabel } from "./training-result-provider.mjs";

const compiledPanel = ts.transpileModule(readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8"), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, esModuleInterop: true },
}).outputText;
const require = createRequire(import.meta.url);
function findPanelElement(node, predicate) {
  if (Array.isArray(node)) return node.map(item => findPanelElement(item, predicate)).find(Boolean);
  if (!isValidElement(node)) return undefined;
  return predicate(node) ? node : findPanelElement(Object.values(node.props), predicate);
}
function createPanelRenderer(api) {
  const state = [], refs = [];
  let stateIndex = 0, refIndex = 0;
  const module = { exports: {} };
  new Function("require", "module", "exports", compiledPanel)(name => {
    if (name === "./api-client") return { api };
    if (name === "./section-heading") return { __esModule: true, default: ({ aside }) => aside };
    if (name !== "react") return require(name);
    return {
      useState(initial) {
        const index = stateIndex++;
        if (!(index in state)) state[index] = initial;
        return [state[index], value => { state[index] = typeof value === "function" ? value(state[index]) : value; }];
      },
      useRef(initial) { return refs[refIndex++] ??= { current: initial }; },
      useCallback: callback => callback,
      useEffect() {},
    };
  }, module, module.exports);
  return () => { stateIndex = 0; refIndex = 0; return module.exports.default(); };
}
const settlePanel = () => new Promise(resolve => setImmediate(resolve));

test("training instructions use the pinned Colab CLI workflow", () => {
  const html = renderToStaticMarkup(createPanelRenderer({})());
  assert.match(html, /Train with the Colab CLI/);
  assert.match(html, /--training-inputs \/path\/to\/job train/);
  assert.doesNotMatch(html, /colab\.research\.google\.com\/drive\//);
});

test("dataset manifest files must contain a UTF-8 JSON object", () => {
  const encode = value => new TextEncoder().encode(value).buffer;

  assert.deepEqual(parseDatasetManifestBytes(encode('{"format":"quantlab-training-dataset-v2"}')), {
    format: "quantlab-training-dataset-v2",
  });
  for (const value of ["null", "[]", "42", "true", '"manifest"', "{"]) {
    assert.throws(() => parseDatasetManifestBytes(encode(value)), /Dataset manifest must be/);
  }
  assert.throws(
    () => parseDatasetManifestBytes(new Uint8Array([0xff]).buffer),
    /Dataset manifest must be valid UTF-8 JSON/,
  );
});

test("active models show a loading state while refresh is pending", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /aria-label="Active models"><h3>Active models<\/h3>\{loading \? <p className="state">Loading active models…<\/p> : active\.length \?/);
});

test("historical models with incomplete rights stay out of new local-use actions", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /const modelUseAllowed = localModelUseAllowed\(model\.rights_status\);/);
  assert.match(panel, /!modelUseAllowed \|\| active\.some/);
  assert.match(panel, /!modelImportance && modelUseAllowed/);
  assert.match(panel, /disabled=\{model\.rights_status !== "affirmative" && model\.rights_status !== "synthetic_only_not_market_evidence"\}/);
});

test("inference model choices explain why local use is unavailable", async () => {
  const models = ["incomplete", "nonaffirmative", "affirmative", "synthetic_only_not_market_evidence"].map((rights_status, index) => ({
    artifact_id: `artifact-${index}`,
    model_type: "ridge",
    target: "absolute_five_session_open_to_open_return",
    bundle_version: "1",
    feature_columns: [],
    validation_mse: null,
    registry_version: 1,
    provenance_verified: false,
    rights_status,
    created_at: "2026-01-01T00:00:00Z",
  }));
  const render = createPanelRenderer({
    listExperiments: async () => [],
    listModels: async () => models,
    listActiveModels: async () => [],
    listModelComparisons: async () => ({ reports: [] }),
    listTrainingResults: async () => [],
  });
  findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
  await settlePanel();

  const select = findPanelElement(render(), element => element.props.id === "inference-model");
  const options = [select.props.children].flat(Infinity);
  const option = artifactId => options.find(element => element.props.value === artifactId);

  assert.equal(option("artifact-0").props.disabled, true);
  assert.match(renderToStaticMarkup(option("artifact-0")), /rights review incomplete/);
  assert.equal(option("artifact-1").props.disabled, true);
  assert.match(renderToStaticMarkup(option("artifact-1")), /local use not affirmed/);
  assert.equal(option("artifact-2").props.disabled, false);
  assert.equal(option("artifact-3").props.disabled, false);
});

test("refreshed rights withhold cached and late-arriving feature importance", async () => {
  for (const deniedStatus of ["incomplete", "nonaffirmative"]) {
    for (const lateResponse of [false, true]) {
      let rightsStatus = "affirmative";
      let resolveImportance;
      const importanceResponse = new Promise(resolve => { resolveImportance = resolve; });
      const api = {
        listExperiments: async () => [],
        listModels: async () => [{ artifact_id: "artifact", model_type: "ridge", rights_status: rightsStatus, feature_columns: [], validation_mse: null }],
        listActiveModels: async () => [],
        listModelComparisons: async () => ({ reports: [] }),
        listTrainingResults: async () => [],
        modelImportance: () => importanceResponse,
      };
      const render = createPanelRenderer(api);
      const refresh = async () => {
        findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
        await settlePanel();
      };
      const assertWithheld = () => {
        const html = renderToStaticMarkup(render());
        assert.match(html, /Feature importance withheld/);
        assert.doesNotMatch(html, /cached-sensitive-feature|WITHIN-MODEL SHARE|Loading importance/);
      };
      const importance = { method: "ridge_standardized_coefficient", features: [{ feature: "cached-sensitive-feature", value: 1, importance: 1, share: 1 }] };
      await refresh();
      findPanelElement(render(), element => element.type === "details" && element.props.children[0]?.props.children === "Feature importance · global · unverified")
        .props.onToggle({ currentTarget: { open: true } });
      if (!lateResponse) {
        resolveImportance(importance);
        await settlePanel();
        assert.match(renderToStaticMarkup(render()), /cached-sensitive-feature/);
      }
      rightsStatus = deniedStatus;
      await refresh();
      assertWithheld();
      if (lateResponse) {
        resolveImportance(importance);
        await settlePanel();
        assertWithheld();
      }
    }
  }
});

test("registered-model activation buttons retain their visible action and identify the artifact", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const button = panel.match(/<button\b[^<]*>(Activate explicitly)<\/button>/);

  assert.ok(button);
  const name = button[0].match(/aria-label=\{`([^`]+)`\}/)?.[1] ?? "";
  assert.ok(name.includes(button[1]), "The accessible name must include the visible action");
  assert.match(name, /\$\{model\.model_type\}/);
  assert.match(name, /\$\{model\.artifact_id\}/);
});

test("Research / Models announces refresh outcomes and marks its region busy", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const status = panel.indexOf('<p style={{ position: "absolute", width: 1, height: 1, padding: 0, margin: -1, overflow: "hidden", clip: "rect(0, 0, 0, 0)", whiteSpace: "nowrap", border: 0 }} role="status" aria-live="polite" aria-atomic="true">');
  const region = panel.indexOf('<section id="research-models"');

  assert.match(panel, /<p style=\{\{ position: "absolute", width: 1, height: 1, padding: 0, margin: -1, overflow: "hidden", clip: "rect\(0, 0, 0, 0\)", whiteSpace: "nowrap", border: 0 \}\} role="status" aria-live="polite" aria-atomic="true">\{loading \? "Refreshing Research \/ Models data\." : loadError \? "Research \/ Models refresh failed\." : hasLoadedData \? "Research \/ Models data refreshed\." : ""\}<\/p>/);
  assert.ok(status >= 0 && status < region);
  assert.match(panel, /aria-labelledby="research-models-title" aria-busy=\{loading\}/);
  assert.match(panel, /className="bt-refresh" disabled=\{loading\} onClick=\{\(\) => void refresh\(\)\}/);
});

test("failed Research refreshes are distinguished from empty data", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /const \[hasLoadedData, setHasLoadedData\] = useState\(false\)/);
  assert.match(panel, /catch \(err\) \{ if \(requestId === refreshId\.current\) setLoadError/);
  assert.match(panel, /setHasLoadedData\(true\)/);
  assert.match(panel, /Showing the last successful snapshot; it may be stale\./);
  assert.match(panel, /No research data has been loaded yet\./);
  assert.match(panel, /Unavailable until the first successful refresh\./);
  assert.ok((panel.match(/researchDataEmptyState\(hasLoadedData, loadError,/g) ?? []).length >= 6);
  assert.match(panel, /Loading training results…/);
});

test("reported model evaluation metrics stay labeled as unverified diagnostics", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /Validation MSE: \{validationMetric\(imported\.validation_mse, imported\.rights_status\)\}/);
  assert.match(panel, /imported\.rights_status !== "affirmative" && imported\.rights_status !== "synthetic_only_not_market_evidence"/);
  assert.match(panel, /Validation MSE: \{validationMetric\(result\.validation_mse, result\.rights_status\)\}/);
  assert.match(panel, /Selected validation MSE: \{validationMetric\(run\.selected_validation_mse, run\.rights_status\)\}/);
  assert.match(panel, /rightsReviewNote\(result\.rights_status\)/);
  assert.match(panel, /rightsReviewNote\(run\.rights_status\)/);
  assert.match(panel, /model\.validation_mse === null \|\| !localModelUseAllowed\(model\.rights_status\) \? `Withheld · \$\{model\.rights_status \?\? "rights status unavailable"\}`/);
  assert.match(panel, /train rows \{result\.train_rows\} · validation rows \{result\.validation_rows\}/);
});

test("rights-gated validation metrics are withheld while affirmative diagnostics remain labeled", async () => {
  const render = createPanelRenderer({
    listExperiments: async () => [{
      id: 1, status: "completed", model: "ridge", target: "absolute_five_session_open_to_open_return",
      created_at: "2026-01-01T00:00:00Z", rights_status: "nonaffirmative", train_start: "2024-01-02",
      train_end: "2024-01-03", validation_start: "2024-01-04", validation_end: "2024-01-05",
      seed: 1, code_revision: "unverified", shared_core_version: "v1", training_job_sha256: null,
      artifact_id: null, selected_validation_mse: 0.234567, model_settings: {}, trials: [],
    }],
    listModels: async () => [
      { artifact_id: "restricted", model_type: "ridge", target: "absolute_five_session_open_to_open_return", bundle_version: "1", registry_version: 1, rights_status: "incomplete", feature_columns: [], validation_mse: 0.345678 },
      { artifact_id: "unknown", model_type: "ridge", target: "absolute_five_session_open_to_open_return", bundle_version: "1", registry_version: 1, rights_status: "unknown", feature_columns: [], validation_mse: 0.567891 },
      { artifact_id: "missing-rights", model_type: "ridge", target: "absolute_five_session_open_to_open_return", bundle_version: "1", registry_version: 1, feature_columns: [], validation_mse: 0.789123 },
      { artifact_id: "allowed", model_type: "ridge", target: "absolute_five_session_open_to_open_return", bundle_version: "1", registry_version: 1, rights_status: "affirmative", feature_columns: [], validation_mse: 0.456789 },
    ],
    listActiveModels: async () => [],
    listModelComparisons: async () => ({ reports: [] }),
    listTrainingResults: async () => [{
      artifact_id: "training-result", model_type: "ridge", target: "absolute_five_session_open_to_open_return",
      job_id: "job", rights_status: "incomplete", train_start: "2024-01-02", train_end: "2024-01-03",
      validation_start: "2024-01-04", validation_end: "2024-01-05", train_rows: 2, validation_rows: 1,
      validation_mse: 0.123456, seed: 1, shared_core_version: "v1", source_revision: null,
      dataset_manifest_sha256: "manifest", data_provider: "alpaca", imported_at: "2026-01-01T00:00:00Z",
    }, {
      artifact_id: "unknown-training-result", model_type: "ridge", target: "absolute_five_session_open_to_open_return",
      job_id: "job", rights_status: "unknown", validation_mse: 0.678912, imported_at: "2026-01-01T00:00:00Z",
    }, {
      artifact_id: "missing-rights-training-result", model_type: "ridge", target: "absolute_five_session_open_to_open_return",
      job_id: "job", validation_mse: 0.891234, imported_at: "2026-01-01T00:00:00Z",
    }],
  });

  findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
  await settlePanel();
  const html = renderToStaticMarkup(render());

  assert.doesNotMatch(html, /0\.123456|0\.234567|0\.345678|0\.567891|0\.678912|0\.789123|0\.891234/);
  assert.match(html, /Withheld because the rights review is incomplete\./);
  assert.match(html, /Withheld because the rights review is nonaffirmative\./);
  assert.match(html, /Withheld because rights status is unavailable\./);
  assert.match(html, /Withheld · rights status unavailable/);
  assert.match(html, /0\.456789 · unverified diagnostic/);
});

test("historical reports with redacted metrics render without dereferencing a missing report", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const client = readFileSync(new URL("./api-client.ts", import.meta.url), "utf8");

  assert.match(panel, /const report = record\.report;[\s\S]*?if \(!report\) return <article[\s\S]*?metrics withheld[\s\S]*?rightsReviewNote\(record\.rights_status\)/);
  assert.match(client, /export type ImportedModelComparison = \{[^}]*report: ModelComparisonEnvelope \| SyntheticModelComparisonEnvelope \| null/);
});

test("comparison metrics require affirmative provider rights while synthetic diagnostics remain visible", async () => {
  const review = (derivedArtifacts, localVisualization, version = 2) => ({
    ...(version === 2 ? { rights_review_version: 2, personal_research_allowed: true, local_visualization_allowed: localVisualization, redistribution_allowed: false } : {}),
    provider_plan: "Fixture plan", reviewed_on: "2026-01-01", terms_url: "https://example.com/terms",
    source_retention_allowed: true, derived_artifacts_allowed: derivedArtifacts, cloud_processing_allowed: true,
  });
  const comparison = (format, mse, licenseReview) => ({
    format,
    job_id: "fixture-job",
    dataset_manifest_sha256: "a".repeat(64),
    input_files_sha256: { "bars.parquet": "b".repeat(64), "eligibility.parquet": "c".repeat(64) },
    availability: format === "quantlab-model-comparison-synthetic-v1" ? { status: "unavailable", basis: "synthetic_data_has_no_provider_availability" } : { status: "unknown", basis: "provider_publication_unverified" },
    ...(format === "quantlab-model-comparison-synthetic-v1" ? { data_status: "synthetic_only_not_market_evidence" } : { license_review: licenseReview }),
    report: {
      target: "absolute_five_session_open_to_open_return", verification_status: "unverified", baseline_model: "momentum_baseline",
      models: [
        { model: "momentum_baseline", sample_count: 5, pooled_mse: mse, pooled_mae: mse, best_fold_mse: mse, median_fold_mse: mse, worst_fold_mse: mse, fold_mse_range: 0, pooled_mse_delta_vs_momentum_baseline: 0, folds: [{ fold: 1, validation_start: "2024-01-02", validation_end: "2024-01-08", sample_count: 5, mse, mae: mse, mse_delta_vs_momentum_baseline: 0 }] },
        { model: "ridge", sample_count: 5, pooled_mse: mse + 0.1, pooled_mae: mse + 0.1, best_fold_mse: mse + 0.1, median_fold_mse: mse + 0.1, worst_fold_mse: mse + 0.1, fold_mse_range: 0, pooled_mse_delta_vs_momentum_baseline: 0.1, folds: [{ fold: 1, validation_start: "2024-01-02", validation_end: "2024-01-08", sample_count: 5, mse: mse + 0.1, mae: mse + 0.1, mse_delta_vs_momentum_baseline: 0.1 }] },
      ],
    },
  });
  const render = createPanelRenderer({
    listExperiments: async () => [],
    listModels: async () => [],
    listActiveModels: async () => [],
    listTrainingResults: async () => [],
    listModelComparisons: async () => ({ reports: [
      { artifact_id: "nonaffirmative", imported_at: "2026-01-01T00:00:00Z", rights_status: "nonaffirmative", report: comparison("quantlab-model-comparison-v2", 0.111111, review(false, true)) },
      { artifact_id: "incomplete", imported_at: "2026-01-01T00:00:00Z", rights_status: "incomplete", report: comparison("quantlab-model-comparison-v2", 0.444444, review(true, undefined, 1)) },
      { artifact_id: "affirmative", imported_at: "2026-01-01T00:00:00Z", rights_status: "affirmative", report: comparison("quantlab-model-comparison-v2", 0.222222, review(true, true)) },
      { artifact_id: "synthetic", imported_at: "2026-01-01T00:00:00Z", rights_status: "synthetic_only_not_market_evidence", report: comparison("quantlab-model-comparison-synthetic-v1", 0.333333) },
    ] }),
  });

  findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
  await settlePanel();
  const html = renderToStaticMarkup(render());

  assert.doesNotMatch(html, /0\.111111|0\.444444/);
  assert.match(html, /Comparison metrics withheld\. Rights review does not affirm local use; derived metrics are hidden\./);
  assert.match(html, /Comparison metrics withheld\. Rights review incomplete; derived metrics are hidden\./);
  assert.match(html, /pooled MSE: 0\.222222/);
  assert.match(html, /pooled MSE: 0\.333333/);
  assert.match(html, /Generated synthetic report · diagnostics only · not market evidence/);
  assert.match(html, /Paired walk-forward comparison table/);
  assert.match(html, /BASELINE MSE/);
  assert.match(html, /CANDIDATE MSE/);
  assert.match(html, /Each candidate fold uses the same dates and observations as the baseline fold/);
  assert.match(html, /final holdout is not evaluated by this report/);
  assert.match(html, /Comparison provenance/);
  assert.match(html, /Dataset manifest SHA-256/);
  assert.match(html, /bars\.parquet/);
  assert.match(html, /Availability: unavailable · synthetic data has no provider availability/);
  assert.match(html, /Availability: unknown · provider publication unverified/);
  assert.match(html, /Source revision and execution are not independently verified/);
});

test("empty and oversized model bundles are rejected before import", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const validation = panel.indexOf("if (file.size === 0 || file.size > 20 * 1024 * 1024)");
  const importCall = panel.indexOf("api.importModel(", validation);

  assert.notEqual(validation, -1);
  assert.ok(importCall > validation);
  assert.match(panel.slice(validation, importCall), /Model bundles must be nonempty and no larger than 20 MiB\.[\s\S]*?return;/);
});

test("training-job export is serialized with other model actions", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const exportStart = panel.indexOf("async function exportTrainingJob()");
  const exportEnd = panel.indexOf("function field(", exportStart);

  assert.match(panel.slice(exportStart, exportEnd), /if \(!datasetManifest\) throw new Error\("Select a dataset manifest JSON file\."\);\s*setBusy\(true\);/);
  assert.match(panel.slice(exportStart, exportEnd), /finally \{ setBusy\(false\); \}/);
  assert.match(panel, /disabled=\{busy \|\| !datasetManifest\} onClick=\{\(\) => void exportTrainingJob\(\)\}/);
});

test("model import announces success without live-annotating its metadata and action", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const section = panel.indexOf('<section className="bt-results bt-form" aria-label="Model bundle import">');
  const announcement = panel.indexOf(
    '<p role="status" aria-live="polite" aria-atomic="true">{imported ? "Model bundle imported. Content integrity validated; provenance unverified." : ""}</p>',
    section,
  );
  const metadata = panel.indexOf('{imported && <div className="bt-status"><strong>Model metadata</strong>', announcement);
  const register = panel.indexOf(">Register this artifact</button></div>}", metadata);

  assert.ok(section >= 0 && announcement > section && metadata > announcement && register > metadata);
  assert.doesNotMatch(panel.slice(metadata, register), /role="status"|aria-live=/);
});

test("confirmed model registration remains successful when the follow-up refresh fails", async () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  let failRefresh = false;
  const imported = {
    artifact_id: "artifact",
    model_type: "ridge",
    model_version: "1",
    target: "absolute_five_session_open_to_open_return",
    training_job_id: "job",
    validation_mse: null,
    feature_columns: [],
    rights_status: "affirmative",
  };
  const render = createPanelRenderer({
    listExperiments: async () => [],
    listModels: async () => { if (failRefresh) throw new Error("catalog unavailable"); return []; },
    listActiveModels: async () => [],
    listModelComparisons: async () => ({ reports: [] }),
    listTrainingResults: async () => [],
    importModel: async () => imported,
    registerModel: async () => imported,
  });
  const refresh = async () => {
    findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
    await settlePanel();
  };

  await refresh();
  await findPanelElement(render(), element => element.props.id === "model-bundle").props.onChange({
    target: { files: [{ size: 1, arrayBuffer: async () => new ArrayBuffer(1) }], value: "" },
  });
  await settlePanel();
  failRefresh = true;
  findPanelElement(render(), element => element.props.children === "Register this artifact").props.onClick();
  await settlePanel();

  assert.match(renderToStaticMarkup(render()), /Model registered\. Refresh failed; use Refresh to verify the latest model state\./);
  assert.match(panel, /act\(\(\) => api\.activateModel\(model\.artifact_id\), "Model activated\."\)/);
});

test("Research / Models data tables expose explicit column headers", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const headers = [...panel.matchAll(/<th\b([^>]*)>/g)];

  assert.ok(headers.length > 0);
  assert.ok(headers.every(([, attributes]) => /\bscope="col"/.test(attributes)));
});

test("Research / Models scrollable tables are named and keyboard focusable", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const tables = [...panel.matchAll(/<div className="table-scroll"([^>]*)>/g)];

  assert.equal(tables.length, 3);
  assert.ok(tables.every(([, attributes]) => /\brole="region"/.test(attributes) && /\baria-label=/.test(attributes) && /\btabIndex=\{0\}/.test(attributes)));
  assert.match(panel, /aria-label=\{`Feature importance for \$\{model\.model_type\} artifact \$\{model\.artifact_id\}`\}/);
});

test("Research / Models scroll regions show keyboard focus on narrow screens", () => {
  const styles = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(
    styles,
    /\.research-models-section \.table-scroll:focus-visible\{outline:2px solid var\(--green\);outline-offset:2px\}/,
  );
});

test("model JSON, experiment JSON and the training command wrap on narrow screens", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const preElements = [...panel.matchAll(/<pre\b([^>]*)>/g)];

  assert.equal(preElements.length, 4);
  assert.ok(preElements.every(([, attributes]) => /style=\{\{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" \}\}/.test(attributes)));
});

test("synthetic comparison reports are labeled as diagnostics without provider rights claims", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /Generated synthetic report · diagnostics only · not market evidence/);
  assert.match(panel, /Generated synthetic data[\s\S]*?no market evidence or provider-rights attestation/);
  assert.match(panel, /quantlab-synthetic-training-dataset-v1/);
  assert.match(panel, /quantlab_core\.synthetic_daily_bars/);
  assert.match(panel, /Choose a valid strict synthetic manifest or a Tiingo v2\/Alpaca v3 manifest with file digests, a v2 rights review, and affirmative personal-research, retention, derived-artifact, and cloud-processing attestations/);
});

test("provider rights types and strict manifests distinguish incomplete v1 from exact v2", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const client = readFileSync(new URL("./api-client.ts", import.meta.url), "utf8");

  assert.match(client, /export type ModelComparisonLicenseReviewV1 = \{[\s\S]*rights_review_version\?: undefined;[\s\S]*personal_research_allowed\?: undefined;[\s\S]*local_visualization_allowed\?: undefined;[\s\S]*redistribution_allowed\?: undefined/);
  assert.match(client, /export type ModelComparisonLicenseReviewV2 = \{[\s\S]*rights_review_version: 2;[\s\S]*source_retention_allowed: boolean;[\s\S]*derived_artifacts_allowed: boolean;[\s\S]*cloud_processing_allowed: boolean;[\s\S]*personal_research_allowed: boolean;[\s\S]*local_visualization_allowed: boolean;[\s\S]*redistribution_allowed: boolean/);
  assert.match(panel, /function isStrictDatasetRightsReview\(value: unknown\)/);
  assert.match(panel, /if \(exactKeys\(review, legacyRightsReviewFields\)\)/);
  assert.doesNotMatch(panel, /legacyRightsReviewVersionedFields|rights_review_version === 1/);
  assert.match(
    panel,
    /typeof review\.rights_review_version === "number"[\s\S]*Number\.isSafeInteger\(review\.rights_review_version\)[\s\S]*review\.rights_review_version === 2/,
  );
  assert.match(panel, /personal_research_allowed", "local_visualization_allowed", "redistribution_allowed/);
  assert.match(panel, /review\.rights_review_version !== 2 \|\| review\.personal_research_allowed !== true/);
  assert.match(panel, /Legacy rights review v1 is incomplete: personal research, local visualization, and redistribution were not recorded and remain unknown/);
  assert.match(panel, /modelComparisonRightsSummary\(report\.license_review\)/);
});

test("synthetic training jobs use the shared-core retrieval contract", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /Generated synthetic feature rows and targets for an ephemeral smoke artifact; no external data provider, market-data license, or provider credential\./);
});

test("imported training-result history labels the manifest provider as unverified", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /\{manifestProviderLabel\(result\.data_provider\)\}/);
  assert.equal(manifestProviderLabel("synthetic"), "Synthetic-only · declared generated data · not market evidence · unverified");
  for (const provider of [null, undefined, "unknown", "unsupported"]) {
    assert.equal(manifestProviderLabel(provider), "Manifest provider: unknown · unverified");
  }
});

test("experiment history exposes the registered training-job fingerprint", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /Training job SHA-256: <code>\{run\.training_job_sha256 \?\? "Unavailable"\}<\/code>/);
});

test("Research / Models registers provider rights before importing bundles and results", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const manifestStart = panel.indexOf('aria-label="Training manifest registration"');
  const bundleStart = panel.indexOf('aria-label="Model bundle import"');
  const resultStart = panel.indexOf('aria-label="Training result import"');
  const searchStart = panel.indexOf('aria-label="Provider-backed hyperparameter search import"');
  const manifestSection = panel.slice(manifestStart, bundleStart);
  const bundleSection = panel.slice(bundleStart, resultStart);
  const resultSection = panel.slice(resultStart, searchStart);

  assert.ok(manifestStart < bundleStart && bundleStart < resultStart && resultStart < searchStart);
  assert.match(panel, /async function registerTrainingResultManifest\(\)/);
  assert.match(panel, /await api\.registerTrainingDatasetManifest\(manifest\)/);
  assert.match(manifestSection, /<label htmlFor="training-result-manifest">MATCHING DATASET MANIFEST JSON<\/label>/);
  assert.match(manifestSection, /Register matching manifest/);
  assert.match(manifestSection, /affirmative retention, derived-artifact, and cloud-processing attestations/);
  assert.match(manifestSection, /Synthetic-only bundles can be imported without a rights review/);
  assert.match(manifestSection, /Manifest registered · unverified · SHA-256/);
  assert.match(bundleSection, /Import the matching bundle after registering its provider-backed dataset manifest/);
  assert.match(resultSection, /After registering the matching manifest and importing its <code>\.qmodel<\/code>/);
  assert.match(resultSection, /Provider-backed rights attestations remain unverified/);
});

test("synthetic Colab smoke import is one action and keeps model activation explicit", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const handlerStart = panel.indexOf("async function importSyntheticSmokeArchive(");
  const handlerEnd = panel.indexOf("async function importTrainingResult(", handlerStart);
  const handler = panel.slice(handlerStart, handlerEnd);
  const importSectionStart = panel.indexOf('aria-label="Synthetic Colab model smoke import"');
  const importSectionEnd = panel.indexOf('aria-label="Training manifest registration"', importSectionStart);
  const importSection = panel.slice(importSectionStart, importSectionEnd);

  assert.notEqual(handlerStart, -1);
  assert.match(handler, /api\.importSyntheticModelSmokeArchive\(await file\.arrayBuffer\(\)\)/);
  assert.match(handler, /await refresh\(\)/);
  assert.match(handler, /registration and activation remain explicit/);
  assert.match(importSection, /accept="\.zip,application\/zip"/);
  assert.match(importSection, /synthetic portability evidence only/);
  assert.doesNotMatch(handler, /api\.registerModel|api\.activateModel/);
});

test("training job emits the point-in-time cutoff and provenance-aware result contract", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  assert.match(panel, /format: "quantlab-training-result-v2"/);
  assert.match(panel, /"feature_availability"/);
  assert.match(panel, /signal_cutoff_minutes_after_close: 0/);
});

test("point-in-time labels separate observed bar receipts from eligibility snapshots", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  assert.match(panel, /Bar features: observed receipt history/);
  assert.match(panel, /Eligibility remains a separate input/);
  assert.match(panel, /historical point-in-time availability is unverified/);
  assert.match(panel, /History SHA-256 \$\{availability\.history_sha256\}/);
});

test("registered and active models retain their linked manifest provider label", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");

  assert.match(panel, /const trainingResultProviders = new Map\([\s\S]*trainingResults\.map\(result => \[result\.artifact_id, result\.data_provider\]\)/);
  assert.equal(manifestProviderLabel("synthetic"), "Synthetic-only · declared generated data · not market evidence · unverified");
  assert.equal((panel.match(/manifestProviderLabel\(trainingResultProviders\.get\(model\.artifact_id\)\)/g) ?? []).length, 2);
  assert.equal(manifestProviderLabel("alpaca"), "Manifest provider: alpaca · unverified");
  assert.equal(manifestProviderLabel("tiingo"), "Manifest provider: tiingo · unverified");
  assert.equal(manifestProviderLabel(undefined), "Manifest provider: unknown · unverified");
});

test("hyperparameter search imports require a selected registered run and stay unverified", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const client = readFileSync(new URL("./api-client.ts", import.meta.url), "utf8");

  assert.match(panel, /SOURCE TRAINING RUN/);
  assert.match(panel, /run\.status === "completed" && run\.training_job_sha256/);
  assert.match(panel, /result\.data_provider === "tiingo" \|\| result\.data_provider === "alpaca"/);
  assert.match(panel, /Choose the registered training run that produced this search report/);
  assert.match(panel, /api\.importHyperparameterSearch\(Number\(sourceId\)/);
  assert.match(panel, /Search trials are unverified diagnostics/);
  assert.match(panel, /Generated-only search trials are unverified diagnostics labeled <code>synthetic_only_not_market_evidence<\/code>/);
  assert.match(panel, /no provider rights attestation/);
  assert.match(panel, /aria-label="Generated synthetic diagnostics"/);
  assert.match(panel, /run\.data_status === "synthetic_only_not_market_evidence"/);
  assert.match(client, /\/hyperparameter-search\/import/);
});

test("local inference rejects case-insensitive duplicate symbols before requesting a forecast", () => {
  assert.equal(hasInvalidInferenceSymbols(["SPY", "spy"]), true);
});

test("local inference rejects invalid ticker characters before requesting a forecast", () => {
  assert.equal(hasInvalidInferenceSymbols(["SPY", "BRK/ B"]), true);
});

test("local inference allows a unique valid ticker list through to the API", () => {
  assert.equal(hasInvalidInferenceSymbols(["SPY", "BRK.B", "BRK-B"]), false);
});

test("local inference source mirrors the API character, length, and credential constraints", () => {
  for (const source of ["", " source", "source\n", "source@provider", "x".repeat(65), "api token", "secret-key"]) {
    assert.equal(hasInvalidInferenceSource(source), true, source);
  }
  for (const source of ["official universe v1", "NYSE SP500—2026", "monkey-board", "keynote"]) {
    assert.equal(hasInvalidInferenceSource(source), false, source);
  }
});

test("the inference form returns on symbol errors before calling the API", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const validation = panel.indexOf("if (hasInvalidInferenceSymbols(symbols))");
  const predict = panel.indexOf("api.predictWithModel(");

  assert.notEqual(validation, -1);
  assert.ok(predict > validation);
  assert.match(panel.slice(validation, predict), /setInferenceError\([\s\S]*?\);\s*return;/);
});

test("the inference form rejects invalid eligibility sources before calling the API", () => {
  const panel = readFileSync(new URL("./research-models-panel.tsx", import.meta.url), "utf8");
  const validation = panel.indexOf("hasInvalidInferenceSource(eligibilitySource.trim())");
  const predict = panel.indexOf("api.predictWithModel(");

  assert.notEqual(validation, -1);
  assert.ok(predict > validation);
  assert.match(panel.slice(validation, predict), /setInferenceError\([\s\S]*?\);\s*return;/);
});

test("local inference rejects invalid cutoffs and accepts 16:00 without bypassing the API", async () => {
  for (const cutoff of ["", "invalid", "15:59"]) {
    let requested = false;
    const render = createPanelRenderer({ predictWithModel: async () => { requested = true; } });
    const section = () => findPanelElement(render(), element => element.props["aria-label"] === "Local model inference");
    const field = id => findPanelElement(section(), element => element.props.id === id);

    for (const [id, value] of [["inference-model", "artifact"], ["inference-date", "2024-01-02"], ["inference-symbols", "SPY"], ["eligibility-source", "test universe"], ["inference-cutoff", cutoff]]) {
      field(id).props.onChange({ target: { value } });
    }
    findPanelElement(section(), element => element.type === "button" && element.props.children === "Run local forecast").props.onClick();

    assert.equal(requested, false, `cutoff ${JSON.stringify(cutoff)} must not reach the API`);
    assert.match(renderToStaticMarkup(section()), /Signal cutoff must be a valid New York time at or after 16:00\./);
  }

  let acceptedPayload;
  const render = createPanelRenderer({ predictWithModel: async (_artifactId, payload) => {
    acceptedPayload = payload;
    return { artifact_id: "artifact" };
  } });
  const section = () => findPanelElement(render(), element => element.props["aria-label"] === "Local model inference");
  const field = id => findPanelElement(section(), element => element.props.id === id);
  for (const [id, value] of [["inference-model", "artifact"], ["inference-date", "2024-01-02"], ["inference-symbols", "SPY"], ["eligibility-source", "test universe"], ["inference-cutoff", "16:00"]]) {
    field(id).props.onChange({ target: { value } });
  }
  findPanelElement(section(), element => element.type === "button" && element.props.children === "Run local forecast").props.onClick();
  await settlePanel();

  assert.equal(acceptedPayload.signal_cutoff_time, "16:00");
});

test("default ETF eligibility fills inference inputs only after a valid response", async () => {
  const calls = [];
  const forecasts = [];
  let fail = false;
  let version = 1;
  const render = createPanelRenderer({
    listExperiments: async () => [],
    listModels: async () => [{ artifact_id: "artifact", model_type: "ridge", rights_status: "affirmative", feature_columns: [], validation_mse: null }],
    listActiveModels: async () => [],
    listModelComparisons: async () => ({ reports: [] }), listTrainingResults: async () => [],
    predictWithModel: async (artifactId, payload) => {
      forecasts.push({ artifactId, payload });
      return {
        artifact_id: artifactId, model_type: "ridge", model_version: "1",
        target: "absolute_five_session_open_to_open_return", signal_session: payload.as_of,
        eligibility_source: "QuantLab core ETF universe v1", eligibility_source_verified: false,
        data_freshness_verified: false, provenance_verified: false, forecast_only: true,
        data_availability: { policy: "reconstructed_assumption", status: "reconstructed_assumption", basis: "stored_snapshot", signal_cutoff: "2024-01-02T19:00:00-05:00", assumption: "existing stored bars" },
        orders_created: false, predictions: [],
        ...(payload.universe_id ? { universe_snapshot: { universe_id: "core-etfs-v1", version: 1, note: "Fixed curated ETF set." } } : {}),
      };
    },
    getDefaultETFEligibility: async asOf => {
      calls.push(asOf);
      if (fail) throw new Error("Eligibility unavailable");
      return {
        universe_id: "core-etfs-v1", version, as_of: asOf,
        eligibility_source: "QuantLab core ETF universe v1", symbols: ["SPY", "IWM"],
      };
    },
  });
  const section = () => findPanelElement(render(), element => element.props["aria-label"] === "Local model inference");
  const field = id => findPanelElement(section(), element => element.props.id === id);
  const load = () => findPanelElement(section(), element => element.type === "button" && element.props.children === "Load default ETF universe").props.onClick();
  const run = () => findPanelElement(section(), element => element.type === "button" && element.props.children === "Run local forecast").props.onClick();
  findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
  await settlePanel();
  field("inference-model").props.onChange({ target: { value: "artifact" } });
  field("inference-date").props.onChange({ target: { value: "2024-01-02" } });
  field("inference-symbols").props.onChange({ target: { value: "CUSTOM" } });
  field("eligibility-source").props.onChange({ target: { value: "Existing custom source" } });

  load();
  await settlePanel();
  assert.deepEqual(calls, ["2024-01-02"]);
  assert.equal(field("inference-symbols").props.value, "SPY, IWM");
  assert.equal(field("eligibility-source").props.value, "QuantLab core ETF universe v1");
  assert.match(renderToStaticMarkup(section()), /Missing data bars still block inference/);
  run();
  await settlePanel();
  assert.deepEqual(forecasts[0], {
    artifactId: "artifact",
    payload: {
      as_of: "2024-01-02", universe_id: "core-etfs-v1", universe_version: 1,
      availability_policy: "reconstructed_assumption", signal_cutoff_time: "19:00",
    },
  });
  assert.match(renderToStaticMarkup(section()), /Universe snapshot: core-etfs-v1 v1/);

  field("inference-symbols").props.onChange({ target: { value: "AAA" } });
  field("eligibility-source").props.onChange({ target: { value: "Keep this source" } });
  run();
  await settlePanel();
  assert.deepEqual(forecasts[1], {
    artifactId: "artifact",
    payload: {
      as_of: "2024-01-02", eligible_symbols: ["AAA"], eligibility_source: "Keep this source",
      availability_policy: "reconstructed_assumption", signal_cutoff_time: "19:00",
    },
  });
  field("inference-date").props.onChange({ target: { value: "2024-01-03" } });
  run();
  await settlePanel();
  assert.deepEqual(forecasts[2], {
    artifactId: "artifact",
    payload: {
      as_of: "2024-01-03", eligible_symbols: ["AAA"], eligibility_source: "Keep this source",
      availability_policy: "reconstructed_assumption", signal_cutoff_time: "19:00",
    },
  });
  version = 2;
  load();
  await settlePanel();
  assert.equal(field("inference-symbols").props.value, "AAA");
  assert.equal(field("eligibility-source").props.value, "Keep this source");
  assert.match(renderToStaticMarkup(section()), /valid default ETF membership/);
  fail = true;
  load();
  await settlePanel();
  assert.equal(field("inference-symbols").props.value, "AAA");
  assert.equal(field("eligibility-source").props.value, "Keep this source");
  assert.match(renderToStaticMarkup(section()), /Eligibility unavailable/);
});

test("inference keeps a polite status mounted through progress, results, and input changes", async () => {
  let resolveForecast;
  const forecastResponse = new Promise(resolve => { resolveForecast = resolve; });
  const render = createPanelRenderer({
    listExperiments: async () => [],
    listModels: async () => [{ artifact_id: "artifact", model_type: "ridge", rights_status: "affirmative", feature_columns: [], validation_mse: null }],
    listActiveModels: async () => [],
    listModelComparisons: async () => ({ reports: [] }),
    listTrainingResults: async () => [],
    predictWithModel: () => forecastResponse,
  });
  const inferenceSection = () => findPanelElement(render(), element => element.props["aria-label"] === "Local model inference");
  const status = () => findPanelElement(inferenceSection(), element => element.props.role === "status");
  assert.ok(status(), "The status must exist before a forecast starts");
  assert.equal(status().props.children, "");
  assert.equal(status().props["aria-live"], "polite");
  assert.equal(status().props["aria-atomic"], "true");

  findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
  await settlePanel();
  for (const [id, value] of [["inference-model", "artifact"], ["inference-date", "2024-01-02"], ["inference-symbols", "SPY"], ["eligibility-source", "test universe"]]) {
    findPanelElement(render(), element => element.props.id === id).props.onChange({ target: { value } });
  }
  findPanelElement(render(), element => element.type === "button" && element.props.children === "Run local forecast").props.onClick();
  assert.equal(status().props.children, "Forecasting with the selected model…");
  resolveForecast({ artifact_id: "artifact", model_type: "ridge", model_version: "1", target: "absolute_five_session_open_to_open_return", signal_session: "2024-01-02", eligibility_source: "test universe", data_availability: { policy: "reconstructed_assumption", status: "reconstructed_assumption", basis: "stored_snapshot", signal_cutoff: "2024-01-02T19:00:00-05:00", assumption: "existing stored bars" }, predictions: [{ symbol: "SPY", expected_absolute_return_5d: 0.01234 }] });
  await settlePanel();
  assert.match(status().props.children, /Forecast ready · 1 predictions/);
  assert.equal(findPanelElement(status(), element => element.type === "table"), undefined);
  assert.match(renderToStaticMarkup(inferenceSection()), /1\.234%/);

  findPanelElement(render(), element => element.props.id === "inference-symbols").props.onChange({ target: { value: "QQQ" } });
  assert.equal(status().props.children, "");
  assert.equal(findPanelElement(inferenceSection(), element => element.type === "table"), undefined);
});

test("refreshed rights clear cached forecasts and suppress pending responses", async () => {
  const allowedModel = { artifact_id: "artifact", model_type: "ridge", rights_status: "affirmative", feature_columns: [], validation_mse: null };
  const forecast = { artifact_id: "artifact", model_type: "ridge", model_version: "1", target: "absolute_five_session_open_to_open_return", signal_session: "2024-01-02", eligibility_source: "test universe", data_availability: { policy: "reconstructed_assumption", status: "reconstructed_assumption", basis: "stored_snapshot", signal_cutoff: "2024-01-02T19:00:00-05:00", assumption: "existing stored bars" }, predictions: [{ symbol: "SPY", expected_absolute_return_5d: 0.01234 }] };

  for (const ineligibleCatalog of [
    [],
    [{ ...allowedModel, rights_status: "incomplete" }],
    [{ ...allowedModel, rights_status: "nonaffirmative" }],
  ]) {
    let catalog = [allowedModel];
    let forecastResponse = Promise.resolve(forecast);
    let resolvePendingForecast;
    const render = createPanelRenderer({
      listExperiments: async () => [],
      listModels: async () => catalog,
      listActiveModels: async () => [],
      listModelComparisons: async () => ({ reports: [] }),
      listTrainingResults: async () => [],
      predictWithModel: () => forecastResponse,
    });
    const inferenceSection = () => findPanelElement(render(), element => element.props["aria-label"] === "Local model inference");
    const refresh = async () => {
      findPanelElement(render(), element => element.props.className === "bt-refresh").props.onClick();
      await settlePanel();
    };
    const runForecast = () => findPanelElement(render(), element => element.type === "button" && element.props.children === "Run local forecast").props.onClick();

    await refresh();
    for (const [id, value] of [["inference-model", "artifact"], ["inference-date", "2024-01-02"], ["inference-symbols", "SPY"], ["eligibility-source", "test universe"]]) {
      findPanelElement(render(), element => element.props.id === id).props.onChange({ target: { value } });
    }
    runForecast();
    await settlePanel();
    assert.match(renderToStaticMarkup(inferenceSection()), /1\.234%/);

    catalog = ineligibleCatalog;
    await refresh();
    assert.doesNotMatch(renderToStaticMarkup(inferenceSection()), /1\.234%/);

    catalog = [allowedModel];
    await refresh();
    forecastResponse = new Promise(resolve => { resolvePendingForecast = resolve; });
    runForecast();
    catalog = ineligibleCatalog;
    await refresh();
    resolvePendingForecast(forecast);
    await settlePanel();
    assert.doesNotMatch(renderToStaticMarkup(inferenceSection()), /1\.234%|Forecast ready/);
  }
});
