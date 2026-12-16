// The board page's sign-in return path, the approval card and blocked writes.
import { describe, expect, it } from "vitest";
import { safeNext } from "../src/session";
import { grantRow, ranWords, requestCard, signInPage, thread } from "../src/web";
import type { Grant } from "../src/grants";
import type { DebateView } from "../src/core";

describe("signing in from a phone message", () => {
  it("returns only to the board's own pages", () => {
    expect(safeNext("/d/d0a1b2c3d")).toBe("/d/d0a1b2c3d");
    expect(safeNext("/contexts")).toBe("/contexts");
    expect(safeNext("/approvals")).toBe("/approvals");
    expect(safeNext("/")).toBe("/");
    for (const bad of ["//evil.example", "https://evil.example/d/d0a1b2c3d", "/d/d0a1b2c3d/approve", "/approvals/key", "/d/d0a1b2c3d?x=1",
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
    requests: [], grants: [], checks: [],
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

describe("a blocked write on the page", () => {
  const grant = (over: Partial<Grant> = {}): Grant => ({
    id: 7, debateId: "d0a1b2c3d", clientId: "client-7f3a9c", client: "Harbor Bakery", connection: "c-airtable-prod", connectionName: "Airtable (orders)",
    environment: "production", action: "update_records", scope: "once", state: "pending", source: "check",
    requestText: "Mark the 12 orders shipped", requestedAt: 0, grantedAt: null, grantedBy: "", note: "",
    decidedTurns: null, revokedAt: null, revokedBy: "", usedAt: null, argsHash: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", envFrom: "", ...over,
  });

  it("names the client, connection, environment and action in plain words", () => {
    const card = requestCard(grant(), "/d/d0a1b2c3d");
    for (const words of ["Harbor Bakery", "Airtable (orders)", "production", "update_records", "Mark the 12 orders shipped"]) expect(card).toContain(words);
    expect(card).toContain("<button>Approve</button>");
  });

  it("keeps Approve off when the request names another environment than the connection's", () => {
    const card = requestCard(grant({ requestText: "Update the staging orders table" }), "/d/d0a1b2c3d");
    expect(card).toContain("The request says staging, but this connection is production");
    expect(card).toContain("<button disabled>Approve</button>");
  });

  it("says what each choice lets run before you click: once is these details only, until revoked is any details", () => {
    const card = requestCard(grant({ scope: "until_revoked" }), "/approvals");
    expect(card).toContain("the exact call above, with these details. The same action with any other details needs a new approval");
    expect(card).toContain("every update_records on Airtable (orders) (production) for Harbor Bakery, whatever the details, until you press Revoke");
  });

  it("says when a write was blocked because the connection's environment changed", () => {
    const card = requestCard(grant({ environment: "staging", envFrom: "production", requestText: "Mark the orders shipped" }), "/approvals");
    expect(card).toContain("This connection&#39;s environment changed from production to staging; approve again.");
    expect(card).toContain("Approving accepts staging for this connection from now on");
  });

  it("shows whether an allowed write ran, as Connect reported it", () => {
    const c = { allowed: true, result: "" as const, resultError: "", resultAt: null };
    expect(ranWords(c)).toBe("No report from Ringkeeper Connect yet");
    expect(ranWords({ ...c, result: "ok", resultAt: 0 })).toContain("Ran ");
    expect(ranWords({ ...c, result: "failed", resultError: "record 4 is locked", resultAt: 0 })).toBe("Ran, but failed: record 4 is locked");
    expect(ranWords({ ...c, allowed: false })).toBe("Didn't run");
  });

  it("offers only what the request asked for: one write can't become until revoked", () => {
    expect(requestCard(grant(), "/approvals")).not.toContain('value="until_revoked"');
    expect(requestCard(grant({ scope: "until_revoked" }), "/approvals")).toContain('value="until_revoked"');
  });

  it("shows Revoke on a live approval only", () => {
    const active = grant({ state: "granted", scope: "until_revoked", grantedAt: 1 });
    expect(grantRow(active, "/approvals")).toContain("Revoke</button>");
    expect(grantRow({ ...active, revokedAt: 2 }, "/approvals")).not.toContain("Revoke</button>");
    expect(grantRow({ ...active, scope: "once", usedAt: 2 }, "/approvals")).not.toContain("Revoke</button>");
  });
});
