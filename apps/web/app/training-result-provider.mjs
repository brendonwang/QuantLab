const providers = new Set(["tiingo", "alpaca", "synthetic"]);

export function manifestProviderLabel(provider) {
  if (provider === "synthetic") {
    return "Synthetic-only · declared generated data · not market evidence · unverified";
  }
  return `Manifest provider: ${providers.has(provider) ? provider : "unknown"} · unverified`;
}
