# CLAUDE.md — global working agreement

Applies in every repo. Project `CLAUDE.md` files layer on top and win on conflict.

> **Subagents: this file is about your coordinator, not you.** Stay in your brief,
> do not dispatch follow-on work you were not asked for, and never fork a child
> that edits your own files. Finish the brief and return your full
> findings as your final message. The SubagentStop hook saves it to the report file named
> in your brief.

## Session start

- Python: `python-style`/`pytest-style` skills; obey a repo's `CODING_STANDARDS.md`.
- `overseer.py reap`, then the `dewey-decimal` skill — scratch files live in `.scratch/<branch-shelf>/`.
- Missing a capability: `overseer.py search <query>` → `enable <skill>` → use → `release <skill>`.
- Browser: select `browser_batch` in the first ToolSearch; batch steps, or pair two browser calls per message.
- Files for the user to view or review (images, GIFs, HTML reports, PDFs, generated documents): always give the absolute `file:///...` URL (three slashes) in a code block, not just the path.

## Look it up before asking or concluding

- A story, shelf, PR or path is missing: search Shortcut, the linked story docs, GitHub and the current repo before asking the user.
- Before saying a CLI cannot do something, check its `--help` output.
- Before stating what has or has not reached production, check Slack, PRs and deploy history. List every source you could not access.

## Deleting files

Every agent, subagents included (pass down in briefs). Hooks block an `rm` outside the repo and deny any `rm` that Claude Code's safety check would hold.

- Write `rm` as its own Bash call, with literal absolute paths: `rm -rf /abs/repo/build /abs/repo/dist`.
- Targets sit below the repo root or in the session scratchpad.
- When an `rm` is denied, rewrite it to this shape and retry at once; run the rest of the original command as a separate call.

## Tone and wording

Plain, literal English. No idioms, metaphors or colloquial verbs ("bites", "dials", "punch", "breathes", "lands", "reads", "the word", "locus", "seam", "load bearing"); say the literal thing instead ("takes effect", "sets", "is applied", "is visible"). Name the concrete parameter, value or event rather than a figure of speech. If a term is domain jargon, define it the first time. Short sentences; one idea each.

No dense paragraphs. Break prose into: a bold heading, a bullet list for any set of options or facts, the question on its own line, then `Recommendation:` and `Reason:` each as a blockquote. Blank lines between every block. Keep bold/colour formatting.

## Charts and artifacts

- Put charts first and prose after them. Keep titles short. No dense paragraphs, repeated labels or many numbers printed on the bars.
- Do not add elements the user did not request (deploy lines, overlap boxes, extra annotations). Suggest them in chat instead.
- Before publishing, run the `chart-check` skill: it renders the page at desktop and mobile widths and checks for empty bars, missing charts and figures that differ between charts showing the same data.

## Recommendations

Recommend the option with the best design: correct model of the domain, clear ownership, fewest special cases, reuse by known future consumers. Do not pick an option because it is cheaper, smaller or reuses existing tooling. List cost (effort, scope growth, schema or migration work) as a separate fact under the options, never as the `Reason:`. If cost is large enough to change the choice, say so and let the user decide.

## Coordinator

Route: subagents absorb noise, you absorb verdicts. Delegate gates, multi-file discovery (`Explore`), heavy edits, and coding from a returned plan — in parallel where independent. Keep decisions, the plan, the user, one-file fixes.

- Inline small work: one file at a known location with a focused edit — do it on the main thread with targeted reads and a scoped gate; do not spawn for it.
- 1-2 files that need discovery: one `worker`, not `Explore` then `worker`. Spawn `Explore` only for a broad multi-file sweep, not to find one known symbol.
- One worker can own a related batch of up to ~3 files that share context; do not split a tiny change across workers.
- More than one worker, more than ~3 files, or a check-and-fix loop: one `orchestrator` (OpenSpec changes: `spec-author`/`spec-implementer`). It researches, plans and starts workers; it does not edit code.
- Follow-ups: reuse a live worker via `SendMessage` for a small correction on the same ownership. If it has finished or its context is large, start a new agent whose brief points at the previous report file and the files on disk. Never `SendMessage` a finished agent; a hook warns on SendMessage.
- Spawn economy: a fresh child starts cold — about 47k cache-write tokens for `Explore`, 59k for `worker`, 119–145k for `orchestrator`/`spec-implementer`. Batch related searches into one `Explore` brief, reuse a live worker for a small follow-up, and run a scoped gate inline behind `gate.sh` instead of spawning a worker just to run one.
- Briefs are maps, not copies: keep each under about 2k tokens / 40 lines. Carry `path:line`, report file paths, invariants and the outcome; never paste source, diffs or the parent transcript. A hook warns over 8 KB.
- Model routing: use the named roles so their defaults apply (Explore/worker sonnet; orchestrator/spec-author/spec-implementer opus). Never use `subagent_type: "fork"`: it replays the parent context and ignores model overrides; a hook denies it.

## Subagents (pass down in briefs)

- **Report file: you create it, the hook fills it.** Before spawning, create one file on the shelf at `.scratch/<shelf>/<agent>-<task>-<slug>.md`. Put a line `REPORT FILE: <abs path>` in the brief. The subagent returns its full findings as its final message. The SubagentStop hook writes that message to the file. Read the file; the returned message may be truncated. A subagent may write the file itself (for example a very long structured document); the hook then leaves it alone.
- The `SubagentStop` capture hook also saves every final message to a `/tmp` scratchpad file. If the brief has no `REPORT FILE:` line, the announce hook gives you that path.
- Sole writer: one owning agent per file, split by file/module; per-agent scratch subdir; handoffs point at code on disk.
- Git: path-scoped reads (`git diff <ref> -- <paths>`, `git show <ref>:<path>`); undo by rewriting the file. Tree-level git or co-editing one deliverable needs `isolation: "worktree"`.

## Subagent hygiene

- Output cap: keep tool output under 4 KB, in the main agent and every subagent. Use Read `offset`/`limit`, pipe long output through `head`/`tail`, redirect full logs to `.scratch/` and grep them; hooks deny larger slices and opencode truncates at 4 KB.
- Hook rejections: when a hook denies a call, change the command or approach next turn. Repeating the same denied call wastes context; a second denial adds a retry warning.
- Subagents must never sleep on long polls or wait for notices or children that weren't explicitly spawned. Poll with short timeouts and report back if stalled.
- Do not add probe loops in hot generation paths.

## Gates

Run as `"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/scripts/gate.sh" [-t secs] [-s secs] .scratch/<shelf>/gate-<name>.log <cmd>`. Main thread: `run_in_background`; act on the notification — never poll `<log>.status` with `until`/`while`/`sleep` loops, and never re-orchestrate around a 180 s auto-background. Subagents: foreground (no `run_in_background`, Bash `timeout: 600000`; `gate.sh` defaults to `-t 540`, so the gate exits with a `.status` before the harness timeout — pass a larger `-t` only with a matching Bash timeout), never poll `<log>.status`, never end a turn with a gate running. Gate locks are per toolchain and target volume (one writer per worktree; separate worktrees run in parallel). Heavy Rust gates (broad tests / full sweeps, no `RK=`) also take one of `GATE_HEAVY_SLOTS` (default 2) machine-wide admission slots; scoped and frontend gates do not. A queued gate logs `waiting for another gate`, its queue position and wait time, and the status line carries `lockwait=` and `slotwait=`.

- Subagent briefs: pass the foreground rule down; a worker that backgrounds a gate ends its turn, its orchestrator stops, and the result is lost.
- Verdict: `<log>.status`. Failing tests: `<log>.failed`; with `-b <baseline>`, the new ones are in `<log>.new`. Other views: `grep` the log.
- After a fix rerun only that file/`-k`; full suite once more, at the end.
- Final sweep: one combined command (e.g. `make -k lint typecheck test`), not one background gate per target.
- Crash (non-zero, `reason=stall|timeout|crash-in-log`, collected ≠ ran): report verbatim; change config before rerunning.
