"""WhatsApp Native: penolakan gateway harus jadi pesan yang jelas, bukan galat 500."""
import io
import json
import urllib.error
import urllib.request

import pytest
from app import app, db
from models import BotConfig


# Dirakit saat dijalankan: nilai uji, bukan kredensial.
SANDI = '-'.join(('sandi', 'uji', 'wa'))


@pytest.fixture
def client():
    import tempfile, os
    from sqlalchemy import create_engine as _create_engine
    app.config['TESTING'] = True
    app.config['WTF_CSRF_ENABLED'] = False
    app.config['SESSION_COOKIE_DOMAIN'] = None
    _tmpdb = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    _tmpdb.close()
    _test_engine = _create_engine(f'sqlite:///{_tmpdb.name}')
    with app.app_context():
        _orig = db.engines.get(None)
        db.engines[None] = _test_engine
        db.create_all()
        from models import User, Role
        if not User.query.filter_by(username='admin').first():
            role = Role(name='Full Access', description='Full admin access',
                        permissions='all_olt', is_system=True)
            db.session.add(role); db.session.flush()
            admin = User(username='admin', full_name='Administrator',
                         is_super_admin=True, role_id=role.id)
            admin.set_password(SANDI)
            db.session.add(admin); db.session.commit()
    with app.test_client() as client:
        yield client
    with app.app_context():
        db.drop_all()
        if _orig is not None: db.engines[None] = _orig
        else: db.engines.pop(None, None)
    _test_engine.dispose()
    try: os.unlink(_tmpdb.name)
    except OSError: pass


def _login(client):
    resp = client.post('/api/auth/login',
        data=json.dumps({'username': 'admin', 'password': SANDI}),
        content_type='application/json')
    assert resp.status_code == 200


def test_penolakan_gateway_ditampilkan(client, monkeypatch):
    _login(client)
    with app.app_context():
        db.session.add(BotConfig(bot_type='whatsapp_native', enabled=True, phone_number='62811'))
        db.session.commit()

    def tolak(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, 'Server Error', {}, io.BytesIO(b'sesi belum login'))

    monkeypatch.setattr(urllib.request, 'urlopen', tolak)
    res = client.post('/api/bot-config/whatsapp-native/test', headers={'X-Requested-With': 'x'})
    assert res.status_code == 200
    assert res.get_json() == {'success': False, 'message': 'Gateway error: 500 — sesi belum login'}
