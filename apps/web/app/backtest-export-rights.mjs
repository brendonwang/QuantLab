/** @param {unknown} value @returns {value is Record<string, unknown>} */
function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** @param {unknown} manifest */
export function backtestExportAvailable(manifest) {
  if (!isRecord(manifest)) return false;
  const providers = manifest.provider_labels;
  const origins = manifest.data_origins;
  const attestations = manifest.operator_rights_attestations;
  if (
    !Array.isArray(providers) || !providers.length || !providers.every(p => typeof p === "string")
    || !Array.isArray(origins) || !origins.every(origin => typeof origin === "string")
    || !Array.isArray(attestations) || !isRecord(manifest.parameters)
  ) return false;

  const syntheticOnly = providers.length === 1 && providers[0] === "synthetic"
    && origins.length === 1 && origins[0] === "synthetic_generated" && attestations.length === 0;
  if (!syntheticOnly) {
    const rawProviders = providers.filter(provider => provider !== "synthetic");
    if (!rawProviders.length || new Set(rawProviders).size !== rawProviders.length
      || (providers.includes("synthetic") && !origins.includes("synthetic_generated"))
      || attestations.length !== rawProviders.length) return false;
    const reviewedProviders = new Set();
    for (const attestation of attestations) {
      const review = attestation?.review;
      if (attestation?.status !== "unverified" || !isRecord(review)
        || review.rights_review_version !== 2 || review.redistribution_allowed !== true
        || typeof review.provider !== "string" || !rawProviders.includes(review.provider)
        || reviewedProviders.has(review.provider)) return false;
      reviewedProviders.add(review.provider);
    }
    if (reviewedProviders.size !== rawProviders.length) return false;
  }

  const parameters = manifest.parameters;
  const hasModelRights = Object.hasOwn(parameters, "prediction_model")
    || Object.hasOwn(parameters, "model_dataset_provider")
    || Object.hasOwn(parameters, "model_dataset_license_review");
  if (!hasModelRights) return true;
  if (parameters.prediction_model !== "registered") return false;
  if (parameters.model_dataset_provider === "synthetic") {
    return parameters.model_dataset_license_review === null;
  }
  const modelReview = parameters.model_dataset_license_review;
  return ["tiingo", "alpaca"].includes(parameters.model_dataset_provider)
    && isRecord(modelReview) && modelReview.rights_review_version === 2
    && modelReview.redistribution_allowed === true;
}
