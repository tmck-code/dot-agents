'''Tests for subagent-file-handoff.py, run as a subprocess with JSON on stdin.'''
import json
import subprocess
import sys
import uuid
from pathlib import Path

HOOK = (
    Path(__file__).resolve().parents[1]
    / 'home'
    / 'general'
    / '.claude'
    / 'hooks'
    / 'subagent-file-handoff.py'
)


def run(payload: dict) -> dict:
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def session() -> str:
    return uuid.uuid4().hex


def spawn(tool: str = 'Agent', **tool_input) -> dict:
    return {
        'tool_name': tool,
        'session_id': session(),
        'tool_input': tool_input,
    }


def output(result: dict) -> dict:
    return result.get('hookSpecificOutput', {})


def text(result: dict) -> str:
    spec = output(result)
    return spec.get('permissionDecisionReason') or spec.get('additionalContext', '')


def test_spawn_reminds_about_report_file():
    result = run(spawn(prompt='do the thing'))

    assert output(result)['permissionDecision'] == 'allow'
    assert 'REPORT FILE' in text(result)


def test_fork_spawn_is_denied():
    result = run(spawn(prompt='edit the files', subagent_type='fork'))

    assert output(result)['permissionDecision'] == 'deny'
    assert 'fork' in text(result)
    assert 'named role' in text(result)


def test_large_brief_warns_about_size():
    result = run(spawn(prompt='x' * 9000))

    assert output(result)['permissionDecision'] == 'allow'
    assert 'Brief-size reminder' in text(result)
    assert '9000 bytes' in text(result)
    assert 'point at files' in text(result)


def test_small_brief_has_no_size_warning():
    result = run(spawn(prompt='x' * 100))

    assert 'Brief-size reminder' not in text(result)


def test_send_message_reminds_once_per_session():
    sid = session()
    payload = {
        'tool_name': 'SendMessage',
        'session_id': sid,
        'tool_input': {'to': 'agent-1', 'message': 'one more thing'},
    }
    first = run(payload)
    second = run(payload)

    assert output(first)['permissionDecision'] == 'allow'
    assert 'finished agent' in text(first)
    assert second == {}
