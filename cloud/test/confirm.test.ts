// Nothing is deleted by one accidental click: the page script asks first, and Cancel stops the form.
import { runInNewContext } from "node:vm";
import { describe, expect, it } from "vitest";
import { APP_JS, contextsPage, debatePage, teamPage } from "../src/web";

type El = { getAttribute: (n: string) => string | null };
const el = (question: string | null): El => ({ getAttribute: (n) => (n === "data-confirm" ? question : null) });

/** Submits a form through the board's page script, with the person answering the question. */
function submit(form: El, button: El | null, answer: boolean) {
  let onSubmit: (ev: unknown) => void = () => {};
  const asked: string[] = [];
  const document = {
    addEventListener: (type: string, fn: typeof onSubmit) => { if (type === "submit") onSubmit = fn; },
    getElementById: () => null, querySelectorAll: () => [],
  };
  runInNewContext(APP_JS, { document, window: { confirm: (q: string) => { asked.push(q); return answer; } } });
  let sent = true;
  onSubmit({ target: form, submitter: button, preventDefault: () => { sent = false; } });
  return { asked, sent };
}

describe("asking before a delete", () => {
  it("Cancel keeps it, OK deletes it", () => {
    expect(submit(el("Delete it?"), el(null), false)).toEqual({ asked: ["Delete it?"], sent: false });
    expect(submit(el("Delete it?"), el(null), true)).toEqual({ asked: ["Delete it?"], sent: true });
  });

  it("asks for the button pressed, and never for other forms", () => {
    expect(submit(el(null), el("Remove Dana?"), false)).toEqual({ asked: ["Remove Dana?"], sent: false });
    expect(submit(el(null), el(null), false)).toEqual({ asked: [], sent: true });
    expect(submit(el(null), null, false)).toEqual({ asked: [], sent: true });
  });

  it("the delete of a session, a saved context and the removal of a person each carry their question", async () => {
    const debate = await debatePage({
      debate: { id: "d0a1b2c3d", title: 'The "spring" menu', mode: "live", status: "done", origin: "claude", waitReason: "", focus: "", createdAt: 0, settings: { maxRounds: 3 },
        brief: { summary: "", goal: "", decisions_so_far: [], open_questions: [], constraints: [] } },
      turns: [], seats: [], comments: [], documents: [], now: "", outcome: "", approval: null, requests: [], grants: [], checks: [], files: [],
      pendingChecks: [], versionLines: [], revision: "", role: "Owner", client: "", viewerId: 1, headless: false,
    } as never).text();
    expect(debate).toMatch(/action="\/d\/d0a1b2c3d\/delete" data-confirm="Delete &#34;The &#34;spring&#34; menu&#34; for good, with its files\? Approvals stay on record\."/);
    const contexts = await contextsPage([{ id: 7, app: "claude", name: "Pricing", project: "", chat: "", summary: "", keyPoints: [], decisions: [], openQuestions: [], documents: [], createdAt: 0, updatedAt: 0 }] as never).text();
    expect(contexts).toMatch(/action="\/contexts\/7\/delete" data-confirm="Delete the saved context &#34;Pricing&#34; for good\?/);
    const team = await teamPage({ client: { id: 1, name: "Harbor Bakery", connectId: "" }, members: [{ userId: 2, name: "Dana", email: "dana@example.com", role: "Viewer" }], invites: [] }).text();
    expect(team).toContain('value="remove" data-confirm="Remove Dana?');
  });
});
