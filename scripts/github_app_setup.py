#!/usr/bin/env python3
'''Create the GitHub App that the OpenCode lease broker uses, in one command.

The App is created through GitHub's App Manifest flow: a local page POSTs the
manifest to GitHub, GitHub redirects back with a one-time code, and the code is
exchanged for the App id and private key. The credentials go into KeePassXC and
are then extracted into the stack secrets by scripts/opencode-secrets.sh.

Run it once per machine. Every later session gets short-lived, repo-scoped
installation tokens from the broker, so git and gh need no host token.
'''
from __future__ import annotations

import argparse
import base64
import getpass
import html
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

GITHUB_WEB = 'https://github.com'
GITHUB_API = 'https://api.github.com'
APP_ID_ENTRY = 'github/app-id'
APP_ENTRY = 'github/app'
PEM_ATTACHMENT = 'github-app.pem'
SECRETS_DIR = Path('docker/opencode/stack/secrets')
STACK_ENV = SECRETS_DIR / 'stack.env'
PEM_FILE = SECRETS_DIR / 'github-app.pem'
DEFAULT_DB = Path('~/.secrets.kdbx')
CALLBACK_TIMEOUT = 600
INSTALL_TIMEOUT = 900
POLL_INTERVAL = 5
TOTAL_STAGES = 4

BOLD = '\033[1m'
DIM = '\033[2m'
GREEN = '\033[32m'
YELLOW = '\033[33m'
RED = '\033[31m'
RESET = '\033[0m'


class SetupError(RuntimeError):
    '''A human-actionable failure.'''


@dataclass(frozen=True)
class AppCredentials:
    app_id: str
    pem: str
    slug: str
    html_url: str


@dataclass
class Exchange:
    '''Callback state shared between the local server and the main thread.'''
    state: str
    action_url: str = ''
    manifest: dict[str, object] = field(default_factory=dict)
    code: str = ''
    error: str = ''
    done: threading.Event = field(default_factory=threading.Event)


def colour(text: str, code: str) -> str:
    'Wrap text in ANSI styling only when stderr is a terminal.'
    if not sys.stderr.isatty():
        return text
    return f'{code}{text}{RESET}'


def say(message: str = '') -> None:
    print(message, file=sys.stderr, flush=True)


def stage(number: int, title: str) -> None:
    say()
    say(colour(f'[{number}/{TOTAL_STAGES}] {title}', BOLD))


def build_manifest(*, name: str, owner_url: str, redirect_url: str) -> dict[str, object]:
    'Build the App Manifest. Permissions must cover the lease actions.'
    return {
        'name':            name,
        'url':             owner_url,
        'redirect_url':    redirect_url,
        'public':          False,
        'default_permissions': {
            'contents':     'write',
            'issues':       'write',
            'pull_requests': 'write',
            'metadata':     'read',
        },
        'default_events': [],
    }


def new_state() -> str:
    'Return an unguessable CSRF nonce for the callback URL.'
    return secrets.token_urlsafe(24)


def check_callback(params: dict[str, list[str]], expected_state: str) -> str:
    'Return the one-time code, or raise when the callback is not ours.'
    state = (params.get('state') or [''])[0]
    code = (params.get('code') or [''])[0]
    if not state or not secrets.compare_digest(state, expected_state):
        raise SetupError('callback state did not match this run; nothing was saved')
    if not code:
        raise SetupError('GitHub did not return a code')
    return code


def render_form(manifest: dict[str, object], action_url: str) -> str:
    'Render the auto-submitting form that POSTs the manifest to GitHub.'
    payload = html.escape(json.dumps(manifest))
    action = html.escape(action_url)
    return f'''<!doctype html>
<meta charset="utf-8">
<title>OpenCode GitHub App</title>
<body>
<form id="manifest" method="post" action="{action}">
  <input type="hidden" name="manifest" value="{payload}">
  <p>Creating the App on GitHub…</p>
  <noscript><button type="submit">Continue to GitHub</button></noscript>
</form>
<script>document.getElementById('manifest').submit()</script>
</body>
'''


def make_handler(exchange: Exchange) -> type[BaseHTTPRequestHandler]:
    'Build a handler bound to one Exchange.'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def send_body(self, status: int, body: str) -> None:
            encoded = body.encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path)
            if path.path == '/':
                self.send_body(200, render_form(exchange.manifest, exchange.action_url))
                return
            if path.path != '/callback':
                self.send_body(404, '<p>Not found.</p>')
                return
            try:
                exchange.code = check_callback(urllib.parse.parse_qs(path.query), exchange.state)
            except SetupError as exc:
                exchange.error = str(exc)
            exchange.done.set()
            self.send_body(200, '<p>Done. Return to the terminal.</p>')

    return Handler


def api_request(
    url: str,
    *,
    method: str = 'GET',
    token: str = '',
    payload: dict[str, object] | None = None,
) -> object:
    'Call the GitHub API and return decoded JSON.'
    body = None if payload is None else json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header('Accept', 'application/vnd.github+json')
    request.add_header('User-Agent', 'opencode-github-app-setup')
    request.add_header('X-GitHub-Api-Version', '2022-11-28')
    if token:
        request.add_header('Authorization', f'Bearer {token}')
    if body is not None:
        request.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:300]
        raise SetupError(f'GitHub API {method} {url} failed: {exc.code} {detail}') from exc
    except urllib.error.URLError as exc:
        raise SetupError(f'cannot reach {url}: {exc.reason}') from exc
    if not raw:
        return {}
    return json.loads(raw)


def parse_conversion(payload: object) -> AppCredentials:
    'Validate the manifest-conversion response.'
    if not isinstance(payload, dict):
        raise SetupError('GitHub returned an unexpected manifest conversion payload')
    app_id = payload.get('id')
    pem = payload.get('pem')
    slug = payload.get('slug')
    html_url = payload.get('html_url')
    if not isinstance(app_id, int) or isinstance(app_id, bool):
        raise SetupError('GitHub did not return an App id')
    if not isinstance(pem, str) or 'PRIVATE KEY' not in pem:
        raise SetupError('GitHub did not return an App private key')
    return AppCredentials(
        app_id      = str(app_id),
        pem         = pem,
        slug        = slug if isinstance(slug, str) else '',
        html_url    = html_url if isinstance(html_url, str) else '',
    )


def b64url(raw: bytes) -> str:
    'Encode bytes as unpadded base64url.'
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def app_jwt(app_id: str, pem_path: Path, *, now: int | None = None) -> str:
    'Sign a short-lived RS256 JWT with the App key using the openssl CLI.'
    issued = int(time.time()) if now is None else now
    header = b64url(json.dumps({'alg': 'RS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
    claims = b64url(
        json.dumps(
            {'iat': issued - 60, 'exp': issued + 540, 'iss': app_id},
            separators=(',', ':'),
        ).encode()
    )
    signing_input = f'{header}.{claims}'.encode('utf-8')
    with tempfile.NamedTemporaryFile() as unsigned:
        unsigned.write(signing_input)
        unsigned.flush()
        result = subprocess.run(
            ['openssl', 'dgst', '-sha256', '-sign', str(pem_path), unsigned.name],
            capture_output=True,
        )
    if result.returncode != 0:
        raise SetupError(f'openssl could not sign the App JWT: {result.stderr.decode().strip()}')
    return f'{header}.{claims}.{b64url(result.stdout)}'


def installations(app_id: str, pem_path: Path, api_url: str) -> list[dict[str, object]]:
    'List the App installations, using a freshly signed JWT.'
    payload = api_request(f'{api_url}/app/installations', token=app_jwt(app_id, pem_path))
    if not isinstance(payload, list):
        raise SetupError('GitHub returned an unexpected installations payload')
    return [item for item in payload if isinstance(item, dict)]


def upsert_env(path: Path, key: str, value: str) -> None:
    'Set KEY=value in an env file, keeping every other line.'
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding='utf-8').splitlines() if path.exists() else []
    replaced = [
        f'{key}={value}' if line.startswith(f'{key}=') else line
        for line in lines
    ]
    if not any(line.startswith(f'{key}=') for line in lines):
        replaced.append(f'{key}={value}')
    path.write_text('\n'.join(replaced) + '\n', encoding='utf-8')
    path.chmod(0o600)


def write_secret(path: Path, text: str) -> None:
    'Write a secret file, owner-only.'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text(text, encoding='utf-8')
    path.chmod(0o600)


class KeePass:
    'Non-interactive wrapper around keepassxc-cli.'

    def __init__(self, cli: str, password: str) -> None:
        self.cli = cli
        self.password = password

    def run(self, *argv: str, extra_stdin: str = '', check: bool = True) -> None:
        result = subprocess.run(
            [self.cli, *argv],
            input=f'{self.password}\n{extra_stdin}',
            text=True,
            capture_output=True,
        )
        if check and result.returncode != 0:
            raise SetupError(
                f'keepassxc-cli {argv[0]} failed: {result.stderr.strip() or result.returncode}'
            )


def store_in_keepass(kp: KeePass, db: Path, credentials: AppCredentials, pem_path: Path) -> None:
    'Replace the App entries in the github group of the database.'
    kp.run('mkdir', '-q', str(db), 'github', check=False)
    kp.run('rm', '-q', str(db), APP_ID_ENTRY, check=False)
    kp.run('rm', '-q', str(db), APP_ENTRY, check=False)
    kp.run(
        'add', '-q', '-p', str(db), APP_ID_ENTRY,
        extra_stdin=f'{credentials.app_id}\n{credentials.app_id}\n',
    )
    kp.run('add', '-q', '-g', str(db), APP_ENTRY)
    kp.run('attachment-import', '-q', str(db), APP_ENTRY, PEM_ATTACHMENT, str(pem_path))


def repo_root() -> Path:
    'Return the git top level, or the current directory outside git.'
    result = subprocess.run(
        ['git', 'rev-parse', '--show-toplevel'],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return Path.cwd()
    return Path(result.stdout.strip())


def remote_url(root: Path) -> str:
    'Return the origin URL of the repository, if any.'
    result = subprocess.run(
        ['git', '-C', str(root), 'config', '--get', 'remote.origin.url'],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else ''


def owner_from_url(url: str) -> str:
    'Extract the owner from a GitHub ssh or https remote URL.'
    if url.startswith('git@github.com:'):
        return url.removeprefix('git@github.com:').split('/', 1)[0]
    if url.startswith('https://github.com/'):
        return url.removeprefix('https://github.com/').split('/', 1)[0]
    return ''


def detect_owner(root: Path) -> str:
    'Prefer the origin remote owner, then the authenticated gh login.'
    owner = owner_from_url(remote_url(root))
    if owner:
        return owner
    gh = shutil.which('gh')
    if gh:
        result = subprocess.run(
            [gh, 'api', 'user', '-q', '.login'],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return ''


def create_app(
    *,
    web_url: str,
    api_url: str,
    org: str,
    name: str,
    owner: str,
    open_browser: bool,
) -> AppCredentials:
    'Run the manifest flow and exchange the code for credentials.'
    exchange = Exchange(state=new_state())
    server = HTTPServer(('127.0.0.1', 0), make_handler(exchange))
    port = server.server_address[1]
    local_url = f'http://127.0.0.1:{port}/'
    exchange.manifest = build_manifest(
        name         = name,
        owner_url    = f'{web_url}/{owner}',
        redirect_url = f'{local_url}callback',
    )
    new_app = f'{web_url}/organizations/{org}/settings/apps/new' if org else f'{web_url}/settings/apps/new'
    exchange.action_url = f'{new_app}?state={urllib.parse.quote(exchange.state)}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    say(f'Listening on {colour(local_url, DIM)}')
    say('A browser tab will open; approve the App on GitHub.')
    if not (open_browser and webbrowser.open(local_url)):
        say(f'Open this URL manually: {local_url}')
    try:
        if not exchange.done.wait(timeout=CALLBACK_TIMEOUT):
            raise SetupError('timed out waiting for the GitHub callback')
        if exchange.error:
            raise SetupError(exchange.error)
    finally:
        server.shutdown()
        server.server_close()
    payload = api_request(
        f'{api_url}/app-manifests/{urllib.parse.quote(exchange.code)}/conversions',
        method  = 'POST',
        payload = {},
    )
    return parse_conversion(payload)


def wait_for_install(
    *,
    app_id: str,
    pem_path: Path,
    api_url: str,
    timeout: int,
) -> list[dict[str, object]]:
    'Poll until the App has at least one installation.'
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = installations(app_id, pem_path, api_url)
        if found:
            return found
        say(colour('.', DIM))
        time.sleep(POLL_INTERVAL)
    return []


def keepass_password() -> str:
    'Reuse KEEPASSXC_PASSWORD, else prompt once on the terminal.'
    password = os.environ.get('KEEPASSXC_PASSWORD', '')
    if password:
        return password
    if not sys.stdin.isatty():
        raise SetupError(
            'KeePassXC needs a password: export KEEPASSXC_PASSWORD or run with --no-keepass'
        )
    return getpass.getpass('KeePassXC password: ')


def install_url_for(web_url: str, slug: str) -> str:
    'Return the install page for github.com or GitHub Enterprise Server.'
    base = web_url.rstrip('/')
    if base == GITHUB_WEB:
        return f'{base}/apps/{slug}/installations/new'
    return f'{base}/github-apps/{slug}/installations/new'


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Create and install the GitHub App used by the OpenCode lease broker.',
    )
    parser.add_argument('--org', help='create the App under this organisation')
    parser.add_argument('--name', help='App name (default: opencode-agent-<owner>)')
    parser.add_argument('--db', type=Path, help=f'KeePassXC database (default: {DEFAULT_DB})')
    parser.add_argument('--no-keepass', action='store_true', help='write the stack secrets directly')
    parser.add_argument('--web-url', default=GITHUB_WEB, help='GitHub web base URL')
    parser.add_argument('--api-url', default=GITHUB_API, help='GitHub API base URL')
    parser.add_argument('--no-browser', action='store_true', help='print URLs instead of opening them')
    parser.add_argument('--install-timeout', type=int, default=INSTALL_TIMEOUT)
    parser.add_argument('--force', action='store_true', help='replace an existing App configuration')
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    root = repo_root()
    os.chdir(root)

    stage(1, 'Checking prerequisites')
    if shutil.which('openssl') is None:
        raise SetupError('openssl is required to sign the App JWT')
    if STACK_ENV.exists() and 'GITHUB_APP_ID=' in STACK_ENV.read_text(encoding='utf-8') and not args.force:
        raise SetupError(
            f'{STACK_ENV} already has GITHUB_APP_ID; pass --force to replace it'
        )
    owner = args.org or detect_owner(root)
    if not owner:
        raise SetupError('cannot determine the GitHub owner; pass --org or set an origin remote')
    name = args.name or f'opencode-agent-{owner}'
    cli = shutil.which('keepassxc-cli')
    say(f'Owner: {owner}')
    say(f'App:   {name}')

    stage(2, 'Creating the App')
    credentials = create_app(
        web_url      = args.web_url.rstrip('/'),
        api_url      = args.api_url.rstrip('/'),
        org          = args.org,
        name         = name,
        owner        = owner,
        open_browser = not args.no_browser,
    )
    say(colour(f'Created App id {credentials.app_id}.', GREEN))

    stage(3, 'Saving credentials')
    with tempfile.TemporaryDirectory() as tmp:
        pem_path = Path(tmp) / PEM_ATTACHMENT
        write_secret(pem_path, credentials.pem)
        use_keepass = not args.no_keepass
        if use_keepass and cli is None:
            say(colour('keepassxc-cli not found; writing stack secrets instead.', YELLOW))
            use_keepass = False
        if use_keepass:
            db = (args.db or Path(os.environ.get('KEEPASSXC_DB') or DEFAULT_DB)).expanduser()
            if not db.exists():
                raise SetupError(f'no KeePassXC database at {db}; pass --db or --no-keepass')
            password = keepass_password()
            store_in_keepass(KeePass(cli, password), db, credentials, pem_path)
            say(f'Stored {APP_ID_ENTRY} and {APP_ENTRY}:{PEM_ATTACHMENT} in {db}')
            extracted = subprocess.run(
                [
                    str(root / 'scripts' / 'opencode-secrets.sh'),
                    '--source', 'keepassxc',
                    '--db', str(db),
                    '--entry', f'GITHUB_APP_ID={APP_ID_ENTRY}',
                    '--pem', f'{APP_ENTRY}:{PEM_ATTACHMENT}',
                    '--merge',
                ],
                env={**os.environ, 'KEEPASSXC_PASSWORD': password},
            )
            if extracted.returncode != 0:
                raise SetupError('opencode-secrets.sh could not extract the App credentials')
        else:
            upsert_env(STACK_ENV, 'GITHUB_APP_ID', credentials.app_id)
            write_secret(PEM_FILE, credentials.pem)
            say(f'Wrote {STACK_ENV} and {PEM_FILE}')

    stage(4, 'Installing the App on your repositories')
    install_url = install_url_for(args.web_url, credentials.slug)
    say('Install the App, then return here. Choose the repositories it may read.')
    if args.no_browser or not webbrowser.open(install_url):
        say(f'Install URL: {install_url}')
    with tempfile.TemporaryDirectory() as tmp:
        pem_for_check = Path(tmp) / PEM_ATTACHMENT
        write_secret(pem_for_check, credentials.pem)
        found = wait_for_install(
            app_id   = credentials.app_id,
            pem_path = pem_for_check,
            api_url  = args.api_url.rstrip('/'),
            timeout  = args.install_timeout,
        )
    if not found:
        say(colour('App created but not installed yet; install it and the stack will work.', YELLOW))
        return 0
    say(colour(f'Installed on {len(found)} account(s).', GREEN))

    say()
    say(colour('Done. Start the stack and launch:', BOLD))
    say('  opencode-docker --stack')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SetupError as error:
        print(f'{colour("error", RED)}: {error}', file=sys.stderr)
        raise SystemExit(1) from error
