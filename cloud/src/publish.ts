// Publishing without the user: the Owner lets the lead of one task session approve publishing by itself, with a button on
// the board page ("Decide without me"). Pure functions with no storage; core.ts uses them when the lead accepts.
//
// Only the Owner turns it on, per session or as the start value of new ones, and only on the page: no tool, post or comment
// does. It covers publishing what the session builds and nothing else. A result that also asks for something else (money,
// messages to people, deleting, access, real data) waits for the user as a whole, and so does the next publish after one
// that failed. The board reads what the worker wrote, so it can't see what really gets published: the lead has to check.
//
// The approval is a grant like any other, for one result version, with the lead's name on it and no user.
//
// The Python board has the same rules in src/board/publish.py. Change both together.
import type { Grant } from "./grants";
import { APPROVE, PUBLISHED, RESULT_SECTIONS, REVIEW_SECTIONS, splitSections } from "./rules";
import { PLAN_SECTIONS } from "./tasks";

// "Publish version 63 once, keeping sending off". Also "**Deploy** ..." and "- publish: ...".
const PUBLISH = /^[^\p{L}\p{N}]*(?:re-?)?(?:publish|deploy)\b/iu;
const STEPS = String.raw`send|e-?mail|text|message|call|notify|invite|contact|announce|post|share|delete|remove|erase|wipe|drop|reset|clear|` +
  String.raw`pay|buy|purchase|order|charge|refund|subscribe|upgrade|renew|grant|revoke|allow|change|update|correct|fix|edit|set|` +
  String.raw`turn|switch|enable|disable|activate|start|launch|run|apply|create|add|insert|import|load|fill|seed|write|overwrite|` +
  String.raw`replace|merge|move|copy|sync|transfer|rotate`;
// What it says it leaves alone isn't a step. "I will not press the button, fill the list" goes on over a comma; "without
// changing data", "keeping sending off" and "not version 2" end at one, so what comes after it is read.
const LEFT = new RegExp(
  String.raw`\b(?:not|never|don't|doesn't|won't)\s+(?:${STEPS}|press|click|touch|use|open)\b(?:(?!\b(?:and|then|but|also|` +
  String.raw`plus)\b)[^;.])*|\b(?:without|keeping|leaving|not|no|never|nothing|don't|doesn't|won't)\b(?:(?!\b(?:and|then|but|also|` +
  String.raw`plus)\b)[^,;.])*`, "gi");
// A second step in the same line that isn't publishing: "Publish version 3 and email the customers".
const ALSO = new RegExp(String.raw`(?:\b(?:and|then|also|plus|but)\b|[,;.&+])\s*(?:(?:then|also|i|we|will|i'll|we'll)\s+)*(?:${STEPS})\b|\b(?:migrat|` +
  String.raw`backfill)\w*`, "i");
// Publishing something to people is contacting them, not putting a version live: "Publish the newsletter".
const TO_PEOPLE = new RegExp(
  String.raw`^[^\p{L}\p{N}]*(?:re-?)?(?:publish|deploy)\w*[^\p{L}\p{N}]+(?:(?!version\b)[\p{L}\p{N}_'-]+\s+){0,3}?(?:campaigns?|` +
  String.raw`ads?|adverts?|newsletters?|e-?mails?|sms|messages?|posts?|listings?|announcements?)\s*(?:$|[,;.:!]|(?:to|on|in|for|` +
  String.raw`now|once|today)\b)`, "iu");

export const LEAD = ", the lead";

/** Whether a line under "Needs approval" asks to publish, and for nothing else. */
export function isPublish(ask: string): boolean {
  const line = ask.replaceAll("\u2019", "'");
  return PUBLISH.test(line) && !TO_PEOPLE.test(line) && !ALSO.test(line.replace(LEFT, " "));
}

export const onlyPublishes = (asks: string[]) => asks.length > 0 && asks.every(isPublish);

/** Who approved, as the record and the pages show it. */
export const leadName = (name: string) => `${name}${LEAD}`;

/** Whether the lead approved it, not a person. */
export const byLead = (g: Grant) => g.state === "granted" && g.grantedByUser == null && g.grantedBy.endsWith(LEAD);

/** The lead's decision under "Approve publishing": yes, ask the user, or null when it says neither. */
export const approveIn = (text: string) => yesNo(splitSections(text, ["Reviewed", ...REVIEW_SECTIONS, ...PLAN_SECTIONS])[APPROVE], "ask");

/** What the worker says about the publish under "Published": yes, no, or null when it says neither. */
export const publishedIn = (text: string) => yesNo(splitSections(text, RESULT_SECTIONS)[PUBLISHED], "no");

function yesNo(words: string | undefined, no: "ask" | "no"): boolean | null {
  const m = (no === "ask" ? /^[^\p{L}\p{N}]*(yes|ask)\b/iu : /^[^\p{L}\p{N}]*(yes|no)\b/iu).exec(words ?? "");
  return m ? m[1].toLowerCase() === "yes" : null;
}

/** Whether an answer's source is the two chats' own choice, which the user allows with the same button. */
export const ownChoice = (source: string) => /^[^\p{L}\p{N}]*our own choice\b/iu.test(source);

// --- what the chats read -----------------------------------------------------------------------------

export const APPROVE_FORMAT = `## ${APPROVE}
(only with accept: yes, or "ask the user" and why)

`;

export const PUBLISHED_FORMAT = `## ${PUBLISHED}
(yes or no: whether it is live now, and what you saw when you looked)

`;

export const FAILED_BEFORE = `The last publish you approved didn't work, so this one waits for the user. Once they have approved it on the board page, you can approve the next ones again.`;
export const NOT_ONLY = `It asks for more than publishing, or for a publish in words the board can't be sure of, so if you accept, the board asks the user about the whole list. To keep the publish from waiting, send it back and ask for the publish on a line of its own that starts with "Publish", with the rest left for a later result.`;
export const PROGRAM = `It asks to publish, but the worker program on the user's computer never publishes by itself, so if you accept, the board asks the user. To publish without them, give that as a task to a seat held by a chat that can do it.`;
export const ASKS_YOU = `It asks to publish this version, and the user lets you decide. If you accept, say under "Approve publishing" whether it goes live. With yes the worker publishes at once, without the user.`;
export const NEEDS_ONE = `this result asks to publish, and the user lets you decide. Add "## ${APPROVE}" with yes, or with "ask the user" and why`;
export const NEEDS_REPORT = `you had the OK to publish, so add "## ${PUBLISHED}" with yes or no, and what you saw when you looked`;
export const LEAD_RULE = `The user turned on "Decide without me" for this session, so you approve publishing what it builds. Say yes only after you checked the result yourself, when the line asks for nothing but publishing it, and when there is a way back to the version before. Anything that spends money, contacts people, deletes, changes access or changes real data is the user's: answer "ask the user".`;
export const WORKER_RULE = `The user lets the lead approve publishing in this session, so a publish doesn't wait for the user. Put it under Needs approval as one line that starts with "Publish" and names the version. Don't mix it with anything else there: a list with another step in it waits for the user as a whole, so ask for the publish first and for the rest in a later result. Write only steps there, not what you leave alone.`;
export const OWN_CHOICE = `The user wants you two to decide how to build it. If the question is only about that, choose what fits the goal best, and write "our own choice" under Source. Pass on what only the user can know or decide: money, people, deleting, access, real data.`;
