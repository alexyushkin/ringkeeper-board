// The board page's sign-in return path and the approval card.
import { describe, expect, it } from "vitest";
import { safeNext } from "../src/session";
import { signInPage, thread } from "../src/web";
import type { DebateView } from "../src/core";

describe("signing in from a phone message", () => {
  it("returns only to the board's own pages", () => {
    expect(safeNext("/d/d0a1b2c3d")).toBe("/d/d0a1b2c3d");
    expect(safeNext("/contexts")).toBe("/contexts");
    expect(safeNext("/")).toBe("/");
    for (const bad of ["//evil.example", "https://evil.example/d/d0a1b2c3d", "/d/d0a1b2c3d/approve", "/d/d0a1b2c3d?x=1",
      "/\\evil.example", "/d/../signout", "", null, undefined, 42]) {
      expect(safeNext(bad)).toBeNull();
    }
  });

  it("keeps the page to open in the sign-in form", async () => {
    const page = await signInPage("", 200, "/d/d0a1b2c3d").text();
    expect(page).toContain('<input type="hidden" name="next" value="/d/d0a1b2c3d">');
    expect(page).toContain("to open this page");
    expect(await signInPage().text()).not.toContain('name="next"');
  });
});

describe("the approval card", () => {
  const view = (result: string): DebateView => ({
    debate: {
      id: "d0a1b2c3d", title: "Garage queue", mode: "tasks", status: "waiting_approval", origin: "gpt", waitReason: "",
      createdAt: 0, settings: { maxRounds: 5 },
    } as unknown as DebateView["debate"],
    turns: [], seats: [], comments: [], documents: [], now: "Waiting for your approval", outcome: "",
    approval: { asks: ["Send the 12 drafts through the mailer"], by: "claude", leadNotes: "Drafts meet the criteria.", result },
  });

  it("shows the worker's whole report above Approve, escaped", () => {
    const html = thread(view("## Result\nBuilt the queue: 34 firms.\n\n## Artifacts\n- queue.csv\n<script>alert(1)</script>"));
    const card = html.slice(0, html.indexOf("Approve</button>"));
    expect(card).toContain("Send the 12 drafts through the mailer");
    expect(card).toContain("What it did and what it will change");
    expect(card).toContain("<strong>Artifacts</strong>");
    expect(card).toContain("queue.csv");
    expect(card).not.toContain("<script>alert(1)</script>");
    expect(card).toContain("&#60;script&#62;");
  });
});
