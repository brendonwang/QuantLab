export function operatorRightsReviewCoverage(bars) {
  const reviewed = bars.filter((bar) => bar.operator_rights_attestation != null).length;
  return { reviewed, total: bars.length, missing: bars.length - reviewed };
}
