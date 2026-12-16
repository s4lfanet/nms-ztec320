"""Phase 15 — supervisor proses Native ACS: pengaturan, environment, biner, siklus hidup."""
import hashlib
import io
import os
import re
import shutil
import socket
import sys
import time
import urllib.error

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_supervisor as sup  # noqa: E402
from app import app, db  # noqa: E402
from models import SystemConfig  # noqa: E402
from test_acs_mapping import H, GUEST_PW, client, login  # noqa: E402,F401

CUR = {'acs_cwmp_port': 7547, 'acs_internal_port': 7549, 'acs_cwmp_username': '', 'has_cwmp_password': False,
       'acs_cr_username': '', 'has_cr_password': False}
PW = '-'.join(['nilai', 'uji', 'acs'])


def test_validate_rules():
    ch, err = sup.validate({'enabled': True, 'cwmp_port': 7547, 'internal_port': 7549, 'enrolment': 'known_only',
                            'cwmp_username': 'cpe', 'cwmp_password': PW, 'cr_allow_cidrs': '10.0.0.0/8 100.64.0.1/10'},
                           CUR)
    assert not err
    assert ch['acs_enabled'] == '1' and ch['acs_cwmp_password_enc'] == PW
    assert ch['acs_cr_allow_cidrs'] == '10.0.0.0/8,100.64.0.0/10'
    for bad in [{'cwmp_port': 5000}, {'cwmp_port': 7549}, {'cwmp_bind_ip': 'x'}, {'enrolment': 'semua'},
                {'cr_allow_cidrs': '10.0.0.0/33'}, {'cwmp_username': 'cpe'}, {'cwmp_password': PW},
                {'cwmp_username': 'a b', 'cwmp_password': PW}, {'cwmp_username': 'u', 'cwmp_password': 'pendek'},
                {'informs_per_min': -1}]:
        assert sup.validate(bad, CUR)[1], bad
    # Kata sandi lama dipertahankan bila field kosong; clear_* menghapus keduanya.
    cur = dict(CUR, acs_cwmp_username='cpe', has_cwmp_password=True)
    assert sup.validate({'cwmp_username': 'cpe2'}, cur) == ({'acs_cwmp_username': 'cpe2'}, [])
    ch, err = sup.validate({'clear_cwmp': True}, cur)
    assert not err and ch == {'acs_cwmp_username': '', 'acs_cwmp_password_enc': ''}


def test_build_env_and_database_url(tmp_path):
    cfg = {'acs_internal_port': 7549, 'acs_cwmp_bind_ip': '0.0.0.0', 'acs_cwmp_port': 7547, 'acs_enrolment': 'open',
           'acs_informs_per_min': 20, 'acs_cwmp_username': 'cpe', 'acs_cwmp_password': PW,
           'acs_cr_username': 'cr', 'acs_cr_password': '', 'acs_cr_allow_cidrs': '10.0.0.0/8'}
    env = sup.build_env(cfg, 'sqlite:////x/nms.db', 't' * 48, base_env={'PATH': '/bin', 'SECRET_KEY': 'k', 'AWS_X': 'y'})
    assert env['ACS_CWMP_BIND'] == '0.0.0.0:7547' and env['ACS_INTERNAL_BIND'] == '127.0.0.1:7549'
    assert env['ACS_CWMP_PASSWORD'] == PW and env['CREDENTIAL_ENCRYPTION_KEY'] == 'k'
    assert 'ACS_CR_USERNAME' not in env, 'CR hanya bila username+password'
    assert 'AWS_X' not in env, 'environment NMS tidak diwariskan seluruhnya'
    cfg['acs_cwmp_bind_ip'] = '::'
    assert sup.build_env(cfg, 'x', 't', base_env={})['ACS_CWMP_BIND'] == '[::]:7547'
    assert sup.build_env(cfg, 'x', 't', base_env={})['CREDENTIAL_ENCRYPTION_KEY'] == 'fallback-dev-key'
    assert sup.database_url(f'sqlite:///{tmp_path}/a.db') == f'sqlite:///{tmp_path}/a.db'
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        assert sup.database_url('sqlite:///rel.db') == f'sqlite:///{tmp_path}/rel.db'
    finally:
        os.chdir(cwd)
    assert sup.database_url('postgresql+psycopg2://u:p@h/db') == 'postgresql://u:p@h/db'


def _exe(path):
    path.write_text('#!/bin/sh\n')
    path.chmod(0o755)
    return str(path)


def test_resolve_binary_order(tmp_path, monkeypatch):
    monkeypatch.delenv('ACS_BINARY', raising=False)
    monkeypatch.setattr(sup, 'REPO_ROOT', str(tmp_path / 'repo'))
    monkeypatch.setattr(sup, '_bundled_candidates', lambda: [str(tmp_path / 'bundle' / 'salfanet-acs')])
    bins = tmp_path / 'bins'
    bins.mkdir()
    assert sup.resolve_binary(str(bins), 'abcdefabcdef') == (None, 'biner belum tersedia')
    old = _exe(bins / 'salfanet-acs-111111111111')
    assert sup.resolve_binary(str(bins), 'abcdefabcdef') == (old, 'previous')
    rel = _exe(bins / 'salfanet-acs-abcdefabcdef')
    assert sup.resolve_binary(str(bins), 'abcdefabcdef') == (rel, 'release')
    (tmp_path / 'repo' / 'acs' / 'target' / 'release').mkdir(parents=True)
    dev = _exe(tmp_path / 'repo' / 'acs' / 'target' / 'release' / 'salfanet-acs')
    assert sup.resolve_binary(str(bins), 'abcdefabcdef') == (dev, 'local-build')
    (tmp_path / 'bundle').mkdir()
    b = _exe(tmp_path / 'bundle' / 'salfanet-acs')
    assert sup.resolve_binary(str(bins), 'abcdefabcdef') == (b, 'bundled')
    monkeypatch.setenv('ACS_BINARY', str(tmp_path / 'tidak-ada'))
    assert sup.resolve_binary(str(bins), None)[0] is None


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_download_verifies_sha256(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, 'platform_supported', lambda: True)
    blob = b'\x7fELF' + os.urandom(64)
    files = {'sha': hashlib.sha256(blob).hexdigest() + '  salfanet-acs-linux-x86_64\n', 'bin': blob}
    seen = []

    def opener(url, timeout):
        seen.append(url)
        if url.endswith('.sha256'):
            return _Resp(files['sha'].encode())
        return _Resp(files['bin'])
    p = sup.download(str(tmp_path), 'abcdefabcdef', opener=opener)
    assert open(p, 'rb').read() == blob and os.access(p, os.X_OK)
    assert seen[0] == ('https://github.com/s4lfanet/nms-ztec320/releases/download/acs-abcdefabcdef/'
                       'salfanet-acs-linux-x86_64.sha256')
    files['bin'] = blob + b'x'
    with pytest.raises(RuntimeError, match='SHA-256'):
        sup.download(str(tmp_path), '123456123456', opener=opener)
    assert not any(f.startswith('salfanet-acs-123456') for f in os.listdir(tmp_path))

    def missing(url, timeout):
        raise urllib.error.HTTPError(url, 404, 'nf', {}, None)
    with pytest.raises(RuntimeError, match='belum tersedia'):
        sup.download(str(tmp_path), 'abcabcabcabc', opener=missing)
    with pytest.raises(RuntimeError, match='tidak valid'):
        sup.download(str(tmp_path), '../../etc', opener=opener)
    monkeypatch.setattr(sup, 'platform_supported', lambda: False)
    with pytest.raises(RuntimeError, match='cargo build'):
        sup.download(str(tmp_path), 'abcdefabcdef', opener=opener)


def test_service_endpoints_hide_secrets_and_require_super_admin(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    login(client)
    r = client.put('/api/acs/service', json={'enabled': False, 'cwmp_username': 'cpe', 'cwmp_password': PW,
                                             'enrolment': 'known_only'}, headers=H)
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and PW not in body
    d = r.get_json()
    assert d['settings']['has_cwmp_password'] and d['settings']['enrolment'] == 'known_only'
    with app.app_context():
        raw = SystemConfig.query.filter_by(key='acs_cwmp_password_enc').first().value
        assert raw and PW not in raw, 'tersimpan terenkripsi'
        from models import ActionLog
        assert all(PW not in (a.detail or '') for a in ActionLog.query.all())
    assert client.put('/api/acs/service', json={'cwmp_port': 5000}, headers=H).status_code == 400
    login(client, 'tamu', GUEST_PW)
    assert client.get('/api/acs/service').status_code == 403


def test_client_uses_supervisor_config_when_env_empty(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    with app.app_context():
        assert not acs_client.configured()
        sup.save({'acs_enabled': '1', 'acs_internal_port': '27999'})
        tok = sup.internal_token()
        assert acs_client._conn() == ('http://127.0.0.1:27999', tok)
    monkeypatch.setenv('ACS_INTERNAL_TOKEN', 'x' * 30)
    assert sup.external_mode()


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


BIN = os.path.join(sup.REPO_ROOT, 'acs', 'target', 'release', 'salfanet-acs')


@pytest.mark.skipif(not os.access(BIN, os.X_OK), reason='biner ACS release belum dibangun (cargo build --release)')
def test_supervisor_lifecycle_with_real_binary(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    monkeypatch.delenv('ACS_BINARY', raising=False)
    s = sup.Supervisor()
    cw, ip = _free_port(), _free_port()
    with app.app_context():
        url = 'sqlite:///' + db.engines[None].url.database
        monkeypatch.setattr(sup, 'database_url', lambda uri: url)
        sup.save({'acs_enabled': '1', 'acs_cwmp_bind_ip': '127.0.0.1', 'acs_cwmp_port': str(cw),
                  'acs_internal_port': str(ip)})
        try:
            for _ in range(60):
                s.tick(app)
                if s.state == 'running':
                    break
                time.sleep(0.25)
            st = s.status()
            assert st['state'] == 'running', st
            assert st['binary']['source'] == 'local-build'
            assert acs_client.status()['database'] == 'ok'
            pid = st['pid']
            # Konfigurasi berubah → proses dimulai ulang dengan nilai baru.
            sup.save({'acs_enrolment': 'known_only'})
            for _ in range(60):
                s.tick(app)
                if s.status()['pid'] not in (None, pid) and s.state == 'running':
                    break
                time.sleep(0.25)
            assert s.status()['pid'] != pid
            assert acs_client.enrolment()['policy'] == 'known_only'
            # Proses mati sendiri → dicatat, dijalankan lagi setelah jeda.
            s.proc.kill()
            s.proc.wait()
            s.tick(app)
            assert s.state == 'crashed' and s.status()['restarts'] == 1
            # Nonaktif → berhenti.
            sup.save({'acs_enabled': '0'})
            s.tick(app)
            assert s.state == 'disabled' and s.proc is None
            assert any('pool database disiapkan' in line or 'CWMP' in line for line in s.status()['log_tail'])
        finally:
            s.shutdown()


# ── versi folder dari git: PATH layanan systemd hanya berisi venv ────────────

def _git_repo(tmp_path):
    import subprocess as sp
    git = shutil.which('git')
    if not git:
        pytest.skip('git tidak terpasang')
    repo = tmp_path / 'repo'
    (repo / 'acs').mkdir(parents=True)
    (repo / 'acs' / 'a.txt').write_text('x')
    for cmd in (['init', '-q'], ['add', '.'], ['-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'x']):
        sp.run([git, *cmd], cwd=repo, check=True, capture_output=True)
    want = sp.run([git, 'rev-parse', 'HEAD:acs'], cwd=repo, capture_output=True, text=True).stdout.strip()[:12]
    return repo, git, want


def test_git_tree_works_when_git_is_not_on_service_path(tmp_path, monkeypatch):
    """Insiden VPS: unit systemd memberi PATH=<venv>/bin saja → `git` tidak ketemu → acs_tree() None →
    biner tidak pernah diunduh, tanpa error. Lokasi git umum kini ikut dicari."""
    repo, git, want = _git_repo(tmp_path)
    empty = tmp_path / 'venv-bin'
    empty.mkdir()
    monkeypatch.setenv('PATH', str(empty))                       # persis PATH layanan: tanpa git
    monkeypatch.setattr(sup, '_EXTRA_PATHS', [])
    assert sup.git_tree('acs', str(repo)) is None                # gejala lama
    assert sup.acs_tree(str(repo)) is None
    monkeypatch.setattr(sup, '_EXTRA_PATHS', [os.path.dirname(git)])
    assert sup.git_tree('acs', str(repo)) == want and len(want) == 12      # setelah perbaikan
    assert sup.acs_tree(str(repo)) == want
    assert sup.git_tree('tidak-ada', str(repo)) is None          # folder tak ada di repo
    assert sup.git_tree('acs', str(tmp_path)) is None            # bukan repo git


def test_flowparse_tree_shares_the_same_path_fix(tmp_path, monkeypatch):
    import flow_rust
    repo, git, _ = _git_repo(tmp_path)
    (repo / 'flowparse').mkdir()
    (repo / 'flowparse' / 'b.txt').write_text('y')
    import subprocess as sp
    sp.run([git, 'add', '.'], cwd=repo, check=True, capture_output=True)
    sp.run([git, '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'f'], cwd=repo, check=True,
           capture_output=True)
    empty = tmp_path / 'venv-bin'
    empty.mkdir()
    monkeypatch.setenv('PATH', str(empty))
    monkeypatch.setattr(sup, '_EXTRA_PATHS', [os.path.dirname(git)])
    assert re.fullmatch(r'[0-9a-f]{12}', flow_rust.flowparse_tree(str(repo)) or '')


def test_status_explains_missing_git_instead_of_generic_no_binary(client, monkeypatch):
    """Tanpa tree tidak ada tag rilis → pesan harus menyebut penyebabnya, bukan 'biner belum tersedia'."""
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    monkeypatch.delenv('ACS_BINARY', raising=False)
    monkeypatch.setattr(sup, 'acs_tree', lambda root=None: None)
    monkeypatch.setattr(sup, 'resolve_binary', lambda bin_dir, tree: (None, 'biner belum tersedia'))
    s = sup.Supervisor()
    with app.app_context():
        sup.save({'acs_enabled': '1'})
        s.tick(app)
    assert s.state == 'no_binary'
    assert 'git' in s.message and 'acs/' in s.message and s.message != 'biner belum tersedia'


def test_status_shows_download_error_when_tree_is_known(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    monkeypatch.delenv('ACS_BINARY', raising=False)
    monkeypatch.setattr(sup, 'acs_tree', lambda root=None: 'abcdefabcdef')
    monkeypatch.setattr(sup, 'resolve_binary', lambda bin_dir, tree: (None, 'biner belum tersedia'))

    def boom(*a, **k):
        raise RuntimeError('rilis acs-abcdefabcdef belum tersedia (CI mungkin masih membangun)')
    monkeypatch.setattr(sup, 'download', boom)
    s = sup.Supervisor()
    with app.app_context():
        sup.save({'acs_enabled': '1'})
        s.tick(app)
    assert s.state == 'no_binary' and 'CI mungkin masih membangun' in s.message


def test_build_env_cr_policy_without_global_credentials():
    cfg = dict(acs_internal_port=7549, acs_cwmp_bind_ip='', acs_cwmp_port=7547, acs_enrolment='open',
               acs_informs_per_min=20, acs_cr_username='', acs_cr_password='', acs_cr_allow_cidrs='10.0.0.0/8')
    env = sup.build_env(cfg, "sqlite:////tmp/x.db", "tok", base_env={})
    assert 'ACS_CR_USERNAME' not in env and 'ACS_CR_PASSWORD' not in env
    assert env['ACS_CR_ALLOW_CIDRS'] == '10.0.0.0/8'
