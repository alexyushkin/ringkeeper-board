// The done webhook: one POST when a debate or task session is done, for an always-on agent (OpenClaw's /hooks/agent)
// that tells the user. The same shape as the Python board's. Set up with BOARD_WEBHOOK_URL, the secret
// BOARD_WEBHOOK_TOKEN and, optionally, BOARD_WEBHOOK_FIELDS (a JSON object, e.g. {"channel": "telegram", "to": "..."}).
// The token is never logged or put in an error.
import type { OutboxItem } from "./core";

/** Tries (about a day, with the outbox's back-off) before a webhook is dropped. */
export const WEBHOOK_GIVE_UP = 24;

export type WebhookSettings = { url: string; token: string; fields: Record<string, unknown> };
type Vars = { BOARD_WEBHOOK_URL?: string; BOARD_WEBHOOK_TOKEN?: string; BOARD_WEBHOOK_FIELDS?: string };

/** The webhook settings from the Worker's variables: off (null) without a URL, or a plain problem to show. */
export function webhookSettings(env: unknown): WebhookSettings | null | { problem: string } {
  const v = (env ?? {}) as Vars;
  const url = String(v.BOARD_WEBHOOK_URL ?? "").trim();
  if (!url) return null;
  if (!/^https:\/\/[^\s/]+/i.test(url)) {
    return { problem: "BOARD_WEBHOOK_URL must be an https:// address the internet can reach, for example https://your-agent.example.ts.net/hooks/agent. Fix the secret in Cloudflare (Workers & Pages › your board › Settings › Variables and Secrets)." };
  }
  const raw = String(v.BOARD_WEBHOOK_FIELDS ?? "").trim();
  let fields: unknown = {};
  if (raw) {
    try { fields = JSON.parse(raw); } catch { fields = null; }
  }
  if (!fields || typeof fields !== "object" || Array.isArray(fields)) {
    return { problem: 'BOARD_WEBHOOK_FIELDS must be a JSON object, for example {"channel": "telegram", "to": "12345"}. Fix the secret in Cloudflare (Workers & Pages › your board › Settings › Variables and Secrets).' };
  }
  return { url, token: String(v.BOARD_WEBHOOK_TOKEN ?? "").trim(), fields: fields as Record<string, unknown> };
}

/** The JSON sent: fields OpenClaw's /hooks/agent reads (message, name, idempotencyKey, plus the extra fields), and
 * event, debate_id, subject and link for any other receiver. */
export function webhookPayload(item: OutboxItem, fields: Record<string, unknown>): Record<string, unknown> {
  const key = item.key.replace(/^webhook:/, "");
  return {
    ...fields, message: item.body, name: "Ringkeeper Board", idempotencyKey: item.key.slice(0, 200),
    event: key.startsWith("tasks_done:") ? "tasks_done" : "debate_done", debate_id: item.debateId, subject: item.subject, link: item.link,
  };
}

/** Sends one webhook. Returns "" when it went, or the problem in plain words (never the token). */
export async function sendWebhook(s: WebhookSettings, item: OutboxItem, post: typeof fetch = fetch): Promise<string> {
  const headers: Record<string, string> = { "Content-Type": "application/json", "User-Agent": "ringkeeper-board" };
  if (s.token) headers.Authorization = `Bearer ${s.token}`;
  try {
    const r = await post(s.url, { method: "POST", headers, body: JSON.stringify(webhookPayload(item, s.fields)), signal: AbortSignal.timeout(15_000) });
    if (r.ok) return "";
    return `The webhook answered ${r.status}.${r.status === 401 || r.status === 403 ? " Check BOARD_WEBHOOK_TOKEN." : " Check BOARD_WEBHOOK_URL."}`;
  } catch (e) {
    return `Could not reach the webhook (${e instanceof Error ? e.name : "error"}). Check BOARD_WEBHOOK_URL, and that the agent's address is up.`;
  }
}
