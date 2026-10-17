export function hasInvalidInferenceSource(source) {
  return !/^[A-Za-z0-9][A-Za-z0-9 ./_—-]{0,63}$/.test(source)
    || /(?:^|[^a-z0-9])(?:token|secret|password|credential|key)(?:$|[^a-z0-9])/i.test(source);
}
