---
name: handoff-write
description: Write a session handoff onto this branch's scratch shelf for the next session.
disable-model-invocation: true
user-invocable: true
---

# Handoff write

Write a session handoff so a later session can continue this task.

The text after `/handoff-write` is the focus for the next session. When it is
empty, the focus is: for the next session to continue.

## Handoff path

Run `"$HOME/.agents/skills/dewey-decimal/shelf.sh" handoff` from the session's
checkout. It adds the ledger row and prints the path.

- A path: write the handoff document to that exact path.
- `exit=3`: the branch is a trunk or HEAD is detached. Ask the user whether to
  shelve there. If yes, run `".../shelf.sh" -y handoff` and use the path it
  prints.
- `exit=2`: not a git repo. Ask the user where to write the handoff.

## Worktree

If the work lives in a linked worktree that is not this session's checkout:

- Run `shelf.sh handoff` again from inside the worktree (`cd <worktree> && ...`)
  and write to that path, so the handoff lands on the worktree's shelf. Ignore
  the path above.
- Remove the unused row for the path above: `shelf.sh drop <path relative to its
  shelf, e.g. handoff/handoff.<timestamp>.md>`. Run it from this session's
  checkout. Without it, that row stays pending.
- Put a field near the top of the document: `Worktree: <absolute path> (branch
  <branch>)`. The resuming session reads it and enters that worktree.
- Tell the next session to give subagents the worktree path in their brief. A
  subagent's worktree isolation cannot target an existing worktree.

## Content

Follow the `handoff` skill for the content. Read
`"$HOME/.agents/skills/handoff/SKILL.md"` if it is not already loaded. The path
above replaces its save location.

Include a "suggested skills" section naming what the next session should load.
Do not duplicate content already captured in specs, plans, ADRs, issues,
commits, diffs or PRs; reference them by path or URL.

Done when the document exists at the path and you have told the user that path.
