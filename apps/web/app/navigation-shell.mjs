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

export function focusNavigationTarget(target) {
  const heading = target?.matches("h1, h2, h3, h4, h5, h6")
    ? target
    : target?.querySelector("h1, h2, h3, h4, h5, h6");
  if (!heading) return;
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
}

export function mobileNavigationScrollBehavior(prefersReducedMotion) {
  return prefersReducedMotion ? "instant" : "smooth";
}

export function documentNavigationScrollBehavior(prefersReducedMotion, previousBehavior) {
  return prefersReducedMotion ? "auto" : previousBehavior;
}
