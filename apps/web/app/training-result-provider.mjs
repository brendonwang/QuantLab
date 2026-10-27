const providers = new Set(["tiingo", "alpaca", "synthetic"]);

export function manifestProviderLabel(provider) {
  return `Manifest provider: ${providers.has(provider) ? provider : "unknown"} · unverified`;
}
