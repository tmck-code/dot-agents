---
description: Load dewey-decimal and resume from the newest session handoff on this branch's shelf.
---

The user explicitly asked to resume from a session handoff.

The `dewey-decimal` skill is loaded below. Its step 1 (`shelf.sh start`) already ran. Its output:

!`"$HOME/.agents/skills/dewey-decimal/shelf.sh" start 2>&1 || echo "exit=$?"`

Handle a non-zero `exit=` as step 1 says, then run `shelf.sh start` again. Continue from step 2.

!`cat "$HOME/.agents/skills/dewey-decimal/SKILL.md"`

!`cat "$HOME/.agents/skills/dewey-decimal/HANDOFFS.md"`

If the handoff has a `Worktree:` field, follow "Worktree handoffs" above before any other work.

Done when the newest pending handoff is read, marked read with `shelf.sh read`, any named worktree is entered (or the user is told it could not be), and you have told the user what it asks you to do next. If there is no `pending:` line, say so and stop.
