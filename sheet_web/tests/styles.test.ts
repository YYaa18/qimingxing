import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
const workbookCss = readFileSync(new URL("../src/workbook/styles.css", import.meta.url), "utf8");

function rule(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`));
  if (!match) throw new Error(`Missing CSS rule: ${selector}`);
  return match[1];
}

describe("grid painting regressions", () => {
  it("does not draw a full-grid focus outline after cell selection", () => {
    const scroll = rule(".grid-scroll");
    expect(scroll).toContain("outline: none");
    expect(css).not.toMatch(/\.grid-scroll:focus-visible\s*\{[^}]*outline:\s*2px/);
  });

  it("keeps the sticky header on its own layer without transforming rows", () => {
    expect(rule(".grid-header")).toContain("transform: translateZ(0)");
    expect(rule(".grid-rows")).not.toContain("transform");
  });

  it("centers single-line cell editor text within the row", () => {
    expect(rule(".cell-editor")).toContain("line-height: 26px");
    expect(rule("textarea.cell-editor")).toContain("line-height: 1.45");
  });

  it("hides the redundant workbook toolbar while keeping the formula bar in embedded mode", () => {
    expect(workbookCss).toMatch(/\.sheet-app\.is-embedded \.wb-toolbar\s*\{[^}]*display:\s*none/);
    expect(workbookCss).not.toMatch(/\.sheet-app\.is-embedded \.wb-formula-bar\s*\{[^}]*display:\s*none/);
  });
});
