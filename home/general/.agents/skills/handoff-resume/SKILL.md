---
name: handoff-resume
description: Load dewey-decimal and resume from the newest session handoff on this branch's shelf.
disable-model-invocation: true
user-invocable: true
---

# Handoff resume

The user explicitly asked to resume from a session handoff.

1. Read `"$HOME/.agents/skills/dewey-decimal/SKILL.md"` if it is not already
   loaded. Its step 1 covers the exit codes from `shelf.sh start`.
2. Run `"$HOME/.agents/skills/dewey-decimal/shelf.sh" start` from the session's
   checkout. Handle a non-zero `exit=` the way the `dewey-decimal` skill's step 1
   says, then run it again.
3. Read `"$HOME/.agents/skills/dewey-decimal/HANDOFFS.md"` and continue from
   step 2 of the `dewey-decimal` skill.
4. If the handoff carries a `Worktree:` field, follow "Worktree handoffs" in
   `HANDOFFS.md` before any other work.

Done when the newest pending handoff is read, marked read with `shelf.sh read`,
any named worktree is entered (or the user is told it could not be), and you
have told the user what it asks you to do next. If there is no `pending:` line,
say so and stop.
