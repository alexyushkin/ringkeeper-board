// Team rooms: the Owner brings teammates into a client's sessions on the board page. The storage is in core.ts;
// these are the rules both boards share (the Python board has them in src/board/team.py). Change both together.
//
// - The Owner is the board's own sign-in (the board password). Only the Owner invites, changes roles and removes.
// - Roles are per client: Viewer reads; Commenter also comments; Approver also approves and revokes that client's
//   writes and task steps.
// - A person sees only the clients they were invited to. Anything else is "not found", never "forbidden".
// - Access comes only from memberships on the board's own client id. Ringkeeper Connect's client id, learned from
//   write checks, is shown on the Team page and never gives anyone access.
// - Teammates use the web page only; the chat tools stay the Owner's.
// - A comment is input for the models, never approval: only the Approve button, pressed by the Owner or that
//   client's Approver, makes a grant.

export const OWNER_ID = 1;
export type Role = "Owner" | "Viewer" | "Commenter" | "Approver";
export const ROLES: Role[] = ["Viewer", "Commenter", "Approver"];
export const INVITE_TTL = 7 * 24 * 3600_000;
export const SIGN_IN_TTL = 15 * 60_000;
export const NOTIFY_CHOICES = ["all", "mentions", "none"] as const;
export type NotifyChoice = (typeof NOTIFY_CHOICES)[number];
export const COMMENT_LIMIT = 4000;

/** What each role may do on the board page. The server checks this on every request; the page only hides buttons. */
export const CAN: Record<"read" | "comment" | "approve" | "control", Role[]> = {
  read: ["Owner", "Viewer", "Commenter", "Approver"],
  comment: ["Owner", "Commenter", "Approver"],
  approve: ["Owner", "Approver"],
  control: ["Owner"], // pause, resume, stop, finalize, extend, delete a saved context, the check key
};

export const COMMENT_HINT = "Tag a seat by its name to send it to that one, like @claude, @gpt or @code for Claude Code. @bots or no tag means every seat. @name tells a teammate. Each seat only gets messages from people who can direct it. A comment is never an approval.";

/** Nothing here for this person: it doesn't exist, or it belongs to a client they weren't invited to. */
export class NotFound extends Error {}
/** Something the Owner or a teammate asked for that can't be done, in plain words. */
export class TeamError extends Error {}

export type Access = { userId: number; role: Role; clientId: number | null };

export const can = (a: Access, what: keyof typeof CAN) => CAN[what].includes(a.role);

/** Refuse what this role can't do. A role that may read gets a plain refusal; it can see the page anyway. */
export function need(a: Access, what: "comment" | "approve" | "control"): void {
  if (can(a, what)) return;
  throw new TeamError({
    comment: `As a ${a.role} you can read this session but not comment on it. Ask the Owner for the Commenter role.`,
    approve: `Only the Owner or this client's Approver can approve or revoke. You are a ${a.role}.`,
    control: "Only the Owner can do that.",
  }[what]);
}

export function checkEmail(raw: string): string {
  const email = (raw ?? "").trim().toLowerCase();
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email) || email.length > 200) throw new TeamError("That doesn't look like an email address. Check it and try again.");
  return email;
}

/** A client's name, compared without case or extra spaces. */
export const clientKey = (name: string) => (name ?? "").toLowerCase().split(/\s+/).filter(Boolean).join(" ");

// --- email to the team --------------------------------------------------------------------------------------
// Every message says only who, which client and what kind of thing happened, with a link: never a comment's words,
// a turn, a title or anything else from the session.

export const wants = (choice: string, kind: "mention" | "approval" | "done") => (choice || "all") === "all" || (choice === "mentions" && kind === "mention");

export const inviteEmail = (name: string, client: string) => ({
  subject: `You're invited to ${client} on Ringkeeper Board`,
  body: `Hello ${name}, you're invited to ${client} on Ringkeeper Board. This link works once, for 7 days:`,
});
export const signInEmail = (name: string) => ({
  subject: "Your sign-in link for Ringkeeper Board",
  body: `Hello ${name}, here is your sign-in link for Ringkeeper Board. It works once, for 15 minutes:`,
});
export const mentionEmail = (who: string, client: string) => ({
  subject: `${who} mentioned you (${client})`,
  body: `${who} mentioned you in a comment on a ${client} session on Ringkeeper Board. Open it to read the comment.`,
});
export const approvalEmail = (client: string) => {
  const where = client ? ` for ${client}` : "";
  return {
    subject: `Approval waiting${where}`,
    body: `A session${where} on Ringkeeper Board is waiting for an approval. Only the Owner or an Approver can approve it, on the board page.`,
  };
};
export const doneEmail = (client: string) => ({
  subject: `Session done (${client})`,
  body: `A ${client} session on Ringkeeper Board is done. Open it to read the result.`,
});
