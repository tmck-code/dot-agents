'''Tests for scripts/github_app_setup.py.'''
import importlib.util
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from threading import Thread
from urllib.request import urlopen

import pytest


def load_setup_module():
    path = Path(__file__).resolve().parents[1] / 'scripts' / 'github_app_setup.py'
    spec = importlib.util.spec_from_file_location('github_app_setup', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


setup = load_setup_module()


def test_manifest_grants_the_write_permissions_leases_request():
    manifest = setup.build_manifest(
        name         = 'demo',
        owner_url    = 'https://github.com/acme',
        redirect_url = 'http://127.0.0.1:9999/callback',
    )

    permissions = manifest['default_permissions']

    assert permissions['contents'] == 'write'
    assert permissions['pull_requests'] == 'write'
    assert manifest['public'] is False
    assert manifest['redirect_url'].startswith('http://127.0.0.1:')


def test_callback_rejects_a_mismatched_state():
    params = {'state': ['other'], 'code': ['abc']}

    with pytest.raises(setup.SetupError):
        setup.check_callback(params, 'expected')


def test_callback_returns_the_code_for_the_expected_state():
    params = {'state': ['expected'], 'code': ['abc']}

    assert setup.check_callback(params, 'expected') == 'abc'


def test_form_escapes_the_manifest_payload():
    form = setup.render_form({'name': 'a"b<script>'}, 'https://github.com/settings/apps/new')

    assert '&lt;script&gt;' in form
    assert 'a"b' not in form
    assert 'action="https://github.com/settings/apps/new"' in form


def test_upsert_env_replaces_the_value_and_is_owner_only(tmp_path):
    env = tmp_path / 'stack.env'
    env.write_text('LITELLM_MODELS=x\nGITHUB_APP_ID=1\n')
    env.chmod(0o644)

    setup.upsert_env(env, 'GITHUB_APP_ID', '2')

    assert env.read_text() == 'LITELLM_MODELS=x\nGITHUB_APP_ID=2\n'
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_upsert_env_appends_a_missing_key(tmp_path):
    env = tmp_path / 'stack.env'
    env.write_text('LITELLM_MODELS=x\n')

    setup.upsert_env(env, 'GITHUB_APP_ID', '2')

    assert env.read_text() == 'LITELLM_MODELS=x\nGITHUB_APP_ID=2\n'


def test_write_secret_is_owner_only(tmp_path):
    secret = tmp_path / 'secrets' / 'github-app.pem'

    setup.write_secret(secret, 'pem')

    assert secret.read_text() == 'pem'
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert stat.S_IMODE(secret.parent.stat().st_mode) == 0o700


def test_b64url_has_no_padding():
    encoded = setup.b64url(b'\x00\xff\xfe')

    assert '=' not in encoded
    assert '+' not in encoded
    assert '/' not in encoded


def test_parse_conversion_rejects_a_payload_without_a_private_key():
    with pytest.raises(setup.SetupError):
        setup.parse_conversion({'id': 1, 'pem': 'not a key'})


def test_owner_from_url_handles_ssh_and_https_remotes():
    assert setup.owner_from_url('git@github.com:acme/widgets.git') == 'acme'
    assert setup.owner_from_url('https://github.com/acme/widgets.git') == 'acme'
    assert setup.owner_from_url('https://gitlab.com/acme/widgets.git') == ''


def test_install_url_uses_the_github_apps_path_on_enterprise():
    assert setup.install_url_for('https://github.com', 'demo') == 'https://github.com/apps/demo/installations/new'
    assert setup.install_url_for('https://git.acme.test', 'demo') == 'https://git.acme.test/github-apps/demo/installations/new'


def test_local_server_serves_the_form_and_captures_the_callback_code():
    exchange = setup.Exchange(state='s3cret')
    exchange.manifest = setup.build_manifest(
        name         = 'demo',
        owner_url    = 'https://github.com/acme',
        redirect_url = 'http://127.0.0.1/callback',
    )
    exchange.action_url = 'https://github.com/settings/apps/new?state=s3cret'
    server = setup.HTTPServer(('127.0.0.1', 0), setup.make_handler(exchange))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urlopen(f'http://127.0.0.1:{port}/') as response:
            page = response.read().decode()
        with urlopen(f'http://127.0.0.1:{port}/callback?state=s3cret&code=abc') as response:
            response.read()
    finally:
        server.shutdown()
        server.server_close()

    assert 'name="manifest"' in page
    assert exchange.code == 'abc'


@pytest.mark.skipif(shutil.which('keepassxc-cli') is None, reason='keepassxc-cli is not installed')
def test_store_in_keepass_round_trips_the_app_id_and_pem(tmp_path):
    db = tmp_path / 'vault.kdbx'
    password = 'test-password'
    pem = tmp_path / 'app.pem'
    pem.write_text('-----BEGIN RSA PRIVATE KEY-----\nbody\n-----END RSA PRIVATE KEY-----\n')
    credentials = setup.AppCredentials(
        app_id   = '123456',
        pem      = pem.read_text(),
        slug     = 'demo',
        html_url = 'https://github.com/apps/demo',
    )
    subprocess.run(
        ['keepassxc-cli', 'db-create', '--set-password', str(db)],
        input=f'{password}\n{password}\n',
        text=True,
        check=True,
        capture_output=True,
    )

    setup.store_in_keepass(setup.KeePass('keepassxc-cli', password), db, credentials, pem)

    stored_id = subprocess.run(
        ['keepassxc-cli', 'show', '-q', '-a', 'password', str(db), setup.APP_ID_ENTRY],
        input=f'{password}\n',
        text=True,
        check=True,
        capture_output=True,
    )
    exported = tmp_path / 'exported.pem'
    subprocess.run(
        ['keepassxc-cli', 'attachment-export', '-q', str(db), setup.APP_ENTRY, setup.PEM_ATTACHMENT, str(exported)],
        input=f'{password}\n',
        text=True,
        check=True,
        capture_output=True,
    )

    assert stored_id.stdout.strip() == '123456'
    assert exported.read_text() == pem.read_text()
