import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { documentNavigationScrollBehavior, horizontalNavigationScrollLeft, mobileNavigationScrollBehavior } from "./navigation-shell.mjs";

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

test("mobile navigation respects reduced-motion preferences", () => {
  assert.equal(mobileNavigationScrollBehavior(true), "instant");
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
  const navigation = page.match(/<nav aria-label="Main navigation">([\s\S]*?)<\/nav>/)?.[1];
  const icons = [...(navigation ?? "").matchAll(/<span([^>]*)>[▦⌁▤↗⚙]<\/span>/g)];

  assert.ok(navigation);
  assert.match(page, /<span className="brand-mark" aria-hidden="true">Q<\/span>/);
  assert.ok(icons.length > 0);
  assert.ok(icons.every(([, attributes]) => /aria-hidden="true"/.test(attributes)));
});
