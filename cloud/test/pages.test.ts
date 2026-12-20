// Page routes that take a POST must not fail when the request carries no form body.
import { describe, expect, it } from "vitest";
import { boardPages } from "../src/pages";
import type { BoardApi } from "../src/pages";
import { makeSession } from "../src/session";

const PASSWORD = "board-test-password";
const ORIGIN = "https://board.example.test";

function fakeBoard(calls: string[]): BoardApi {
  return new Proxy({} as BoardApi, {
    get: (_, name: string) => (...args: unknown[]) => {
      calls.push(`${name}:${JSON.stringify(args.slice(0, 3))}`);
      if (name === "sessionOk") return true;
      if (name === "control" || name === "decideSteps" || name === "comment") return { ok: true, value: undefined };
      if (name === "signInLocked") return false;
      return undefined;
    },
  });
}

describe("a POST with no form body", () => {
  for (const action of ["stop", "pause", "resume", "finalize"]) {
    it(`${action} from the page works without a form body`, async () => {
      const calls: string[] = [];
      const cookie = await makeSession(PASSWORD, Date.now());
      const request = new Request(`${ORIGIN}/d/d1234abcd/${action}`, { method: "POST", headers: { Cookie: `__Host-board=${cookie}`, Origin: ORIGIN } });
      const res = await boardPages(request, fakeBoard(calls), PASSWORD, new URL(request.url), false);
      expect(res.status).toBe(303);
      expect(res.headers.get("Location")).toBe("/d/d1234abcd");
      expect(calls.some((c) => c.startsWith("control:") && c.includes(`"${action}"`))).toBe(true);
    });
  }
});
