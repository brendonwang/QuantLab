export function parseDatasetManifestBytes(bytes) {
  let manifest;
  try {
    manifest = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    throw new Error("Dataset manifest must be valid UTF-8 JSON.");
  }
  if (manifest === null || typeof manifest !== "object" || Array.isArray(manifest)) {
    throw new Error("Dataset manifest must be a JSON object.");
  }
  return manifest;
}
