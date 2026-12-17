import test from "node:test";
import assert from "node:assert/strict";
import { wireShellDomain } from "../../web/js/domains/shell.js";

test("lite navigation hides local controls and ignores local deep links", () => {
  const names = ["operations", "resources", "router", "evaluation", "providers-budget", "jobs", "setup"];
  const makeElement = () => ({ hidden: false, style: {}, classList: { toggle() {} }, addEventListener() {} });
  const buttons = Object.fromEntries(names.map(name => [name, makeElement()]));
  const panels = Object.fromEntries(names.map(name => [name, makeElement()]));
  const mode = makeElement();
  globalThis.document = {
    getElementById: id => id === "instanceMode" ? mode : null,
    querySelector(selector) {
      const match = selector.match(/^\[data-nav-(btn|section)="([^"]+)"\]$/);
      if (!match) return null;
      return match[1] === "btn" ? buttons[match[2]] : panels[match[2]];
    },
    querySelectorAll: () => [],
  };
  globalThis.window = { location: { search: "?nav=operations", pathname: "/" }, history: { replaceState() {} }, dispatchEvent() {} };
  globalThis.CustomEvent = class { constructor(name, options) { this.name = name; this.detail = options.detail; } };
  wireShellDomain({ mode: "lite" });
  assert.equal(buttons.operations.hidden, true);
  assert.equal(buttons.resources.hidden, true);
  assert.equal(buttons.router.hidden, false);
  assert.equal(panels.operations.style.display, "none");
  assert.equal(panels.router.style.display, "");
  assert.match(mode.textContent, /remote providers only/);
});
