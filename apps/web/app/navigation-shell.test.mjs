import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { documentNavigationScrollBehavior, focusNavigationTarget, horizontalNavigationScrollLeft, mobileNavigationScrollBehavior } from "./navigation-shell.mjs";

test("navigation focuses its destination heading without changing the fragment scroll", () => {
  const focusCalls = [];
  const heading = { tabIndex: 0, focus: options => focusCalls.push(options) };
  const target = {
    matches: () => false,
    querySelector: selector => selector === "h1, h2, h3, h4, h5, h6" ? heading : null,
  };

  focusNavigationTarget(target);

  assert.equal(heading.tabIndex, -1);
  assert.deepEqual(focusCalls, [{ preventScroll: true }]);
});

test("desktop and mobile navigation both move keyboard focus to the selected section", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.equal((page.match(/onClick=\{focusNavigationTargetFromLink\}/g) ?? []).length, 2);
  assert.match(page, /focusNavigationTarget\(target\)/);
});

test("mobile navigation scrolls a hash-selected tab into view", () => {
  assert.equal(horizontalNavigationScrollLeft({ currentScrollLeft: 0, viewportLeft: 10, viewportRight: 110, itemLeft: 120, itemRight: 160 }), 50);
  assert.equal(horizontalNavigationScrollLeft({ currentScrollLeft: 50, viewportLeft: 10, viewportRight: 110, itemLeft: -20, itemRight: 20 }), 20);
  assert.equal(horizontalNavigationScrollLeft({ currentScrollLeft: 50, viewportLeft: 10, viewportRight: 110, itemLeft: 30, itemRight: 70 }), 50);
});

test("mobile navigation keeps the active tab visible when the viewport becomes narrow", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

  assert.match(page, /window\.addEventListener\("resize", syncMobileNavigation\)/);
  assert.match(page, /window\.removeEventListener\("resize", syncMobileNavigation\)/);
});

test("tabbing reveals a partially clipped link before it is activated", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const nav = page.match(/<nav className="mobile-nav"([\s\S]*?)<a /)?.[1];
  assert.ok(nav);
  assert.match(nav, /onFocus=.*target\.matches\("a:focus-visible"\)/s);
  assert.match(nav, /target\.scrollIntoView\(\{ behavior: "instant", block: "nearest", inline: "center" \}\)/);
});

test("mobile navigation keeps keyboard focus outlines inside its clipped scroll area", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");
  const focusRule = css.match(/\.mobile-nav a:focus-visible\s*\{([^}]*)\}/)?.[1];
  assert.ok(focusRule);
  const outlineWidth = Number(focusRule.match(/\boutline:\s*(\d+)px/)?.[1]);
  const outlineOffset = Number(focusRule.match(/\boutline-offset:\s*(-?\d+)px/)?.[1]);

  assert.ok(outlineWidth > 0);
  assert.ok(outlineWidth + outlineOffset <= 0, "focus outline must fit inside the link bounds");
});

test("mobile navigation respects reduced-motion preferences", () => {
  assert.equal(mobileNavigationScrollBehavior(true), "auto");
  assert.equal(mobileNavigationScrollBehavior(false), "smooth");
});

test("section navigation disables document smooth scrolling when reduced motion is preferred", () => {
  assert.equal(documentNavigationScrollBehavior(true, "smooth"), "auto");
  assert.equal(documentNavigationScrollBehavior(false, "smooth"), "smooth");
});

test("sidebar navigation remains reachable when its contents exceed viewport height", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /\.sidebar\s*\{[^}]*overflow-y:\s*auto/);
});

test("mobile shell does not render a duplicate desktop brand row", () => {
  const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8");

  assert.match(css, /@media\s*\(max-width:\s*600px\)\s*\{\s*\.sidebar\s*\{[^}]*display:\s*none/);
});

test("desktop and mobile shells use the QuantLab identity and document metadata", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const layout = readFileSync(new URL("./layout.tsx", import.meta.url), "utf8");

  assert.match(page, /brand-mark" aria-hidden="true">Q<\/span><span>QuantLab<\/span>/);
  assert.match(page, /mobile-brand">QuantLab<\/div>/);
  assert.doesNotMatch(page, /TRADE|\/LAB/);
  assert.match(layout, /title:\s*"QuantLab"/);
  assert.match(layout, /description:\s*"Local quantitative trading research and paper trading workspace\."/);
});

test("API connection changes are announced politely only in the top bar", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const topStatus = page.match(/<div className="top-status"([^>]*)>([\s\S]*?)<\/div>/);
  const sidebarStatus = page.match(/<div className="connection"([^>]*)>([\s\S]*?)<\/div>/);

  assert.ok(topStatus);
  assert.match(topStatus[1], /role="status"/);
  assert.match(topStatus[1], /aria-live="polite"/);
  assert.match(topStatus[2], /health === "online" \? "Connected"/);
  assert.match(topStatus[2], /health === "offline" \? "API unavailable"/);
  assert.ok(sidebarStatus);
  assert.doesNotMatch(sidebarStatus[1], /role="status"|aria-live=/);
});

test("decorative shell and desktop navigation glyphs are hidden from assistive technology", () => {
  const page = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
  const navigation = page.match(/<nav aria-label="Main navigation"[^>]*>([\s\S]*?)<\/nav>/)?.[1];
  const icons = [...(navigation ?? "").matchAll(/<span([^>]*)>[▦⌁▤↗⚙]<\/span>/g)];

  assert.ok(navigation);
  assert.match(page, /<span className="brand-mark" aria-hidden="true">Q<\/span>/);
  assert.ok(icons.length > 0);
  assert.ok(icons.every(([, attributes]) => /aria-hidden="true"/.test(attributes)));
});
