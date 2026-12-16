"""AI agent NMS: konfigurasi, whitelist pengirim, loop tool Claude/OpenAI, endpoint."""
import io
import json
import os
import secrets
import tempfile

import pytest
from sqlalchemy import create_engine

from app import app, db
from models import User, Role, OLT, ONU
import ai_agent

H = {'X-Requested-With': 'XMLHttpRequest'}
PW = 'Pw-' + secrets.token_urlsafe(10)
FAKE_KEY = 'k-' + secrets.token_hex(8)


@pytest.fixture
def client(monkeypatch):
    app.config['TESTING'] = True
    app.config['SESSION_COOKIE_SECURE'] = False
    monkeypatch.setenv('INTERNAL_API_KEY', FAKE_KEY)
    # tahap 1 tes koneksi (daftar model) dilewati secara default: endpoint 404
    monkeypatch.setattr(ai_agent.httpx, 'get', lambda *a, **k: _Resp({}, 404))
    tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    tmp.close()
    eng = create_engine(f'sqlite:///{tmp.name}')
    with app.app_context():
        orig = db.engines.get(None)
        db.engines[None] = eng
        db.create_all()
        basic = Role(name='Basic', description='x', permissions='add_onu')
        db.session.add(basic)
        db.session.flush()
        boss = User(username='boss', full_name='boss', is_super_admin=True, phone='081200000001')
        tech = User(username='tech', full_name='tech', role_id=basic.id, phone='081200000002')
        for u in (boss, tech):
            u.set_password(PW)
            db.session.add(u)
        olt = OLT(name='C320-A', ip_address='10.9.9.9', total_onu=2, online_onu=1, los_onu=1)
        db.session.add(olt)
        db.session.flush()
        db.session.add_all([
            ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=1, name='budi@rw01', pppoe='budi@rw01',
                serial_number='ZTEG00000001', status='online', rx_power=-21.5),
            ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=2, name='ani@rw02',
                serial_number='ZTEG00000002', status='los'),
        ])
        db.session.commit()
    with app.test_client() as c:
        yield c
    with app.app_context():
        db.drop_all()
        if orig is not None:
            db.engines[None] = orig
        else:
            db.engines.pop(None, None)
    eng.dispose()
    os.unlink(tmp.name)


def _login(c, u):
    assert c.post('/api/auth/login', json={'username': u, 'password': PW}, headers=H).status_code == 200


class _Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code, self.text = data, status, json.dumps(data)

    def json(self):
        return self._d


def _enable(provider='anthropic', **extra):
    with app.app_context():
        ai_agent.save_config(dict({'ai_enabled': '1', 'ai_provider': provider,
                                   'api_key': 'sk-' + secrets.token_hex(6)}, **extra))


def test_tools_read_db(client):
    with app.app_context():
        s = ai_agent.run_tool('nms_summary', {})
        assert s['olts'][0]['onu_los'] == 1
        r = ai_agent.run_tool('search_onu', {'query': 'budi'})
        assert r['count'] == 1 and r['onus'][0]['interface'] == 'gpon-onu_1/1/1:1'
        p = ai_agent.run_tool('problem_onus', {})
        assert [o['name'] for o in p['not_online']] == ['ani@rw02']
        assert 'error' in ai_agent.run_tool('nope', {})


def test_sender_allowed(client):
    with app.app_context():
        ai_agent.save_config({'ai_allowed_senders': '6281299999999, 12345'})
        assert ai_agent.sender_allowed('whatsapp', '6281299999999')
        assert ai_agent.sender_allowed('whatsapp', '6281200000001')       # nomor super admin
        assert not ai_agent.sender_allowed('whatsapp', '6281200000002')   # user tanpa izin
        assert not ai_agent.sender_allowed('whatsapp', '6280000000000')
        assert ai_agent.sender_allowed('telegram', '12345')
        assert not ai_agent.sender_allowed('telegram', '999')


def test_anthropic_tool_loop(client, monkeypatch):
    _enable('anthropic')
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json)
        if len(calls) == 1:
            return _Resp({'stop_reason': 'tool_use', 'content': [
                {'type': 'tool_use', 'id': 't1', 'name': 'search_onu', 'input': {'query': 'ani'}}]})
        tool_result = json['messages'][-1]['content'][0]
        assert tool_result['type'] == 'tool_result' and 'ani@rw02' in tool_result['content']
        return _Resp({'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'ani@rw02 LOS'}]})

    monkeypatch.setattr(ai_agent.httpx, 'post', fake_post)
    with app.app_context():
        assert ai_agent.ask('t', 'status ani?') == 'ani@rw02 LOS'
        assert len(ai_agent.HISTORY.get('t')) == 2


def test_openai_tool_loop(client, monkeypatch):
    _enable('openai', ai_base_url='http://llm.local/v1', ai_model='m')
    n = {'i': 0}

    def fake_post(url, json=None, headers=None, timeout=None):
        assert url == 'http://llm.local/v1/chat/completions'
        n['i'] += 1
        if n['i'] == 1:
            return _Resp({'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': 'c1', 'type': 'function', 'function': {'name': 'nms_summary', 'arguments': '{}'}}]}}]})
        assert json['messages'][-1]['role'] == 'tool'
        return _Resp({'choices': [{'message': {'role': 'assistant', 'content': '1 LOS'}}]})

    monkeypatch.setattr(ai_agent.httpx, 'post', fake_post)
    with app.app_context():
        assert ai_agent.ask('o', 'ringkasan') == '1 LOS'


def test_disabled_and_api_error(client, monkeypatch):
    with app.app_context():
        assert 'belum diaktifkan' in ai_agent.ask('x', 'hi')
    _enable('anthropic')
    monkeypatch.setattr(ai_agent.httpx, 'post', lambda *a, **k: _Resp({'error': 'x'}, 401))
    with app.app_context():
        assert 'tidak bisa dihubungi' in ai_agent.ask('x', 'hi')


def test_wa_inbound_auth_and_whitelist(client, monkeypatch):
    _enable('anthropic')
    monkeypatch.setattr(ai_agent, 'ask', lambda k, q: 'jawab:' + q)
    url = '/api/internal/ai/wa-inbound'
    body = {'sender': '6281200000001', 'text': 'halo'}
    assert client.post(url, json=body, headers=H).status_code == 403
    assert client.post(url, json=body, headers=dict(H, **{'X-Internal-Key': 'salah'})).status_code == 403
    ok = dict(H, **{'X-Internal-Key': FAKE_KEY})
    assert client.post(url, json=body, headers=ok).get_json()['reply'] == 'jawab:halo'
    assert client.post(url, json={'sender': '6280000000000', 'text': 'x'}, headers=ok).get_json()['reply'] is None


def test_web_ask_permission_and_settings(client, monkeypatch):
    _enable('anthropic')
    monkeypatch.setattr(ai_agent, 'ask', lambda k, q: 'ok')
    _login(client, 'tech')
    assert client.post('/api/ai/ask', json={'question': 'x'}, headers=H).status_code == 403
    assert client.get('/api/ai/settings').status_code == 403
    client.post('/api/auth/logout', headers=H)
    _login(client, 'boss')
    assert client.post('/api/ai/ask', json={'question': 'x'}, headers=H).get_json()['answer'] == 'ok'
    cfg = client.get('/api/ai/settings').get_json()['config']
    assert cfg['has_key'] and 'api_key' not in cfg


def test_quick_commands_no_ai_call(client, monkeypatch):
    with app.app_context():
        ai_agent.save_config({'ai_enabled': '1'})          # tanpa API key
    def boom(*a, **k):
        raise AssertionError('AI tidak boleh dipanggil untuk perintah cepat')
    monkeypatch.setattr(ai_agent.httpx, 'post', boom)
    with app.app_context():
        assert '/ringkasan' in ai_agent.ask('q', '/menu')
        assert 'C320-A' in ai_agent.ask('q', '/ringkasan') and 'LOS 1' in ai_agent.ask('q', '/ringkasan')
        assert 'budi@rw01' in ai_agent.ask('q', '/cari budi')
        d = ai_agent.ask('q', '/onu budi')
        assert 'gpon-onu_1/1/1:1' in d and '-21.50 dBm' in d
        assert 'ani@rw02' in ai_agent.ask('q', '/gangguan')
        assert 'Tidak ada ONU online' in ai_agent.ask('q', '/redaman')
        assert 'Tidak ada alert' in ai_agent.ask('q', '/alert 3')
        assert 'tidak dikenal' in ai_agent.ask('q', '/xyz')
        assert 'C320-A' in ai_agent.ask('q', '/ringkasan@nmsbot')


def test_compact_tool_json():
    assert ai_agent._compact({'a': None, 'b': '', 'c': [1, {'d': None, 'e': 2}]}) == '{"c":[1,{"e":2}]}'


def test_connection_check(client, monkeypatch):
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append((url, json, headers))
        if 'messages' in url:
            return _Resp({'content': [{'type': 'text', 'text': 'OK'}]})
        return _Resp({'choices': [{'message': {'content': 'OK'}}]})

    monkeypatch.setattr(ai_agent.httpx, 'post', fake_post)
    _login(client, 'boss')
    # Anthropic tanpa key → ditolak tanpa memanggil API
    with app.app_context():
        ai_agent.save_config({'ai_provider': 'anthropic'})
        from models import SystemConfig, db
        SystemConfig.query.filter_by(key='ai_api_key_enc').delete(); db.session.commit()
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and sent == []
    _enable('anthropic')
    r = client.post('/api/ai/test', headers=H).get_json()
    assert r['success'] and 'OK' in r['message'] and sent[-1][1]['max_tokens'] == 64
    # Ollama: OpenAI-compatible tanpa key tetap boleh
    with app.app_context():
        ai_agent.save_config({'ai_provider': 'openai', 'ai_base_url': 'http://127.0.0.1:11434/v1'})
    r = client.post('/api/ai/test', headers=H).get_json()
    assert r['success'] and sent[-1][0].endswith('/chat/completions')
    monkeypatch.setattr(ai_agent.httpx, 'post', lambda *a, **k: _Resp({'error': 'bad key'}, 401))
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and '401' in r['message']
    client.post('/api/auth/logout', headers=H)
    _login(client, 'tech')
    assert client.post('/api/ai/test', headers=H).status_code == 403


def test_api_error_is_readable(client, monkeypatch):
    body = [{'error': {'code': 404, 'message': 'This model models/gemini-old is no longer available to new users.'}}]
    monkeypatch.setattr(ai_agent.httpx, 'post', lambda *a, **k: _Resp(body, 404))
    _enable('openai', ai_base_url='https://generativelanguage.googleapis.com/v1beta/openai', ai_model='gemini-old')
    _login(client, 'boss')
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and '"error"' not in r['message']
    assert 'no longer available' in r['message'] and 'ganti kolom Model' in r['message']
    with app.app_context():
        ans = ai_agent.ask('e', 'kenapa banyak LOS?')
    assert 'ganti kolom Model' in ans


def test_retired_gemini_model_is_upgraded(client):
    with app.app_context():
        ai_agent.save_config({'ai_provider': 'openai', 'ai_model': 'gemini-2.5-flash',
                              'ai_base_url': 'https://generativelanguage.googleapis.com/v1beta/openai'})
        assert ai_agent.get_config()['ai_model'] == 'gemini-3.8-flash'
        from models import SystemConfig
        assert SystemConfig.query.filter_by(key='ai_model').first().value == 'gemini-3.8-flash'
        # model sama di penyedia lain tidak disentuh
        ai_agent.save_config({'ai_model': 'gemini-2.5-flash', 'ai_base_url': 'https://openrouter.ai/api/v1'})
        assert ai_agent.get_config()['ai_model'] == 'gemini-2.5-flash'


def test_gemini_low_reasoning_and_timeout(client, monkeypatch):
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(json)
        return _Resp({'choices': [{'message': {'content': 'OK'}}]})

    monkeypatch.setattr(ai_agent.httpx, 'post', fake_post)
    _enable('openai', ai_base_url='https://generativelanguage.googleapis.com/v1beta/openai', ai_model='gemini-3.8-flash')
    _login(client, 'boss')
    assert client.post('/api/ai/test', headers=H).get_json()['success']
    assert sent[-1]['reasoning_effort'] == 'low'
    with app.app_context():
        ai_agent.ask('g', 'halo')
    assert sent[-1]['reasoning_effort'] == 'low'
    # penyedia lain tidak diberi reasoning_effort
    with app.app_context():
        ai_agent.save_config({'ai_base_url': 'https://api.openai.com/v1', 'ai_model': 'gpt-4o-mini'})
    client.post('/api/ai/test', headers=H)
    assert 'reasoning_effort' not in sent[-1]

    def slow(*a, **k):
        raise ai_agent.httpx.ReadTimeout('The read operation timed out')
    monkeypatch.setattr(ai_agent.httpx, 'post', slow)
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and 'tidak membalas dalam' in r['message']
    with app.app_context():
        assert 'tidak membalas dalam' in ai_agent.ask('g2', 'halo')


def test_connection_diagnoses_models_stage(client, monkeypatch):
    posts = []
    monkeypatch.setattr(ai_agent.httpx, 'post',
                        lambda *a, **k: posts.append(1) or _Resp({'choices': [{'message': {'content': 'OK'}}]}))
    _enable('openai', ai_base_url='https://generativelanguage.googleapis.com/v1beta/openai', ai_model='gemini-3.8-flash')
    _login(client, 'boss')
    models = {'data': [{'id': 'models/gemini-3.5-flash-lite'}, {'id': 'models/gemini-3.5-flash'},
                       {'id': 'models/gemini-3.8-pro'}]}

    # model tidak ada di daftar key → berhenti sebelum chat, beri saran flash
    monkeypatch.setattr(ai_agent.httpx, 'get', lambda *a, **k: _Resp(models))
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and 'tidak tersedia' in r['message'] and 'gemini-3.5-flash-lite' in r['message']
    assert not posts

    # model ada → lanjut chat, sukses
    models['data'].append({'id': 'models/gemini-3.8-flash'})
    r = client.post('/api/ai/test', headers=H).get_json()
    assert r['success'] and posts

    # key salah terdeteksi di tahap 1
    monkeypatch.setattr(ai_agent.httpx, 'get', lambda *a, **k: _Resp({'error': {'message': 'API key not valid'}}, 400 + 1))
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and 'API key' in r['message']

    # jaringan VPS tidak menjangkau penyedia
    def to(*a, **k):
        raise ai_agent.httpx.ConnectTimeout('timed out')
    monkeypatch.setattr(ai_agent.httpx, 'get', to)
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and 'jaringan VPS' in r['message']

    # daftar model OK tapi chat lambat → pesan menyebut jaringan & key OK
    monkeypatch.setattr(ai_agent.httpx, 'get', lambda *a, **k: _Resp(models))

    def slow(*a, **k):
        raise ai_agent.httpx.ReadTimeout('slow')
    monkeypatch.setattr(ai_agent.httpx, 'post', slow)
    r = client.post('/api/ai/test', headers=H).get_json()
    assert not r['success'] and 'Jaringan & API key OK' in r['message']


def test_wa_format_converts_markdown():
    md = "### Daftar\n1. **NA (HIOSO 1)** - `gpon-onu_1/1/1:41`\n    *   **Status:** LOS\n```\nx\n```"
    out = ai_agent.wa_format(md)
    assert out.startswith('*Daftar*')
    assert '*NA (HIOSO 1)* - gpon-onu_1/1/1:41' in out
    assert '    - *Status:* LOS' in out
    assert '`' not in out and '**' not in out


def _seed_extra():
    from datetime import datetime, timezone, timedelta
    from models import (FTTHOTB, FTTHODC, FTTHODP, FTTHODPPort, TrafficLogHourly, OnuStatusHistory,
                        OnuRxHourly, MikrotikDevice, OnuLinkState, GenieacsDeviceMap, OLTPort, OLTUplink)
    olt = OLT.query.first()
    budi = ONU.query.filter_by(name='budi@rw01').first()
    ani = ONU.query.filter_by(name='ani@rw02').first()
    otb = FTTHOTB(name='OTB-POP', olt_id=olt.id, latitude=-7.1, longitude=110.1)
    db.session.add(otb); db.session.flush()
    odc = FTTHODC(name='ODC-RW', otb_id=otb.id, feed_source='otb')
    db.session.add(odc); db.session.flush()
    odp = FTTHODP(name='ODP-RW01', odc_id=odc.id, feed_source='odc', total_ports=4,
                  location='Jl. Melati', latitude=-7.2, longitude=110.2)
    db.session.add(odp); db.session.flush()
    db.session.add_all([
        FTTHODPPort(odp_id=odp.id, port_number=1, onu_id=budi.id, status='used', customer_name='Budi'),
        FTTHODPPort(odp_id=odp.id, port_number=2, onu_id=ani.id, status='used', customer_name='Ani'),
    ])
    now = datetime.now(timezone.utc)
    db.session.add_all([
        OLTPort(olt_id=olt.id, port_number=1, port_name='gpon-olt_1/1/1', onu_count=2, onu_online=1, onu_offline=1),
        OLTUplink(olt_id=olt.id, port_number=1, port_name='xgei_1/3/1', oper_status='up', crc_errors=3),
        TrafficLogHourly(olt_id=olt.id, port_type='uplink', port_name='xgei_1/3/1', rx_mbps_avg=400,
                         tx_mbps_avg=50, rx_mbps_peak=900, tx_mbps_peak=80, hour_start=now - timedelta(hours=2)),
        OnuStatusHistory(onu_id=ani.id, olt_id=olt.id, old_status='online', new_status='los',
                         dereg_reason='LOS', created_at=now - timedelta(hours=5)),
        OnuRxHourly(onu_id=budi.id, olt_id=olt.id, hour=now - timedelta(hours=3), rx_min=-22, rx_avg=-21.5,
                    rx_max=-21, samples=12),
    ])
    mk = MikrotikDevice(name='CCR-Core', host='10.0.0.1', last_ok=True)
    db.session.add(mk); db.session.flush()
    db.session.add(OnuLinkState(onu_id=budi.id, mikrotik_id=mk.id, pppoe_user='budi@rw01',
                                pppoe_ip='100.64.0.9', session_up=False, link_state='down'))
    db.session.add(GenieacsDeviceMap(onu_id=budi.id, device_id='ZTEG-F663-ZTEG00000001'))
    db.session.commit()


def test_extra_tools_cover_ftth_olt_traffic_mikrotik_tr069(client, monkeypatch):
    import genieacs_client
    monkeypatch.setattr(genieacs_client, 'configured', lambda: True)
    monkeypatch.setattr(genieacs_client, 'get_device_params', lambda did: {
        'model': 'F663', 'software_version': 'V9', 'ssids': [{'ssid': 'BUDI', 'band': '2.4g', 'active': True}],
        'wan_conns': [{'type': 'pppoe', 'username': 'budi@rw01', 'ip': '100.64.0.9', 'status': 'Connected'}]})
    with app.app_context():
        _seed_extra()
        loc = ai_agent.run_tool('onu_location', {'query': 'budi'})
        assert loc['odp']['name'] == 'ODP-RW01' and loc['odp']['port'] == 1
        assert [n['name'] for n in loc['jalur_ke_hulu']] == ['ODC-RW', 'OTB-POP']
        assert loc['odp']['maps'].startswith('https://maps.google.com/?q=')

        node = ai_agent.run_tool('ftth_node', {'name': 'ODP-RW01'})
        assert node['onu_hilir_total'] == 2 and node['port_terpakai'] == 2
        assert [o['name'] for o in node['onu_tidak_online']] == ['ani@rw02']
        assert ai_agent.run_tool('ftth_node', {'name': 'OTB'})['onu_hilir_total'] == 2

        free = ai_agent.run_tool('ftth_free_ports', {})
        assert free['odps'][0]['port_kosong'] == [3, 4]

        od = ai_agent.run_tool('olt_detail', {'olt': 'C320'})
        assert od['uplinks'][0]['crc_errors'] == 3 and od['pon_ports'][0]['onu'] == 2

        tr = ai_agent.run_tool('traffic', {'hours': 24})
        assert tr['ports'][0]['rx_peak_mbps'] == 900

        h = ai_agent.run_tool('onu_history', {'query': 'ani'})
        assert h['jumlah_putus'] == 1 and h['perubahan_status'][0]['ke'] == 'los'
        assert ai_agent.run_tool('onu_history', {'query': 'budi'})['rx_harian_dbm'][0]['avg'] == -21.5

        mk = ai_agent.run_tool('mikrotik', {'query': 'budi'})
        assert mk['router'] == 'CCR-Core' and mk['sesi_aktif'] is False
        summ = ai_agent.run_tool('mikrotik', {})
        assert summ['routers'][0]['pppoe_down'] == 1
        assert summ['onu_online_tapi_pppoe_putus'][0]['name'] == 'budi@rw01'

        t = ai_agent.run_tool('tr069', {'query': 'budi'})
        assert t['model'] == 'F663' and t['ssid'][0]['ssid'] == 'BUDI'
        assert 'belum terpetakan' in ai_agent.run_tool('tr069', {'query': 'ani'})['tr069']

        d = ai_agent.run_tool('onu_detail', {'onu_id': ONU.query.filter_by(name='budi@rw01').first().id})
        assert d['odp'] == 'ODP-RW01 port 1'


# ───────────────────── transkripsi suara (STT) ─────────────────────

def test_transcribe_endpoint(client, monkeypatch):
    seen = {}

    def fake_post(url, headers=None, data=None, files=None, timeout=None):
        seen.update(url=url, auth=headers.get('authorization'), model=data['model'], lang=data.get('language'))
        return _Resp({'text': ' ringkasan olt '})

    monkeypatch.setattr(ai_agent.httpx, 'post', fake_post)
    _login(client, 'boss')
    audio = {'audio': (io.BytesIO(b'RIFFfake'), 'v.webm', 'audio/webm')}
    # AI belum aktif → ditolak
    assert client.post('/api/ai/transcribe', data=audio, headers=H).status_code == 400
    _enable('openai', ai_base_url='https://api.openai.com/v1')
    r = client.post('/api/ai/transcribe', data={'audio': (io.BytesIO(b'RIFFfake'), 'v.webm', 'audio/webm'), 'lang': 'id-ID'}, headers=H)
    assert r.status_code == 200 and r.get_json()['text'] == 'ringkasan olt'
    assert seen['url'].endswith('/audio/transcriptions') and seen['model'] == 'whisper-1' and seen['lang'] == 'id'
    assert seen['auth'].startswith('Bearer sk-')          # memakai kunci AI utama (OpenAI)
    # tanpa berkas
    assert client.post('/api/ai/transcribe', data={}, headers=H).status_code == 400


def test_transcribe_needs_key_and_permission(client, monkeypatch):
    monkeypatch.setattr(ai_agent.httpx, 'post', lambda *a, **k: _Resp({'text': 'x'}))
    _enable('anthropic')                                   # Claude: tak punya STT, kunci STT kosong
    _login(client, 'boss')
    r = client.post('/api/ai/transcribe', data={'audio': (io.BytesIO(b'abc'), 'v.webm', 'audio/webm')}, headers=H)
    assert r.status_code == 422 and 'Kunci' in r.get_json()['message']
    with app.app_context():
        ai_agent.save_config({'stt_api_key': 'gsk-' + secrets.token_hex(4), 'ai_stt_base_url': 'https://api.groq.com/openai/v1',
                              'ai_stt_model': 'whisper-large-v3-turbo'})
        cfg = ai_agent.get_config()
    assert cfg['has_stt_key'] is True and 'stt_api_key' not in cfg
    r = client.post('/api/ai/transcribe', data={'audio': (io.BytesIO(b'abc'), 'v.webm', 'audio/webm')}, headers=H)
    assert r.status_code == 200
    client.post('/api/auth/logout', headers=H)
    _login(client, 'tech')                                 # tanpa izin ai_agent
    assert client.post('/api/ai/transcribe', data={'audio': (io.BytesIO(b'abc'), 'v.webm', 'audio/webm')}, headers=H).status_code == 403


def test_permissions_policy_allows_microphone_same_origin(client):
    h = client.get('/api/auth/login', headers=H).headers
    pol = h.get('Permissions-Policy', '')
    assert 'microphone=(self)' in pol and 'camera=()' in pol


def test_transcribe_gemini_uses_main_key(client, monkeypatch):
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None, **kw):
        seen.update(url=url, key=headers.get('x-goog-api-key'), mime=json['contents'][0]['parts'][1]['inline_data']['mime_type'])
        return _Resp({'candidates': [{'content': {'parts': [{'text': ' status olt '}]}}]})

    monkeypatch.setattr(ai_agent.httpx, 'post', fake_post)
    _enable('openai', ai_base_url='https://generativelanguage.googleapis.com/v1beta/openai', ai_model='gemini-3.5-flash-lite')
    _login(client, 'boss')
    r = client.post('/api/ai/transcribe', data={'audio': (io.BytesIO(b'RIFFwav'), 'v.wav', 'audio/wav'), 'lang': 'id-ID'}, headers=H)
    assert r.status_code == 200 and r.get_json()['text'] == 'status olt'
    assert ':generateContent' in seen['url'] and 'gemini-3.5-flash-lite' in seen['url']
    assert seen['key'].startswith('sk-') and seen['mime'] == 'audio/wav'


# ───────────── kunci Google Maps (peta FTTH) ─────────────

def test_map_config_roundtrip(client):
    _login(client, 'boss')
    r = client.get('/api/ftth/map-config')
    assert r.get_json() == {'success': True, 'google': False, 'google_key': ''}
    assert client.put('/api/ftth/map-config', json={'google_key': 'pendek'}, headers=H).status_code == 400
    key = 'AIza' + secrets.token_hex(16)
    assert client.put('/api/ftth/map-config', json={'google_key': key}, headers=H).status_code == 200
    j = client.get('/api/ftth/map-config').get_json()
    assert j['google'] is True and j['google_key'] == key
    from models import SystemConfig
    with app.app_context():
        assert key not in (SystemConfig.query.filter_by(key='gmaps_api_key_enc').first().value or '')   # tersimpan terenkripsi
    assert client.put('/api/ftth/map-config', json={'clear': True}, headers=H).status_code == 200
    assert client.get('/api/ftth/map-config').get_json()['google'] is False
