# Turn order for Ringkeeper Board debates

## Summary
Ringkeeper Board runs debates between Claude and ChatGPT. Each round has a proposer and a critic, and the roles swap
every round, with the proposer speaking first. So the order is: Claude proposes, ChatGPT criticizes, ChatGPT proposes,
Claude criticizes, Claude proposes, and so on. At each round boundary the same model speaks twice in a row. Each turn
is a separate headless CLI run on the owner's own subscription. ChatGPT runs on a Plus plan, whose Codex usage limits
are small, so every extra turn can mean hours of waiting for the limit to reset.

## Goal
Decide the turn order the board should use by default, and say why, so it gives the best answers without wasting
scarce ChatGPT Plus usage.

## Decisions so far
- Debate quality matters more than speed; a debate may take a day.
- The stop rule stays: both sides agree with no open issues in consecutive turns by different models, or the round
  limit is reached.
- The final conclusion and sign-off/dissent steps stay as they are.

## Open questions
- Keep the current order, switch to strict alternation (each model speaks once per round, roles still swapping), or
  merge the back-to-back turns into one turn that criticizes and then proposes?
- How does each option affect answer quality, the number of CLI runs per debate, and how quickly a debate converges?

## Constraints
- No API keys and no paid services; both models run on existing subscriptions through their CLIs.
- ChatGPT is on Plus: assume roughly a handful of long Codex turns per few hours.
- The turn format (Position, Evidence, Objections, Alternatives, Open issues, Agree) must stay parseable.
