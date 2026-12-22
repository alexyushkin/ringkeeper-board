// Revision ids: the shared cases in shared/revision_vectors.json must give the same payload, hash and id here as on
// the Python board (tests/test_revision.py), so the same result has the same id on both boards.
import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { REVISION_RE, contentOf, normalizeText, revisionHash, revisionId, revisionPayload, versionOf } from "../src/revision";
import type { FileRef } from "../src/revision";

const FILE = new URL("../../shared/revision_vectors.json", import.meta.url);
const present = existsSync(FILE);
const cases: { name: string; version: number; text: string; files: FileRef[]; payload: string; hash: string; id: string }[] =
  present ? JSON.parse(readFileSync(FILE, "utf8")).cases : [];

describe.skipIf(!present)("revision ids match the shared cases", () => {
  for (const c of cases) {
    it(c.name, () => {
      expect(revisionPayload(c.text, c.files)).toBe(c.payload);
      expect(revisionHash(c.text, c.files)).toBe(c.hash);
      expect(revisionId(c.version, revisionHash(c.text, c.files))).toBe(c.id);
    });
  }
});

describe("revision ids", () => {
  it("trims only spaces, tabs and line breaks, and turns Windows line endings into \\n", () => {
    expect(normalizeText(" \r\nA\r\nB\t\n")).toBe("A\nB");
    expect(normalizeText("\u00a0A")).toBe("\u00a0A");
  });
  it("reads the version number and the content part back", () => {
    const id = revisionId(4, "0123456789abcdef");
    expect(id).toBe("v4-0123456789ab");
    expect(versionOf(id)).toBe(4);
    expect(contentOf(id)).toBe("0123456789ab");
    expect(REVISION_RE.exec(`Checked: ${id} (keep it)`)?.[0]).toBe(id);
  });
});
