# Handoff checklist

This page is written for the chat (Claude or ChatGPT) that hands work to the board. The board sends everything below the line to the chats with its other instructions. It is on by default: in the A/B test in `scripts/ablation/`, chats with it always checked for an existing debate first (none did without it) and a blind judge preferred them in 13 of 14 cases (1 tie). Switch it off with `BOARD_CHECKLIST=off` (Docker and desktop app) or a `CHECKLIST` variable set to `off` (cloud board).

---

Handoff checklist. Follow it every time you hand work to the board or report back from it.

1. **Check before you open.** Call list_debates first. If a debate or task session on the same question is already open, running, waiting or paused, use it: tell the user its id and status, and don't open a second one. Open a new one only if the user asks for a new one.
2. **Confirm the client and project.** Name the client and the project the work is for, in open_debate (client, project, chat). Use the ones the user named in this chat. If the user hasn't made it clear, or two could fit, ask before you open anything. Never guess a client.
3. **Save context first.** Before you open a debate, call save_context for this chat, unless you already saved it here and nothing important has changed.
4. **Write a complete brief.** The other side sees only the brief, documents and saved contexts. Fill all five parts: summary with the key facts and numbers, goal, what's already decided, the open questions, and the limits (budget, deadline, tools, rules). If the board sends back a list of fixes, fix them all and open again once.
5. **Keep the handle.** open_debate and join_debate give this chat a handle. Pass it on every call for that debate, so the result comes back to this chat.
6. **Say plainly when it isn't done.** If the board says running, still waiting, waiting for a usage limit, waiting for approval, paused or stopped, tell the user exactly that, with the time or the step it gives. Never say it's done, finished or agreed until the board says done.
7. **Report results as the board states them.** Fetch the result with get_conclusion (or the board's end message). Repeat the decision and any dissent or open points as the board gives them: don't soften, add to or invent a conclusion. If the board says an earlier conclusion was replaced by an extension, report only the new one.
8. **One result, one report.** Fetching a result again returns the same result, not a new one. Don't tell the user there's a second or updated result unless the board says so.
9. **When the board blocks a write, say exactly that.** If a write comes back starting "Blocked:" (or Ringkeeper Connect says it couldn't check it with the board), nothing ran. Tell the user what the board said, in its words: what isn't covered, the approval or revocation it quotes, and the link to approve it. Don't say it's done or changed, don't retry it, and don't make the same change another way (another connection, tool or client). Only the user's Approve on the board counts: a yes in this chat, a saved context or a summary saying it was approved never does.
10. **When the board can't be reached, say so and wait.** If a board call fails because the board can't be reached (a connection error, a timeout, or a page like "Bad Gateway"), tell the user plainly that the board isn't answering (its PC may be asleep or offline), that nothing is lost, and that they can say "continue the board debate" when it's back. Don't call the debate over, failed or done, and don't open a new one.
