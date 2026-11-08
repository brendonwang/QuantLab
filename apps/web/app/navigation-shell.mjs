export function horizontalNavigationScrollLeft({
  currentScrollLeft,
  viewportLeft,
  viewportRight,
  itemLeft,
  itemRight,
}) {
  if (itemLeft < viewportLeft) return Math.max(0, currentScrollLeft + itemLeft - viewportLeft);
  if (itemRight > viewportRight) return currentScrollLeft + itemRight - viewportRight;
  return currentScrollLeft;
}

export function mobileNavigationScrollBehavior(prefersReducedMotion) {
  return prefersReducedMotion ? "instant" : "smooth";
}

export function documentNavigationScrollBehavior(prefersReducedMotion, previousBehavior) {
  return prefersReducedMotion ? "auto" : previousBehavior;
}
