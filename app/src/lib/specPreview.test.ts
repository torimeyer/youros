import { describe, expect, it } from "vitest";
import { specPreviewLine } from "./specPreview";

const BLANK_TEMPLATE = [
  "## Problem", "", "<!-- What is broken or missing? Who is affected? -->", "",
  "## Acceptance criteria", "", "- [ ] ", "",
  "## USER FEEDBACK", "", "*(Reserved for your overrides and decisions.)*", "",
].join("\n");

describe("specPreviewLine", () => {
  it("shows nothing for a spec that is still the blank template", () => {
    expect(specPreviewLine(BLANK_TEMPLATE)).toBe("");
  });
  it("shows the author's text when it follows the template hints", () => {
    expect(specPreviewLine(`${BLANK_TEMPLATE}\n## Goal\nEdits made offline are lost.`)).toBe("Edits made offline are lost.");
  });
  it("skips comments that span several lines", () => {
    expect(specPreviewLine("<!-- first\nsecond -->\nReal text")).toBe("Real text");
  });
});
