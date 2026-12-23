// Who can direct a seat: the shared cases in shared/direct_cases.json must read the same here as on the Python board
// (tests/test_direct.py).
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { canDirect, directWords, heldWords, isStricter, parseDirect, readTags, type Direct } from "../src/direct";

const CASES = JSON.parse(readFileSync(new URL("../../shared/direct_cases.json", import.meta.url), "utf8"));
const TEAM = CASES.team.map((p: { id: number; name: string; role: string }) => ({ userId: p.id, name: p.name, role: p.role }));
const set = (mode: string, people: number[] = []) => ({ mode, people }) as Direct;

describe("who can direct a seat (shared with the Python board)", () => {
  it.each(CASES.can_direct)("$role $person on $mode $people: $yes", (c: any) => {
    expect(canDirect({ userId: c.person, role: c.role }, set(c.mode, c.people))).toBe(c.yes);
  });
  it.each(CASES.stricter)("$from to $to $to_people is stricter: $yes", (c: any) => {
    expect(isStricter(set(c.to, c.to_people), set(c.from, c.from_people), c.empty_team ? [] : TEAM)).toBe(c.yes);
  });
  it.each(CASES.words)("$words", (c: any) => expect(directWords(set(c.mode, [2]), "Alexey", c.people)).toBe(c.words));
  it.each(CASES.held)("$text", (c: any) => expect(heldWords("Claude Code", set(c.mode, [2]), "Alexey", c.people, c.allowed_now)).toBe(c.text));
  it.each(CASES.ask)("a chat asks for: $text", (c: any) => {
    const got = parseDirect(c.text, "Alexey", TEAM);
    if (c.problem) expect(got.problem).toContain(c.problem);
    else expect(got.direct).toEqual(set(c.mode, c.people));
  });
  it.each(CASES.tags)("tags: $text", (c: any) => {
    const got = readTags(c.text, TEAM, CASES.tag_seats);
    if (c.problem) expect(got.problem).toContain(c.problem);
    else expect(got).toEqual({ to: c.to, mentions: c.mentions, problem: "" });
  });
});
