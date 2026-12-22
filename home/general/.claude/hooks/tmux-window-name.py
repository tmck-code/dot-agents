#!/usr/bin/env python3
'''Name the tmux window after the subject of the Claude Code session.

Modes (argv[1]):
  prompt  UserPromptSubmit. On the first prompt of a session that runs inside
          tmux, add context asking Claude to run `tmux rename-window` with a
          name of 1 or 2 short words. Later prompts add nothing.
  end     SessionEnd. Remove the window's automatic-rename override, so tmux
          names the window by its own rule again.

State: one file per session at $CLAUDE_CONFIG_DIR/hooks/state/tmux-window-<session_id>.
It holds the tmux pane id. `end` acts only when that file exists, so a window
the user named by hand is left alone.

Silent outside tmux. Never blocks a prompt: every failure exits 0.
'''
import json
import os
import re
import subprocess
import sys
from pathlib import Path

MAX_NAME_CHARS = 16


def state_file(session_id: str) -> Path:
    config_dir = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
    safe_id = re.sub(r'[^A-Za-z0-9_-]', '_', session_id)
    return config_dir / 'hooks' / 'state' / f'tmux-window-{safe_id}'


def on_prompt(session_id: str) -> None:
    pane = os.environ.get('TMUX_PANE', '')
    if not os.environ.get('TMUX') or not re.fullmatch(r'%\d+', pane):
        return
    marker = state_file(session_id)
    if marker.exists():
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(pane)

    context = (
        f'This session runs in tmux pane {pane}. Name its tmux window after the '
        f'session subject: run `tmux rename-window -t {pane} <name>` once, in the '
        'same message as your first tool calls. If the subject is not clear yet, '
        'run it as soon as it is. <name> is 1 or 2 short lowercase words, joined '
        f'by a hyphen, at most {MAX_NAME_CHARS} characters (examples: `rm-guard`, '
        '`sc-9161`, `cost-audit`). Do not mention the rename to the user.'
    )
    print(json.dumps({
        'hookSpecificOutput': {
            'hookEventName': 'UserPromptSubmit',
            'additionalContext': context,
        },
    }))


def on_end(session_id: str) -> None:
    marker = state_file(session_id)
    try:
        pane = marker.read_text().strip()
    except OSError:
        return
    marker.unlink(missing_ok=True)
    if not re.fullmatch(r'%\d+', pane):
        return
    subprocess.run(
        ['tmux', 'set-option', '-wu', '-t', pane, 'automatic-rename'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
    )


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    try:
        session_id = json.load(sys.stdin).get('session_id', '')
    except (json.JSONDecodeError, ValueError, AttributeError):
        return
    if not session_id:
        return
    if mode == 'prompt':
        on_prompt(session_id)
    elif mode == 'end':
        on_end(session_id)


if __name__ == '__main__':
    try:
        main()
    except Exception:  # a naming hook must never fail a prompt
        pass
    sys.exit(0)
