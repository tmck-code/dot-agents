'''Tests for home/general/.claude/hooks/tmux-window-name.py.'''
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / 'home/general/.claude/hooks/tmux-window-name.py'


@pytest.fixture
def env(tmp_path):
    '''Environment with a private config dir and a fake `tmux` that logs its arguments.'''
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    fake_tmux = bin_dir / 'tmux'
    fake_tmux.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/tmux.log"\n')
    fake_tmux.chmod(0o755)
    return {
        'PATH': f'{bin_dir}:{os.environ["PATH"]}',
        'CLAUDE_CONFIG_DIR': str(tmp_path / 'config'),
        'TMUX': '/tmp/tmux-1000/default,1,0',
        'TMUX_PANE': '%7',
    }


def run(mode, env, session_id='abc-123'):
    result = subprocess.run(
        [sys.executable, str(HOOK), mode],
        input=json.dumps({'session_id': session_id}),
        capture_output=True, text=True, env=env, check=False,
    )
    assert result.returncode == 0
    return result.stdout


def test_first_prompt_asks_for_rename_of_this_pane(env):
    context = json.loads(run('prompt', env))['hookSpecificOutput']['additionalContext']

    assert 'tmux rename-window -t %7 <name>' in context


def test_second_prompt_is_silent(env):
    run('prompt', env)

    assert run('prompt', env) == ''


def test_other_session_gets_its_own_request(env):
    run('prompt', env)

    assert run('prompt', env, session_id='other') != ''


def test_silent_outside_tmux(env):
    del env['TMUX'], env['TMUX_PANE']

    assert run('prompt', env) == ''


def test_end_restores_automatic_rename_and_allows_a_new_request(env, tmp_path):
    run('prompt', env)

    run('end', env)

    assert (tmp_path / 'tmux.log').read_text().strip() == 'set-option -wu -t %7 automatic-rename'
    assert run('prompt', env) != ''


def test_end_without_a_named_window_does_nothing(env, tmp_path):
    run('end', env)

    assert not (tmp_path / 'tmux.log').exists()


def test_invalid_payload_exits_zero(env):
    result = subprocess.run(
        [sys.executable, str(HOOK), 'prompt'],
        input='not json', capture_output=True, text=True, env=env, check=False,
    )

    assert result.returncode == 0
    assert result.stdout == ''
