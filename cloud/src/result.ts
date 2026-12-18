// What a board-page action came to. An error's class doesn't survive a Durable Object call, so it is sent as data.
import { NotFound, TeamError } from "./team";

export type PageResult<T = null> = { ok: true; value: T } | { ok: false; kind: "not_found" | "refused" | "invalid"; message: string };

export function asResult<T>(fn: () => T): PageResult<T> {
  try {
    return { ok: true, value: fn() };
  } catch (e) {
    const message = e instanceof Error ? e.message : String(e);
    if (e instanceof NotFound) return { ok: false, kind: "not_found", message };
    if (e instanceof TeamError) return { ok: false, kind: "refused", message };
    return { ok: false, kind: "invalid", message };
  }
}

export async function asResultAsync<T>(fn: () => Promise<T>): Promise<PageResult<T>> {
  try {
    return { ok: true, value: await fn() };
  } catch (e) {
    return asResult(() => { throw e; });
  }
}

