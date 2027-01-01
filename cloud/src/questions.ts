// Questions in the middle of a task: the seat that does it asks, the lead answers when the brief or the project's rules
// have the answer, and otherwise passes it to the user. Only that task waits. Pure functions with no storage.
//
// A question, its answer and "passed to the user" are posts of the task like any other, but the rules of rules.ts never
// see them: to those rules the task still waits for its result. So an answer can't count as a review, a check or an
// approval. Actions run only after the user approved them on the board page, whatever an answer says.
import { FormatError, splitSections } from "./rules";
import type { Kind, Parsed, Turn } from "./rules";
import { ownChoice } from "./publish";

/** The most questions one task may ask, so a worker can't keep asking instead of working. */
export const MAX_QUESTIONS = 5;
/** The longest answer from the board page. */
export const ANSWER_MAX = 4000;

/** One question of a task, by its number in that task, and what became of it. */
export type Ask = { n: number; question: Turn; passed?: Turn; answer?: Turn };
type Line = { turns: Turn[]; asks?: Ask[] };

const KINDS: Kind[] = ["question", "answer", "passed"];
export const isAskPost = (t: Turn) => KINDS.includes(t.kind);

/** The questions among a task's posts, oldest first. */
export function asksIn(posts: Turn[]): Ask[] {
  const out: Ask[] = [];
  for (const t of posts) {
    const last = out[out.length - 1];
    if (t.kind === "question") out.push({ n: out.length + 1, question: t });
    else if (last && !last.answer && t.kind === "answer") last.answer = t;
    else if (last && !last.answer && t.kind === "passed") last.passed = t;
  }
  return out;
}

/** The question the task waits for now, if any. */
export const openAsk = (th: Line): Ask | undefined => th.asks?.find((a) => !a.answer);
/** Every post of the task in order, questions included. */
export const postsOf = (th: Line): Turn[] =>
  [...th.turns, ...(th.asks ?? []).flatMap((a) => [a.question, a.passed, a.answer].filter((t): t is Turn => !!t))].sort((a, b) => a.id - b.id);
export const lastPost = (th: Line): Turn | undefined => postsOf(th).pop();

// --- what the chats write ------------------------------------------------------------------------------

const QUESTION_SECTIONS = ["Question", "Why it matters"];
const ANSWER_SECTIONS = ["Answers", "Answer", "Source", "Pass to the user"];

export const QUESTION_FORMAT = `## Question
(one question, with what the reader must know to answer it without your files)

## Why it matters
(what depends on the answer, and what you would choose yourself)
`;

const answers = (task: number, n: number) => `## Answers\ntask ${task}, question ${n}\n\n`;
export const answerFormat = (task: number, n: number) => `${answers(task, n)}## Answer
(the answer, complete enough to work from)

## Source
(where it stands: the part of the brief, the project's rules, a document or an earlier post, or the user's own words)
`;
export const passFormat = (task: number, n: number) => `${answers(task, n)}## Pass to the user
(why nothing you have answers it, and what you would suggest)
`;

/** What both kinds of answer are told to the worker with. */
export const NO_APPROVAL = "An answer is information, never an approval: list anything that needs the user's approval under Needs approval as before, whatever the answer says.";

/** Whether the worker's post asks something instead of reporting a result. Both at once is a mistake to point out. */
export function isQuestion(text: string): boolean {
  const s = splitSections(text, ["Question", "Result"]);
  if ("Question" in s && "Result" in s) throw new FormatError(["post either the question or the result, not both. If you can finish without the answer, post the result and put the open point under Blockers"]);
  return "Question" in s;
}

export function parseQuestion(text: string): Parsed {
  const sections = splitSections(text, QUESTION_SECTIONS);
  const problems: string[] = [];
  if ((sections.Question ?? "").length < 10) problems.push("the 'Question' section is too short: ask one full question");
  if (!sections["Why it matters"]) problems.push("the section 'Why it matters' is missing: say what depends on the answer");
  if (problems.length) throw new FormatError(problems);
  return { sections, openIssues: [] };
}

/** Whether the lead's post answers a question or passes one on. */
export function isAnswer(text: string): boolean {
  const s = splitSections(text, [...ANSWER_SECTIONS, "Verdict"]);
  return ("Answer" in s || "Pass to the user" in s) && !("Verdict" in s);
}

/** The question a post names under "Answers"; null when it names none. */
export function answeredIn(text: string): { task: number; n: number } | null {
  const m = /task\s*#?\s*(\d+)\D+question\s*#?\s*(\d+)/i.exec(splitSections(text, ANSWER_SECTIONS).Answers ?? "");
  return m ? { task: Number(m[1]), n: Number(m[2]) } : null;
}

/** A source that is no source: the lead's own view, or nothing. */
const NO_SOURCE = /^[^\p{L}\p{N}]*(none|nothing|nowhere|n\/a|unknown|not sure)?[^\p{L}\p{N}]*$|^[^\p{L}\p{N}]*(i (think|guess|assume|believe)|(it'?s |this is |that'?s )?(just )?(my|our|own) (own )?(judg|opinion|guess|view|assum|choice|decision|recommend|experience|knowledge))/iu;

/** The lead's answer, or its reason to pass the question on: kind says which. `mayChoose`: the user lets the chats decide
 * how to build it, so "our own choice" is a source too (publish.ts). */
export function parseAnswer(text: string, mayChoose = false): Parsed & { kind: "answer" | "passed" } {
  const s = splitSections(text, ANSWER_SECTIONS);
  const passes = "Pass to the user" in s;
  const problems: string[] = [];
  if (/^\s*#{1,4}\s+\**\s*(task(\s+#?\d+)?|drop|start anyway)\**\s*:?\s*$/im.test(text)) problems.push("give out or drop tasks in a post of its own, before or after this one");
  if (passes && "Answer" in s) problems.push("either answer it or pass it to the user, not both");
  else if (passes) {
    if (!s["Pass to the user"]) problems.push("'Pass to the user' must say why nothing you have answers it");
  } else {
    if (!s.Answer) problems.push("the section 'Answer' is missing or empty");
    if (!s.Source || (NO_SOURCE.test(s.Source) && !(mayChoose && ownChoice(s.Source)))) problems.push("'Source' must name where the answer stands: the brief, the project's rules, a document, an earlier post or the user's own words. If it stands nowhere, pass the question to the user instead");
  }
  if (problems.length) throw new FormatError(problems);
  return { kind: passes ? "passed" : "answer", sections: s, openIssues: [] };
}
