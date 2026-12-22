// Which board is which: the cloud board is "Ringkeeper Board (online)" on every page and on the connect page.
// (The name the chat apps see, and the instructions, are in tools.ts, which only loads on Cloudflare.)
import { describe, expect, it } from "vitest";
import { html, signInPage } from "../src/web";
import { APPLE_TOUCH_ICON, FAVICON_ICO, FAVICON_SVG } from "../src/icons";

describe("the online board's label", () => {
  it("is on every page", async () => {
    for (const page of [html("Debates", "<p>x</p>", { signedIn: true }), signInPage()]) {
      const text = await page.text();
      expect(text).toContain("· Ringkeeper Board (online)</title>");
      expect(text).toContain('<span class="pill">online</span>');
      expect(text).toContain('<link rel="icon" href="/favicon.svg"');
    }
  });

  it("has the board's icon", () => {
    expect(FAVICON_SVG).toMatch(/^<svg xmlns="http:\/\/www.w3.org\/2000\/svg"/);
    expect([...FAVICON_ICO().slice(0, 4)]).toEqual([0, 0, 1, 0]);
    expect([...APPLE_TOUCH_ICON().slice(1, 4)].map((c) => String.fromCharCode(c)).join("")).toBe("PNG");
  });
});

describe("the page style", () => {
  it("styles drop-downs like the other fields", async () => {
    const text = await html("Settings", "<select><option>x</option></select>", { signedIn: true }).text();
    expect(text).toMatch(/input,select,textarea,button\{[^}]*border-radius:8px/);
  });
});

describe("the file picker", () => {
  it("styles the Choose File button like the board's other buttons", async () => {
    const text = await html("Debate", "<input type=file>", { signedIn: true }).text();
    expect(text).toMatch(/input\[type=file\]::file-selector-button\{[^}]*background:var\(--line\)/);
  });
});
