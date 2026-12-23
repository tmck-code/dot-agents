#!/usr/bin/env python3
'''PreToolUse nudge for subagent spawns, resumes and brief size.

Fires on Agent / Task and SendMessage.

Spawn convention: BEFORE spawning, the parent creates one uniquely named file on
its scratch shelf --

    .scratch/<shelf>/<agent>-<task>-<slug>.md

-- and puts that exact path in the brief on a `REPORT FILE: <abs path>` line. The
subagent returns its findings as its final message. The SubagentStop capture hook
(subagent-report-capture.py) writes that message to the file, unless the subagent
already wrote content there. The hook also saves a copy to a scratchpad file and the
PostToolUse announce hook reports that path.

Also enforces the cost rules around that convention:
  - deny `subagent_type: "fork"` (it replays the parent context and ignores model
    overrides; named roles are cheaper and carry the right model);
  - nudge a brief over BRIEF_MAX_BYTES to point at files/reports instead of pasting
    source, diffs or the transcript;
  - on SendMessage, remind the caller not to resume a finished agent.

Unlike nudge-delegate.py, this one does NOT stay silent for subagent-originated
calls: the convention must hold at EVERY nesting level, so nested children that
spawn their own grandchildren are nudged too.
'''
import json
import sys
import tempfile
from pathlib import Path

BRIEF_MAX_BYTES = 8192


def once_marker(session_id: str, name: str) -> bool:
    '''Return True the first time this session hits `name`, else False.'''
    if not session_id:
        return True
    marker = Path(tempfile.gettempdir()) / f'{name}-{session_id}.seen'
    if marker.exists():
        return False
    try:
        marker.touch()
    except OSError:
        pass
    return True


def emit_allow(context: str) -> None:
    json.dump(
        {
            'hookSpecificOutput': {
                'hookEventName':      'PreToolUse',
                'permissionDecision': 'allow',
                'additionalContext':  context,
            }
        },
        sys.stdout,
    )


def emit_deny(reason: str) -> None:
    json.dump(
        {
            'hookSpecificOutput': {
                'hookEventName':           'PreToolUse',
                'permissionDecision':      'deny',
                'permissionDecisionReason': reason,
            }
        },
        sys.stdout,
    )


HANDOFF_NUDGE = (
    'Subagent-handoff reminder: YOU create the report file before spawning. '
    'Pick a unique path on the scratch shelf, '
    '`.scratch/<shelf>/<agent>-<task>-<slug>.md`, create it, and put that exact '
    'path in the brief on a line `REPORT FILE: <abs path>`. The subagent returns its '
    'full findings as its FINAL MESSAGE; the SubagentStop hook writes that message '
    'to the file (unless the subagent already wrote content there). Do not ask it '
    'to invent a report filename. Read the file you created '
    'rather than acting on the returned message: the notification '
    'channel truncates long returns and drops some entirely. Pass the same '
    'convention down to any children it spawns. '
    'Sole-writer reminder: if this agent EDITS files, tell it that it is the only '
    'writer of the files in its brief and MUST NOT fork a child that edits those '
    'same files — a nested same-file fork is the classic silent lost-update race. '
    'Parallel children write to SEPARATE files (or their own git worktree) and the '
    'parent integrates; scope throwaway scratch to a per-agent subdir, never a '
    'shared flat namespace.'
)

RESUME_NUDGE = (
    'SendMessage reminder: reuse a live worker only, for a small correction on the '
    'same ownership. Never resume a finished agent — each resume reloads its whole '
    'context. Start a new agent whose brief points at the previous report file and '
    'the files on disk.'
)


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0  # never block on a parse hiccup

    tool_name = data.get('tool_name', '')
    session_id = data.get('session_id', '')

    if tool_name == 'SendMessage':
        if once_marker(session_id, 'subagent-resume'):
            emit_allow(RESUME_NUDGE)
        return 0

    if tool_name not in ('Agent', 'Task'):
        return 0

    tool_input = data.get('tool_input') or {}
    subagent_type = str(
        tool_input.get('subagent_type') or tool_input.get('subagentType') or '',
    )
    if subagent_type == 'fork':
        emit_deny(
            'Blocked by subagent policy: subagent_type "fork" replays the parent '
            'context and ignores model overrides. Use a named role (Explore, worker, '
            'orchestrator, spec-author, spec-implementer) with a small brief.',
        )
        return 0

    notes = []
    prompt = str(tool_input.get('prompt') or '')
    prompt_bytes = len(prompt.encode('utf-8'))
    if prompt_bytes > BRIEF_MAX_BYTES:
        notes.append(
            f'Brief-size reminder: this brief is {prompt_bytes} bytes '
            f'(>{BRIEF_MAX_BYTES} bytes). Keep it a map: point at files, report '
            'files and path:line addresses instead of pasting source, diffs or '
            'the transcript.',
        )
    if once_marker(session_id, 'subagent-handoff'):
        notes.append(HANDOFF_NUDGE)
    if notes:
        emit_allow(' '.join(notes))
    return 0


if __name__ == '__main__':
    sys.exit(main())
