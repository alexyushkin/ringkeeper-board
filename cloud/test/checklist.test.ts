// The cloud board's copy of the handoff checklist must match docs/HANDOFF-CHECKLIST.md (the part below "---").
// A copy deployed with the Deploy button has no docs folder, so the check is skipped there.
import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { CHECKLIST } from "../src/checklist";

const DOC = new URL("../../docs/HANDOFF-CHECKLIST.md", import.meta.url);

describe.skipIf(!existsSync(DOC))("handoff checklist", () => {
  it("matches the doc", () => {
    const lines = readFileSync(DOC, "utf8").replace(/\r\n/g, "\n").split("\n");
    expect(CHECKLIST).toBe(lines.slice(lines.indexOf("---") + 1).join("\n").trim());
  });
});
