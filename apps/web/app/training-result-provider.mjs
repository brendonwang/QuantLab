const providers = new Set(["tiingo", "alpaca", "synthetic"]);

export function manifestProviderLabel(provider) {
  if (provider === "synthetic") {
    return "Declared generated synthetic · not market evidence · unverified";
  }
  return `Manifest provider: ${providers.has(provider) ? provider : "unknown"} · unverified`;
}
