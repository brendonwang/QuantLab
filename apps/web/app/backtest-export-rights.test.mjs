import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { backtestExportAvailable } from "./backtest-export-rights.mjs";

const review = (provider, redistribution_allowed) => ({
  provider,
  rights_review_version: 2,
  redistribution_allowed,
});

const providerManifest = redistributionAllowed => ({
  provider_labels: ["Tiingo"],
  data_origins: ["provider_api"],
  operator_rights_attestations: [{ status: "unverified", review: review("Tiingo", redistributionAllowed) }],
  parameters: {},
});

test("provider backtest exports follow the persisted redistribution review", () => {
  assert.equal(backtestExportAvailable(providerManifest(false)), false);
  assert.equal(backtestExportAvailable(providerManifest(true)), true);
});

test("provider backtest exports allow multiple affirmative reviews for one provider", () => {
  const manifest = providerManifest(true);
  manifest.operator_rights_attestations.push({
    status: "unverified",
    review: { ...review("Tiingo", true), reviewed_on: "2026-11-26" },
  });
  assert.equal(backtestExportAvailable(manifest), true);
});

test("duplicate provider snapshots with denied rights or a wrong status remain blocked", () => {
  const denied = providerManifest(true);
  denied.operator_rights_attestations.push({
    status: "unverified",
    review: review("Tiingo", false),
  });
  assert.equal(backtestExportAvailable(denied), false);

  const wrongStatus = providerManifest(true);
  wrongStatus.operator_rights_attestations.push({
    status: "affirmative",
    review: review("Tiingo", true),
  });
  assert.equal(backtestExportAvailable(wrongStatus), false);
});

test("provider model data needs its own affirmative redistribution review", () => {
  const manifest = providerManifest(true);
  manifest.parameters = {
    prediction_model: "registered",
    model_dataset_provider: "tiingo",
    model_dataset_license_review: review("Tiingo", false),
  };
  assert.equal(backtestExportAvailable(manifest), false);
  manifest.parameters.model_dataset_license_review = review("Tiingo", true);
  assert.equal(backtestExportAvailable(manifest), true);
});

test("synthetic-only bars and registered synthetic models remain exportable", () => {
  const manifest = {
    provider_labels: ["synthetic"],
    data_origins: ["synthetic_generated"],
    operator_rights_attestations: [],
    parameters: {},
  };
  assert.equal(backtestExportAvailable(manifest), true);
  manifest.parameters = {
    prediction_model: "registered",
    model_dataset_provider: "synthetic",
    model_dataset_license_review: null,
  };
  assert.equal(backtestExportAvailable(manifest), true);
});

test("malformed or incomplete provider metadata fails closed", () => {
  assert.equal(backtestExportAvailable({ ...providerManifest(true), operator_rights_attestations: undefined }), false);
  assert.equal(backtestExportAvailable({ ...providerManifest(true), operator_rights_attestations: [] }), false);
});

test("Backtesting exposes JSON export only when the persisted reviews allow it", () => {
  const panel = readFileSync(new URL("./backtesting-panel.tsx", import.meta.url), "utf8");
  assert.match(panel, /exportAvailable \? <a className="bt-export"[\s\S]*?<span className="bt-note" role="status">JSON export unavailable/);
});
