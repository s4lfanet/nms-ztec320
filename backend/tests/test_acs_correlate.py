"""Phase 12 — diagnosis OLT × Native ACS, alert layanan ACS, tool AI acs_native."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_correlate  # noqa: E402
import acs_mapping  # noqa: E402
from app import app, db  # noqa: E402
from models import AcsConfigChange, AcsDeviceState, ONU, SystemConfig  # noqa: E402
from test_acs_mapping import client, device, onu  # noqa: E402,F401


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _state(did, domain, value, note=None, valid=True, age_s=0):
    db.session.add(AcsDeviceState(device_id=did, domain=domain, raw_path='X.' + domain, raw_value=str(value),
                                  value=None if value is None else str(value), unit='dBm' if 'power' in domain else '',
                                  encoding='dbm', valid=valid, note=note, updated_at=_now() - timedelta(seconds=age_s)))


def _setup(status='online', olt_rx=-21.0, inform_age_s=30):
    o = onu('kor', 'HWTCAAAA0001')
    o.status, o.onu_rx_power = status, olt_rx
    d = device('HWTCAAAA0001')
    d.last_inform_at = _now() - timedelta(seconds=inform_age_s)
    db.session.commit()
    acs_mapping.reconcile_all()
    return o, d


def codes(o):
    return {f['code']: f for f in acs_correlate.findings(o)}


def test_rx_mismatch_wan_down_and_guess(client):
    with app.app_context():
        o, d = _setup()
        _state(d.id, 'optical.rx_power', -26.5)
        _state(d.id, 'wan.status', 'Disconnected')
        db.session.commit()
        c = codes(o)
        assert c['acs_rx_mismatch']['level'] == 'warning' and '5.5 dB' in c['acs_rx_mismatch']['text']
        assert c['acs_wan_down']['level'] == 'warning'
        # Nilai tebakan satuan → hanya info, menyebut profil.
        AcsDeviceState.query.filter_by(domain='optical.rx_power').first().note = 'satuan ditebak'
        db.session.commit()
        assert codes(o)['acs_rx_mismatch']['level'] == 'info'
        # Dalam toleransi → tidak ada temuan.
        AcsDeviceState.query.filter_by(domain='optical.rx_power').first().value = '-22.5'
        db.session.commit()
        assert 'acs_rx_mismatch' not in codes(o)


def test_stale_values_and_silent_modem(client):
    with app.app_context():
        o, d = _setup(inform_age_s=3 * 86400)
        _state(d.id, 'optical.rx_power', -30, age_s=3 * 86400)  # basi → tidak dibandingkan
        db.session.commit()
        c = codes(o)
        assert 'acs_native_stale' in c and '3 hari' in c['acs_native_stale']['text']
        assert 'acs_rx_mismatch' not in c


def test_alive_modem_while_olt_offline_and_config_problem(client):
    with app.app_context():
        o, d = _setup(status='los', inform_age_s=60)
        db.session.add(AcsConfigChange(onu_id=o.id, device_id=d.id, domain='wifi', status='mismatch',
                                       detail='nilai berbeda', created_by='admin', created_at=_now()))
        db.session.commit()
        c = codes(o)
        assert 'acs_alive_olt_offline' in c and 'acs_config_problem' in c


def test_diagnosis_includes_acs_findings(client):
    import diagnosis
    with app.app_context():
        o, d = _setup()
        _state(d.id, 'wan.status', 'Connecting')
        db.session.commit()
        r = diagnosis.diagnose_onu(o)
        assert any(f['code'] == 'acs_wan_down' for f in r['findings'])
        assert r['code'] == 'acs_wan_down' and 'PPPoE' in r['action']


def test_unmapped_onu_has_no_acs_findings(client):
    with app.app_context():
        o = onu('tanpa', 'ZTEG99999999')
        db.session.commit()
        assert acs_correlate.findings(o) == [] and acs_correlate.summary(o) is None


def test_service_alert_after_grace_and_recovery(client, monkeypatch):
    monkeypatch.setattr(acs_client, 'configured', lambda: True)
    state = {'up': False}

    def status():
        if not state['up']:
            raise acs_client.AcsUnavailable('layanan Native ACS tidak dapat dihubungi: ConnectError')
        return {'database': 'ok', 'schema': 'ok'}
    monkeypatch.setattr(acs_client, 'status', status)
    with app.app_context():
        _setup()
        n, a = [], []
        now = _now()
        acs_correlate.check_acs_service(now, n, a)       # mulai dicatat, belum alert
        db.session.commit()
        assert n == [] and SystemConfig.query.filter_by(key='acs_service_fail_since').first()
        acs_correlate.check_acs_service(now + timedelta(minutes=6), n, a)
        assert len(n) == 1 and n[0]['category'] == 'acs_service' and 'ConnectError' in n[0]['message']
        from models import Notification
        db.session.add(Notification(**{k: v for k, v in n[0].items()}))
        db.session.commit()
        n2, a2 = [], []
        acs_correlate.check_acs_service(now + timedelta(minutes=7), n2, a2)
        assert n2 == []  # dedupe
        state['up'] = True
        acs_correlate.check_acs_service(now + timedelta(minutes=8), n2, a2)
        db.session.commit()
        assert a2 and a2[-1]['is_recovery'] and not SystemConfig.query.filter_by(key='acs_service_fail_since').first()


def test_ai_tool_acs_native(client):
    import ai_agent
    with app.app_context():
        o, d = _setup()
        _state(d.id, 'optical.rx_power', -21.4)
        db.session.commit()
        r = ai_agent.run_tool('acs_native', {'onu_id': o.id})
        assert r['native_acs']['nilai']['optical.rx_power'] == '-21.4 dBm' and r['rx_menurut_olt'] == -21.0
        assert ai_agent.run_tool('acs_native', {})['perangkat'] == 1
        assert 'acs_native' in ai_agent.SYSTEM_PROMPT.split('Pilih tool')[1]
