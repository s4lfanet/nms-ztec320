"""Automated tests for ONU provisioning functionality.

Tests cover:
- API endpoint availability (no ModuleNotFoundError for ont_provisioner)
- Provisioning template validation (all 7 vendor templates)
- SNMP registration method signature and read-back verification
- Telnet registration method signatures
- Secret masking in logs (WiFi passwords, PPPoE credentials)
- DB save after provisioning

Run with: py -3 -m pytest tests/test_provisioning.py -v
"""
import os
import sys
import json
import pytest
from unittest.mock import patch, MagicMock

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app, db
from models import User, Role, OLT, ONU, Template

app.config['TESTING'] = True
app.config['WTF_CSRF_ENABLED'] = False
app.config['SESSION_COOKIE_DOMAIN'] = None


@pytest.fixture(autouse=True)
def clear_rate_limits():
    from helpers import _login_attempts
    _login_attempts.clear()
    yield
    _login_attempts.clear()


@pytest.fixture
def client():
    import tempfile
    from sqlalchemy import create_engine as _create_engine

    _tmpdb = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    _tmpdb.close()
    _test_engine = _create_engine(f'sqlite:///{_tmpdb.name}')

    with app.app_context():
        _orig_engine = db.engines.get(None)
        db.engines[None] = _test_engine
        db.create_all()
        if not User.query.filter_by(username='admin').first():
            role = Role.query.filter_by(name='Full Access').first()
            if not role:
                role = Role(name='Full Access', description='Full admin access',
                            permissions='all_olt', is_system=True)
                db.session.add(role)
                db.session.flush()
            admin = User(username='admin', full_name='Administrator',
                         is_super_admin=True, role_id=role.id)
            admin.set_password('admin123')
            db.session.add(admin)
            db.session.commit()

    with app.test_client() as client:
        yield client

    with app.app_context():
        db.drop_all()
        if _orig_engine is not None:
            db.engines[None] = _orig_engine
        else:
            db.engines.pop(None, None)
    try:
        os.unlink(_tmpdb.name)
    except (OSError, PermissionError):
        pass


@pytest.fixture
def auth_client(client):
    """Client that is logged in as admin."""
    client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin123'})
    return client


@pytest.fixture
def test_olt(auth_client):
    """Create a test OLT in the DB. Uses auth_client for login + DB setup."""
    with app.app_context():
        olt = OLT(
            name='Test-OLT',
            ip_address='192.168.1.1',
            snmp_enabled=True,
            snmp_community='public',
            telnet_enabled=True,
            cli_username='admin',
            cli_password='admin',
            vendor='ZTE',
            model='C320',
        )
        db.session.add(olt)
        db.session.commit()
        return olt.id


# ==================== G1-G3/G8: Dead Endpoint Removal Tests ====================

class TestDeadEndpointRemoval:
    """Verify that ont_provisioner endpoints are removed (G1-G3/G8)."""

    def test_provision_vendors_endpoint_removed(self, auth_client):
        """GET /api/provision/vendors should return 404, not 500 (ModuleNotFoundError)."""
        resp = auth_client.get('/api/provision/vendors')
        assert resp.status_code == 404

    def test_provision_ont_endpoint_removed(self, auth_client, test_olt):
        """POST /api/provision/ont should not return 200 — endpoint removed."""
        resp = auth_client.post('/api/provision/ont', json={
            'olt_id': test_olt, 'serial_number': 'ZTEGC40DF35B',
            'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        # Endpoint removed — Flask returns 404/405, error handler may convert to 500
        assert resp.status_code != 200
        assert resp.status_code in (404, 405, 500)

    def test_provision_status_endpoint_removed(self, auth_client, test_olt):
        """GET /api/provision/status/... should return 404, not 500."""
        resp = auth_client.get(f'/api/provision/status/{test_olt}/1/1/1/1')
        assert resp.status_code == 404


# ==================== Template Matrix Tests ====================

class TestTemplateMatrix:
    """Verify all 7 vendor templates are supported in register_vendor_template."""

    @pytest.mark.parametrize('template', [
        'bridge', 'pppoe', 'fiberhome_veip',
        'zte_full', 'zte_single', 'huawei_full', 'zte_multi',
    ])
    def test_template_accepted_by_pre_register(self, template, auth_client, test_olt):
        """POST /api/pre-register should accept all 7 template types without 500."""
        with patch('snmp_collector.create_cli_collector') as mock_create:
            mock_tc = MagicMock()
            mock_tc.register_vendor_template.return_value = (True, f'OK ({template})')
            mock_tc.register_and_configure.return_value = (True, 'OK')
            mock_tc.register_onu.return_value = (True, 'OK')
            mock_tc.configure_onu_profile.return_value = (True, 'OK')
            mock_create.return_value = mock_tc

            resp = auth_client.post('/api/pre-register', json={
                'olt_id': test_olt,
                'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                'serial': 'ZTEGC40DF35B',
                'onu_type': 'ZTE-F609',
                'template': template,
                'vlan': 100,
                'tcont_profile': '1G',
                'register_mode': 'telnet',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['success'] is True


class TestPreviewDoesNotRegister:
    """Tombol Preview mengirim dry_run: OLT tidak boleh disentuh."""

    @pytest.mark.parametrize('mode', ['cli', 'snmp'])
    def test_dry_run_sends_nothing(self, mode, auth_client, test_olt):
        with patch('snmp_collector.create_cli_collector') as cli, \
             patch('snmp_collector.create_snmp_collector') as snmp, \
             patch('routes_onu._auto_write_config') as write:
            resp = auth_client.post('/api/pre-register', json={
                'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                'serial': 'ZTEGC40DF35B', 'template': 'zte_multi', 'register_mode': mode,
                'dry_run': True,
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert resp.status_code == 200 and data['success'] is True and data['dry_run'] is True
        cli.assert_not_called()
        snmp.assert_not_called()
        write.assert_not_called()


class TestZteMultiRegistration:
    """Perintah yang benar-benar dikirim template zte_multi."""

    def _run(self, services, ssids=None, vlan=100):
        import json
        from telnet_client import TelnetCollector
        tc = TelnetCollector('192.0.2.1', 'admin', 'admin')
        sent = []

        def send(tn, command, **kwargs):
            sent.append(command)
            return ''

        with patch.object(tc, '_connect', return_value=MagicMock()), \
             patch.object(tc, '_send_command', side_effect=send), \
             patch.object(tc, '_send_cmd_check', side_effect=lambda tn, c, **kw: (send(tn, c), None)), \
             patch.object(tc, '_verify_onu_registered', return_value=None) as verify, \
             patch('time.sleep'):
            ok, msg = tc.register_vendor_template(
                1, 2, 3, 9, 'ZTEGC40DF35B', 'zte_multi', onu_type='ZTE-F609', vlan=vlan,
                extra={'services': json.dumps(services), 'ssids': ssids or []})
        return ok, msg, sent, verify

    def test_ssid_port_does_not_replace_pon_port(self):
        ok, msg, _, verify = self._run(
            [{'enabled': True, 'service_type': 'internet', 'vlans': ['200']}],
            ssids=[{'port': 'wifi_0/1', 'name': 'rumah', 'auth': 'open'}])
        assert ok and msg.startswith('ONU 1/2/3:9 '), msg
        assert verify.call_args[0][:4] == (1, 2, 3, 9)

    def test_iptv_without_mvlan_uses_service_vlan(self):
        ok, msg, sent, _ = self._run(
            [{'enabled': True, 'service_type': 'iptv', 'vlans': ['300'], 'mvlan': '', 'cvlan': ''}])
        assert ok, msg
        assert 'service-port 1 vport 1 user-vlan 300 vlan 300' in sent

    def test_untag_does_not_tag_lan_ports(self):
        for kind in ('internet', 'bridge'):
            ok, msg, sent, _ = self._run(
                [{'enabled': True, 'service_type': kind, 'vlan_mode': 'untag', 'vlans': []}])
            assert ok, msg
            assert 'service-port 1 vport 1 untag' in sent
            assert not [c for c in sent if c.startswith('vlan port eth_')], sent

    def test_vlan_zero_only_for_untag_capable_templates(self, auth_client, test_olt):
        body = {'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                'serial': 'ZTEGC40DF35B', 'vlan': 0, 'dry_run': True}
        headers = {'X-Requested-With': 'XMLHttpRequest'}
        for template, extra, status in (('zte_multi', {}, 200), ('nokia', {}, 200),
                                        ('pppoe', {}, 400), ('zte_multi', {'is_epon': True}, 400)):
            resp = auth_client.post('/api/pre-register', headers=headers,
                                    json={**body, **extra, 'template': template})
            assert resp.status_code == status, (template, extra, resp.get_json())


# ==================== SNMP Registration Tests ====================

class TestSNMPRegistration:
    """Test SNMP registration method and read-back verification (G7)."""

    def test_register_onu_snmp_method_exists(self):
        """SNMPCollector should have register_onu_snmp method."""
        from snmp_core import SNMPCollector
        assert hasattr(SNMPCollector, 'register_onu_snmp')

    def test_deregister_onu_snmp_method_exists(self):
        """SNMPCollector should have deregister_onu_snmp method."""
        from snmp_core import SNMPCollector
        assert hasattr(SNMPCollector, 'deregister_onu_snmp')

    def test_scan_unconfigured_snmp_method_exists(self):
        """SNMPCollector should have scan_unconfigured_snmp method."""
        from snmp_core import SNMPCollector
        assert hasattr(SNMPCollector, 'scan_unconfigured_snmp')

    def test_snmp_read_back_verification_called(self):
        """register_onu_snmp should attempt read-back via batch_get."""
        from snmp_core import SNMPCollector, encode_pon_index, OID_REG_ENTRY_STATUS
        collector = SNMPCollector('192.168.1.1', 'public')
        pon_index = encode_pon_index(1, 1)
        suffix = f'.{pon_index}.1'
        read_back_oid = f'{OID_REG_ENTRY_STATUS}{suffix}'
        with patch.object(collector, 'snmp_set', return_value=(True, '')), \
             patch.object(collector, 'batch_get', return_value={
                 read_back_oid: 1
             }) as mock_get:
            ok, msg = collector.register_onu_snmp(
                1, 1, 1, 1, 'ZTEGC40DF35B',
                onu_type='ZTE-F609', name='Test', description='Desc',
            )
            assert ok is True
            assert 'state=active' in msg
            mock_get.assert_called_once()

    def test_snmp_read_back_not_found(self):
        """register_onu_snmp should still return True if read-back returns empty."""
        from snmp_core import SNMPCollector
        collector = SNMPCollector('192.168.1.1', 'public')
        with patch.object(collector, 'snmp_set', return_value=(True, '')), \
             patch.object(collector, 'batch_get', return_value={}) as mock_get:
            ok, msg = collector.register_onu_snmp(
                1, 1, 1, 1, 'ZTEGC40DF35B',
                onu_type='ZTE-F609',
            )
            assert ok is True
            assert 'registered via SNMP' in msg
            mock_get.assert_called_once()


# ==================== Telnet Registration Tests ====================

class TestTelnetRegistration:
    """Test Telnet registration methods and read-back verification (G7)."""

    def test_register_unified_method_exists(self):
        """TelnetCollector should have register_unified method."""
        from telnet_client import TelnetCollector
        assert hasattr(TelnetCollector, 'register_unified')

    def test_register_vendor_template_method_exists(self):
        """TelnetCollector should have register_vendor_template method."""
        from telnet_client import TelnetCollector
        assert hasattr(TelnetCollector, 'register_vendor_template')

    def test_register_and_configure_method_exists(self):
        """TelnetCollector should have register_and_configure method."""
        from telnet_client import TelnetCollector
        assert hasattr(TelnetCollector, 'register_and_configure')

    def test_verify_onu_registered_method_exists(self):
        """TelnetCollector should have _verify_onu_registered helper (G7)."""
        from telnet_client import TelnetCollector
        assert hasattr(TelnetCollector, '_verify_onu_registered')

    def test_verify_onu_registered_parses_state(self):
        """_verify_onu_registered should parse ONU state from CLI output."""
        from telnet_client import TelnetCollector
        tc = TelnetCollector('192.168.1.1', 'admin', 'admin')
        mock_tn = MagicMock()
        mock_tn.read_until.return_value = b''
        with patch.object(tc, '_connect', return_value=mock_tn), \
             patch.object(tc, '_send_command', side_effect=[
                 '',  # enable
                 'OnuID  Status   SN              Type\n'
                 '1      ready    ZTEGC40DF35B    ZTE-F609\n'
                 '2      offline  ZTEGTEST5678    ZTE-F609\n',  # show gpon onu state
             ]):
            mock_tn.close = MagicMock()
            result = tc._verify_onu_registered(1, 1, 1, 1)
            assert result == 'ready'

    def test_verify_onu_registered_not_found(self):
        """_verify_onu_registered should return None if ONU ID not in output."""
        from telnet_client import TelnetCollector
        tc = TelnetCollector('192.168.1.1', 'admin', 'admin')
        mock_tn = MagicMock()
        with patch.object(tc, '_connect', return_value=mock_tn), \
             patch.object(tc, '_send_command', side_effect=[
                 '',
                 'OnuID  Status   SN\n'
                 '1      ready    ZTEGC40DF35B\n',
             ]):
            mock_tn.close = MagicMock()
            result = tc._verify_onu_registered(1, 1, 1, 5)
            assert result is None


# ==================== Secret Masking Tests ====================

class TestSecretMasking:
    """Verify that secrets are masked in logs (G6 — already implemented)."""

    def test_wifi_password_masked_in_provision_unified(self, auth_client, test_olt):
        """WiFi passwords should be masked with *** in log output."""
        with patch('snmp_collector.create_cli_collector') as mock_create:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_create.return_value = mock_tc

            import logging
            from extensions import logger as app_logger
            log_messages = []
            class CaptureHandler(logging.Handler):
                def emit(self, record):
                    log_messages.append(record.getMessage())
            handler = CaptureHandler()
            handler.setLevel(logging.INFO)
            app_logger.addHandler(handler)

            try:
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt,
                    'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial': 'ZTEGC40DF35B',
                    'onu_type': 'ZTE-F609',
                    'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'telnet',
                    'wifi_config': {
                        'ssids': [
                            {'name': 'MyWiFi', 'pass': 'secretpass123', 'auth': 'wpa2', 'port': 'wifi_0/1'}
                        ]
                    },
                }, headers={'X-Requested-With': 'XMLHttpRequest'})
            finally:
                app_logger.removeHandler(handler)

            data = resp.get_json()
            assert resp.status_code == 200
            # Check that no log message contains the actual password
            for msg in log_messages:
                assert 'secretpass123' not in msg, f"Password leaked in log: {msg}"

    def test_pppoe_credentials_not_in_response(self, auth_client, test_olt):
        """PPPoE credentials should not appear in API response messages."""
        with patch('snmp_collector.create_cli_collector') as mock_create:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_create.return_value = mock_tc

            resp = auth_client.post('/api/provision/unified', json={
                'olt_id': test_olt,
                'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                'serial': 'ZTEGC40DF35B',
                'onu_type': 'ZTE-F609',
                'tcont_profile': '1G',
                'services': [{
                    'service_type': 'internet', 'vlan': 100,
                    'wan_mode': 'nat', 'username': 'user@test', 'password': 'pppoesecret',
                }],
                'register_mode': 'telnet',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            data = resp.get_json()
            assert resp.status_code == 200
            assert 'pppoesecret' not in json.dumps(data)


# ==================== DB Save Tests ====================

class TestDBSave:
    """Verify ONU is saved to DB after provisioning."""

    def test_snmp_provision_saves_to_db(self, auth_client, test_olt):
        """SNMP provision_unified should save ONU to DB."""
        with patch('snmp_collector.create_snmp_collector') as mock_snmp, \
             patch('snmp_collector.get_write_community', return_value='private'), \
             patch('snmp_collector.create_cli_collector') as mock_cli:

            mock_collector = MagicMock()
            mock_collector.register_onu_snmp.return_value = (True, 'OK')
            mock_collector.close = MagicMock()
            mock_snmp.return_value = mock_collector

            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc

            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt,
                    'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial': 'ZTEGC40DF35B',
                    'onu_type': 'ZTE-F609',
                    'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'snmp',
                }, headers={'X-Requested-With': 'XMLHttpRequest'})

            data = resp.get_json()
            assert resp.status_code == 200
            assert data['success'] is True

            with app.app_context():
                onu = ONU.query.filter_by(
                    olt_id=test_olt, frame=1, slot=1, port=1, onu_id=1
                ).first()
                assert onu is not None
                assert onu.serial_number == 'ZTEGC40DF35B'


# ==================== SNMP+Telnet Fallback Tests (G4/G5) ====================

class TestSNMPTelnetFallback:
    """Verify SNMP registration auto-falls back to Telnet for service config (G4/G5)."""

    def test_snmp_provision_falls_back_to_telnet(self, auth_client, test_olt):
        """SNMP provision_unified should call Telnet register_unified after SNMP reg."""
        with patch('snmp_collector.create_snmp_collector') as mock_snmp, \
             patch('snmp_collector.get_write_community', return_value='private'), \
             patch('snmp_collector.create_cli_collector') as mock_cli:

            mock_collector = MagicMock()
            mock_collector.register_onu_snmp.return_value = (True, 'SNMP OK')
            mock_collector.close = MagicMock()
            mock_snmp.return_value = mock_collector

            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'Telnet OK')
            mock_cli.return_value = mock_tc

            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt,
                    'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial': 'ZTEGC40DF35B',
                    'onu_type': 'ZTE-F609',
                    'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'snmp',
                }, headers={'X-Requested-With': 'XMLHttpRequest'})

            data = resp.get_json()
            assert resp.status_code == 200
            assert data['success'] is True
            assert 'SNMP' in data['message']
            assert 'Telnet' in data['message']
            mock_collector.register_onu_snmp.assert_called_once()
            mock_tc.register_unified.assert_called_once()

    def test_snmp_pre_register_falls_back_to_telnet(self, auth_client, test_olt):
        """SNMP pre_register should call CLI configure_onu_profile after SNMP reg."""
        with patch('snmp_collector.create_snmp_collector') as mock_snmp, \
             patch('snmp_collector.get_write_community', return_value='private'), \
             patch('snmp_collector.create_cli_collector') as mock_cli:

            mock_collector = MagicMock()
            mock_collector.register_onu_snmp.return_value = (True, 'SNMP OK')
            mock_collector.close = MagicMock()
            mock_snmp.return_value = mock_collector

            mock_tc = MagicMock()
            mock_tc.configure_onu_profile.return_value = (True, 'CLI config OK')
            mock_cli.return_value = mock_tc

            with patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/pre-register', json={
                    'olt_id': test_olt,
                    'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial': 'ZTEGC40DF35B',
                    'onu_type': 'ZTE-F609',
                    'template': 'zte_full',
                    'vlan': 100,
                    'tcont_profile': 'default',
                    'register_mode': 'snmp',
                }, headers={'X-Requested-With': 'XMLHttpRequest'})

            data = resp.get_json()
            assert resp.status_code == 200
            assert data['success'] is True
            assert 'SNMP' in data['message']
            mock_tc.configure_onu_profile.assert_called_once()


# ==================== Multi-Registration Audit Fixes ====================
# Same physical modem registered twice, "Auto" ONU-ID mode silently sending 1,
# and DB/OLT going out of sync on an ID collision — see CHANGELOG.

class TestOnuNextId:
    """GET /api/onu/next-id — 'Auto (next available)' actually resolves an ID
    instead of the wizard always sending 1."""

    def test_next_id_from_live_cli_query(self, auth_client, test_olt):
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.get_next_available_onu_id.return_value = 7
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/next-id?olt_id={test_olt}&frame=1&slot=1&port=1')
            data = resp.get_json()
            assert resp.status_code == 200
            assert data['success'] is True
            assert data['onu_id'] == 7

    def test_next_id_falls_back_to_db_when_cli_unavailable(self, auth_client, test_olt):
        with app.app_context():
            db.session.add(ONU(olt_id=test_olt, frame=1, slot=1, port=1, onu_id=1, serial_number='SNX1'))
            db.session.commit()
        with patch('snmp_collector.create_cli_collector', side_effect=Exception('connect failed')):
            resp = auth_client.get(f'/api/onu/next-id?olt_id={test_olt}&frame=1&slot=1&port=1')
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['success'] is True
        assert data['onu_id'] == 2  # ID 1 already used on that port in the DB


class TestDuplicateSerialRejection:
    """The same physical modem (same serial) must not be registerable on two
    different slots — it was previously allowed with no check at all."""

    def test_rejects_same_serial_on_a_different_slot(self, auth_client, test_olt):
        with app.app_context():
            db.session.add(ONU(olt_id=test_olt, frame=1, slot=1, port=1, onu_id=5, serial_number='ZTEGDUPE001'))
            db.session.commit()
        resp = auth_client.post('/api/provision/unified', json={
            'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 2, 'onu_id': 1,
            'serial': 'ZTEGDUPE001', 'onu_type': 'ZTE-F609', 'tcont_profile': '1G',
            'services': [{'service_type': 'internet', 'vlan': 100}],
            'register_mode': 'telnet',
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert resp.status_code == 409
        assert data['success'] is False
        assert 'already registered' in data['message']

    def test_allows_reregistering_the_same_slot(self, auth_client, test_olt):
        """Re-sending the same serial onto its own existing slot (a normal
        re-register, e.g. after re-flashing) must NOT be blocked — only a
        genuinely different slot should be rejected."""
        with app.app_context():
            db.session.add(ONU(olt_id=test_olt, frame=1, slot=1, port=1, onu_id=5, serial_number='ZTEGSAME001', name='Old'))
            db.session.commit()
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc
            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 5,
                    'serial': 'ZTEGSAME001', 'onu_type': 'ZTE-F609', 'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'telnet',
                }, headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['success'] is True


class TestDbSyncOnSlotCollision:
    """If a slot already has a DB row for a different serial, registering a
    new serial there must update that row instead of silently doing nothing
    while the OLT-side command already succeeded."""

    def test_slot_collision_updates_existing_row_instead_of_skipping(self, auth_client, test_olt):
        with app.app_context():
            db.session.add(ONU(olt_id=test_olt, frame=1, slot=1, port=3, onu_id=9, serial_number='OLDSERIAL', name='OldName'))
            db.session.commit()
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc
            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 3, 'onu_id': 9,
                    'serial': 'NEWSERIAL', 'onu_type': 'ZTE-F609', 'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'telnet', 'name': 'NewName',
                }, headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['success'] is True
        with app.app_context():
            onu = ONU.query.filter_by(olt_id=test_olt, frame=1, slot=1, port=3, onu_id=9).first()
            assert onu is not None
            assert onu.serial_number == 'NEWSERIAL'
            assert onu.name == 'NewName'


class TestOptionalOdpAssignmentAtRegistration:
    """Optional odp_port_id at registration time — links the new ONU straight
    to an ODP port instead of requiring a separate manual step afterwards."""

    def _make_odp_port(self, olt_id):
        from models import FTTHOTB, FTTHODC, FTTHODP, FTTHODPPort
        otb = FTTHOTB(name='OTB-Reg', total_cores=4)
        db.session.add(otb); db.session.commit()
        odc = FTTHODC(name='ODC-Reg', otb_id=otb.id, otb_core_number=1, total_cores=4)
        db.session.add(odc); db.session.commit()
        odp = FTTHODP(name='ODP-Reg', odc_id=odc.id, odc_core_number=1, total_ports=4)
        db.session.add(odp); db.session.commit()
        port = FTTHODPPort(odp_id=odp.id, port_number=1, status='available')
        db.session.add(port); db.session.commit()
        return port.id

    def test_provision_unified_links_odp_port_for_new_onu(self, auth_client, test_olt):
        with app.app_context():
            port_id = self._make_odp_port(test_olt)

        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc
            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 5, 'onu_id': 1,
                    'serial': 'ZTEGODP0001', 'onu_type': 'ZTE-F609', 'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'telnet', 'odp_port_id': port_id,
                }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True

        with app.app_context():
            from models import FTTHODPPort
            onu = ONU.query.filter_by(olt_id=test_olt, frame=1, slot=1, port=5, onu_id=1).first()
            port = db.session.get(FTTHODPPort, port_id)
            assert onu is not None
            assert port.onu_id == onu.id
            assert port.status == 'used'

    def test_provision_unified_without_odp_port_id_leaves_port_untouched(self, auth_client, test_olt):
        """odp_port_id is optional — omitting it must not error or touch any port."""
        with app.app_context():
            port_id = self._make_odp_port(test_olt)

        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc
            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 6, 'onu_id': 1,
                    'serial': 'ZTEGODP0002', 'onu_type': 'ZTE-F609', 'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'telnet',
                }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True

        with app.app_context():
            from models import FTTHODPPort
            port = db.session.get(FTTHODPPort, port_id)
            assert port.onu_id is None
            assert port.status == 'available'

    def test_provision_unified_odp_port_displaces_previous_occupant(self, auth_client, test_olt):
        """Assigning an already-occupied port to a new ONU frees the old one —
        a port holds at most one ONU, same rule as the manual assign action."""
        with app.app_context():
            port_id = self._make_odp_port(test_olt)
            old_onu = ONU(olt_id=test_olt, frame=1, slot=1, port=7, onu_id=1, serial_number='OLDOCCUPANT')
            db.session.add(old_onu); db.session.commit()
            from models import FTTHODPPort
            port = db.session.get(FTTHODPPort, port_id)
            port.onu_id = old_onu.id
            port.status = 'used'
            db.session.commit()
            old_onu_id = old_onu.id

        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.register_unified.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc
            with patch('routes_onu._auto_sync_olt'), patch('routes_onu._auto_write_config'):
                resp = auth_client.post('/api/provision/unified', json={
                    'olt_id': test_olt, 'frame': 1, 'slot': 1, 'port': 8, 'onu_id': 1,
                    'serial': 'ZTEGODP0003', 'onu_type': 'ZTE-F609', 'tcont_profile': '1G',
                    'services': [{'service_type': 'internet', 'vlan': 100}],
                    'register_mode': 'telnet', 'odp_port_id': port_id,
                }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True

        with app.app_context():
            from models import FTTHODPPort
            new_onu = ONU.query.filter_by(olt_id=test_olt, frame=1, slot=1, port=8, onu_id=1).first()
            port = db.session.get(FTTHODPPort, port_id)
            old_onu_reloaded = db.session.get(ONU, old_onu_id)
            assert port.onu_id == new_onu.id  # displaced the old occupant
            assert old_onu_reloaded.odp_port is None  # old ONU no longer linked to any port


# ==================== CLI Injection Prevention ====================

class TestCLIInjectionPrevention:
    """SimpleTelnet.write()/SimpleSSH.write() must strip embedded CR/LF/control
    bytes so a value concatenated into a command string upstream (e.g. an ONU
    name or description field from the API) cannot inject additional CLI
    commands into an already-privileged OLT session."""

    def test_telnet_write_strips_embedded_newline(self):
        from telnet_client import SimpleTelnet

        tn = SimpleTelnet('127.0.0.1')
        tn.sock = MagicMock()
        tn.write('name evil\nusername backdoor password x123 level 15\n')

        sent = tn.sock.sendall.call_args[0][0]
        # Exactly one line terminator (the trailing one write() manages itself) —
        # the injected text can no longer start its own CLI command line.
        assert sent.count(b'\n') == 1, f"expected exactly one line terminator, got: {sent!r}"
        assert b'\nusername backdoor' not in sent
        assert sent == b'name evilusername backdoor password x123 level 15\r\n'

    def test_telnet_write_strips_bare_carriage_return(self):
        from telnet_client import SimpleTelnet

        tn = SimpleTelnet('127.0.0.1')
        tn.sock = MagicMock()
        tn.write('description foo\rexit\r')

        sent = tn.sock.sendall.call_args[0][0]
        assert b'\r' not in sent[:-2]  # only the trailing \r\n terminator may remain

    def test_ssh_write_strips_embedded_newline(self):
        from telnet_client import SimpleSSH

        ssh = SimpleSSH('127.0.0.1')
        ssh.shell = MagicMock()
        ssh.write('name evil\nusername backdoor password x123 level 15\n')

        sent = ssh.shell.send.call_args[0][0]
        assert sent.count(b'\n') == 1
        assert b'\nusername backdoor' not in sent

    def test_telnet_write_normal_command_unaffected(self):
        """A well-formed single-line command must pass through unchanged."""
        from telnet_client import SimpleTelnet

        tn = SimpleTelnet('127.0.0.1')
        tn.sock = MagicMock()
        tn.write('interface gpon-onu_1/1/1:1\n')

        sent = tn.sock.sendall.call_args[0][0]
        assert sent == b'interface gpon-onu_1/1/1:1\r\n'


class TestOrphanCleanupOnDelete:
    """Deleting an OLT/user must not leave orphaned rows in related tables
    (regression test for the missing cleanup entries found in audit)."""

    def test_delete_olt_cleans_up_config_backup_and_metric_history(self, auth_client, test_olt):
        from models import OLTConfigBackup, MetricHistory, TrafficLogHourly, MaintenanceWindow
        from datetime import datetime, timezone

        with app.app_context():
            db.session.add(OLTConfigBackup(
                olt_id=test_olt, config_text='interface x', config_size=12,
                backup_type='manual', status='success',
            ))
            db.session.add(MetricHistory(
                olt_id=test_olt, metric_type='olt_cpu', value=42.0,
                recorded_at=datetime.now(timezone.utc),
            ))
            db.session.add(TrafficLogHourly(
                olt_id=test_olt, port_type='uplink', port_name='xgei_1/1/1',
                hour_start=datetime.now(timezone.utc),
            ))
            db.session.add(MaintenanceWindow(
                olt_id=test_olt,
                start_time=datetime.now(timezone.utc), end_time=datetime.now(timezone.utc),
            ))
            db.session.commit()

        resp = auth_client.delete(f'/api/olt/{test_olt}', headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True

        with app.app_context():
            assert OLTConfigBackup.query.filter_by(olt_id=test_olt).count() == 0
            assert MetricHistory.query.filter_by(olt_id=test_olt).count() == 0
            assert TrafficLogHourly.query.filter_by(olt_id=test_olt).count() == 0
            assert MaintenanceWindow.query.filter_by(olt_id=test_olt).count() == 0

    def test_delete_user_unassigns_technician_from_onus(self, auth_client, test_olt):
        from models import Role, User, ONU

        with app.app_context():
            role = Role.query.filter_by(name='Full Access').first()
            tech = User(username='tech1', full_name='Technician One', role_id=role.id)
            tech.set_password('tech12345')
            db.session.add(tech)
            db.session.flush()
            tech_id = tech.id

            onu = ONU(
                olt_id=test_olt, serial_number='ZTEGCTEST01', frame=1, slot=1, port=1, onu_id=1,
                technician_id=tech_id,
            )
            db.session.add(onu)
            db.session.commit()
            onu_id = onu.id

        resp = auth_client.delete(f'/api/user/{tech_id}', headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True

        with app.app_context():
            onu = db.session.get(ONU, onu_id)
            assert onu.technician_id is None


class TestCLISecretMaskingHelper:
    """_mask_cli_secrets() redacts password/secret values before they're logged."""

    def test_masks_pppoe_password(self):
        from telnet_client import _mask_cli_secrets

        cmd = 'pppoe 2 nat enable user bob password hunter2'
        masked = _mask_cli_secrets(cmd)
        assert 'hunter2' not in masked
        assert 'password ***' in masked
        assert 'user bob' in masked  # username is not a secret, stays visible

    def test_masks_password_followed_by_more_args(self):
        from telnet_client import _mask_cli_secrets

        cmd = 'wan-ip 1 mode pppoe username bob password hunter2 vlan-profile p1 host 1'
        masked = _mask_cli_secrets(cmd)
        assert 'hunter2' not in masked
        assert 'vlan-profile p1 host 1' in masked

    def test_masks_acs_password(self):
        from telnet_client import _mask_cli_secrets

        cmd = 'tr069-mgmt 1 acs http://acs.example password s3cret'
        assert 's3cret' not in _mask_cli_secrets(cmd)

    def test_leaves_password_free_command_unchanged(self):
        from telnet_client import _mask_cli_secrets

        cmd = 'interface gpon-onu_1/1/1:1'
        assert _mask_cli_secrets(cmd) == cmd


class TestOltBackupDownloadPermission:
    """Downloading an OLT's full running-config backup must require
    settings_ip_olts, not just being logged in (regression test — this
    endpoint used to be @login_required only, exposing VLAN plans, WAN
    topology, and ACS URLs to any authenticated user of any role)."""

    def test_viewer_without_permission_cannot_download_backup(self, auth_client, test_olt):
        from models import Role, User, OLTConfigBackup

        with app.app_context():
            viewer_role = Role(name='BackupDownloadViewer', permissions='')
            db.session.add(viewer_role)
            viewer = User(username='backupviewer', full_name='Backup Viewer', role=viewer_role)
            viewer.set_password('viewer12345')
            db.session.add(viewer)
            backup = OLTConfigBackup(
                olt_id=test_olt, config_text='interface x\nvlan 100',
                config_size=20, backup_type='manual', status='success',
            )
            db.session.add(backup)
            db.session.commit()
            backup_id = backup.id

        auth_client.post('/api/auth/logout', headers={'X-Requested-With': 'XMLHttpRequest'})
        auth_client.post('/api/auth/login', json={'username': 'backupviewer', 'password': 'viewer12345'})
        resp = auth_client.get(f'/api/olt/{test_olt}/backup/{backup_id}/download')
        assert resp.status_code == 403

    def test_admin_with_permission_can_download_backup(self, auth_client, test_olt):
        from models import OLTConfigBackup

        with app.app_context():
            backup = OLTConfigBackup(
                olt_id=test_olt, config_text='interface x\nvlan 100',
                config_size=20, backup_type='manual', status='success',
            )
            db.session.add(backup)
            db.session.commit()
            backup_id = backup.id

        resp = auth_client.get(f'/api/olt/{test_olt}/backup/{backup_id}/download')
        assert resp.status_code == 200


class TestOtbPortDiagram:
    """OTB/ODF per-port naming — regression tests for the port diagram feature."""

    def test_create_otb_auto_creates_ports_matching_total_cores(self, auth_client):
        resp = auth_client.post('/api/ftth/otb', json={
            'name': 'OTB-Test', 'type': 'otb', 'total_cores': 6,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        otb_id = resp.get_json()['item']['id']

        resp = auth_client.get(f'/api/ftth/otb/{otb_id}/ports')
        assert resp.status_code == 200
        ports = resp.get_json()['ports']
        assert len(ports) == 6
        assert [p['port_number'] for p in ports] == [1, 2, 3, 4, 5, 6]
        assert all(p['status'] == 'available' and p['label'] == '' for p in ports)

    def test_update_port_label(self, auth_client):
        resp = auth_client.post('/api/ftth/otb', json={
            'name': 'OTB-Label', 'total_cores': 4,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        otb_id = resp.get_json()['item']['id']
        ports = auth_client.get(f'/api/ftth/otb/{otb_id}/ports').get_json()['ports']
        port_id = ports[0]['id']

        resp = auth_client.put(f'/api/ftth/otb-port/{port_id}', json={
            'label': 'Ruko Blok A', 'description': 'Downtown cluster',
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['port']['label'] == 'Ruko Blok A'

        ports = auth_client.get(f'/api/ftth/otb/{otb_id}/ports').get_json()['ports']
        assert ports[0]['label'] == 'Ruko Blok A'
        assert ports[0]['description'] == 'Downtown cluster'

    def test_increasing_total_cores_adds_ports_without_duplicating(self, auth_client):
        resp = auth_client.post('/api/ftth/otb', json={
            'name': 'OTB-Grow', 'total_cores': 4,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        otb_id = resp.get_json()['item']['id']
        ports = auth_client.get(f'/api/ftth/otb/{otb_id}/ports').get_json()['ports']
        port_id = ports[0]['id']
        auth_client.put(f'/api/ftth/otb-port/{port_id}', json={'label': 'Keep Me'},
                         headers={'X-Requested-With': 'XMLHttpRequest'})

        resp = auth_client.put(f'/api/ftth/otb/{otb_id}', json={'total_cores': 8},
                                headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200

        ports = auth_client.get(f'/api/ftth/otb/{otb_id}/ports').get_json()['ports']
        assert len(ports) == 8
        assert [p['port_number'] for p in ports] == list(range(1, 9))
        assert ports[0]['label'] == 'Keep Me'  # not clobbered by the resize

    def test_backfill_ports_for_otb_created_before_this_feature(self, auth_client):
        """An OTB row with no FTTHOTBPort rows yet (pre-existing data) should
        self-heal on first GET instead of returning an empty port list."""
        from models import db, FTTHOTB
        with app.app_context():
            o = FTTHOTB(name='OTB-Legacy', total_cores=3)
            db.session.add(o)
            db.session.commit()
            otb_id = o.id

        resp = auth_client.get(f'/api/ftth/otb/{otb_id}/ports')
        assert resp.status_code == 200
        ports = resp.get_json()['ports']
        assert len(ports) == 3

    def test_port_status_reflects_connected_odc(self, auth_client):
        resp = auth_client.post('/api/ftth/otb', json={
            'name': 'OTB-Link', 'total_cores': 2,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        otb_id = resp.get_json()['item']['id']

        resp = auth_client.post('/api/ftth/odc', json={
            'name': 'ODC-1', 'otb_id': otb_id, 'otb_core_number': 1, 'total_cores': 4,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200

        ports = auth_client.get(f'/api/ftth/otb/{otb_id}/ports').get_json()['ports']
        p1 = next(p for p in ports if p['port_number'] == 1)
        p2 = next(p for p in ports if p['port_number'] == 2)
        assert p1['status'] == 'used' and p1['odc_name'] == 'ODC-1'
        assert p2['status'] == 'available' and p2['odc_id'] is None

    def test_viewer_cannot_rename_port(self, auth_client):
        resp = auth_client.post('/api/ftth/otb', json={
            'name': 'OTB-Perm', 'total_cores': 2,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        otb_id = resp.get_json()['item']['id']
        port_id = auth_client.get(f'/api/ftth/otb/{otb_id}/ports').get_json()['ports'][0]['id']

        from models import Role, User
        with app.app_context():
            role = Role(name='OtbViewer', permissions='')
            db.session.add(role)
            viewer = User(username='otbviewer', full_name='Viewer', role=role)
            viewer.set_password('viewer12345')
            db.session.add(viewer)
            db.session.commit()

        auth_client.post('/api/auth/logout', headers={'X-Requested-With': 'XMLHttpRequest'})
        auth_client.post('/api/auth/login', json={'username': 'otbviewer', 'password': 'viewer12345'})
        resp = auth_client.put(f'/api/ftth/otb-port/{port_id}', json={'label': 'Hacked'},
                                headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 403


# ==================== ONU Live Detail — Transient CLI Failure ====================
# ViewOnu's "Refresh Live" was reported to sometimes blank out the service
# config that was showing fine a moment ago. Root cause: collect_onu_detail()
# returns {} when the OLT's Telnet/SSH session is busy or times out, and the
# endpoint returned that as 'success: true' with no way for the frontend to
# tell a failed refresh apart from "this ONU genuinely has no config".

class TestOnuLiveDetailTransientFailure:
    def _make_onu(self, olt_id):
        with app.app_context():
            onu = ONU(olt_id=olt_id, frame=1, slot=1, port=1, onu_id=1, serial_number='ZTEGLIVE001')
            db.session.add(onu)
            db.session.commit()
            return onu.id

    def test_successful_collect_has_no_error(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.return_value = {
                'name': 'Customer A', 'services': ['service-port 1 vport 1'],
                'wan_services': {'service1': {'mode': 'pppoe'}},
            }
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/{onu_id}/live-detail')
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['success'] is True
        assert data['live_detail_error'] is None
        assert data['live_detail']['name'] == 'Customer A'

    def test_busy_cli_connection_reports_error_not_empty_success(self, auth_client, test_olt):
        """collect_onu_detail returning {} (Telnet/SSH couldn't connect) must
        surface as live_detail_error, not silently as an empty-but-'successful'
        live_detail — that's what let the frontend blank out good data."""
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.return_value = {}
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/{onu_id}/live-detail')
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['live_detail'] is None
        assert data['live_detail_error']
        assert 'busy' in data['live_detail_error'].lower() or 'timed out' in data['live_detail_error'].lower()

    def test_collect_exception_reports_error(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.side_effect = Exception('connection reset')
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/{onu_id}/live-detail')
        data = resp.get_json()
        assert resp.status_code == 200
        assert data['live_detail'] is None
        assert data['live_detail_error']
        assert 'connection reset' in data['live_detail_error']


# ==================== ONU Live Detail — Serializes With Sync Lock ====================
# collect_onu_detail() opens its own telnet session and sends 10+ sequential
# commands to the OLT. auto_sync / manual sync already serialize their own
# telnet access to a given OLT via sync_lock (acquire_sync_lock/
# release_sync_lock), but a live "View ONU" page refresh used to open its
# own session with no coordination at all — letting it run concurrently
# with an in-progress sync, which is a plausible source of the OLT
# interleaving/delaying responses across the two sessions. The endpoint now
# takes the same per-OLT lock around its own collect_onu_detail() call.

class TestOnuLiveDetailSyncLock:
    def _make_onu(self, olt_id):
        with app.app_context():
            onu = ONU(olt_id=olt_id, frame=1, slot=1, port=1, onu_id=1, serial_number='ZTEGLIVE002')
            db.session.add(onu)
            db.session.commit()
            return onu.id

    def test_lock_acquired_and_released_around_collect(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli, \
             patch('sync_lock.acquire_sync_lock') as mock_acquire, \
             patch('sync_lock.release_sync_lock') as mock_release:
            mock_acquire.return_value = 'token-123'
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.return_value = {'name': 'Customer B'}
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/{onu_id}/live-detail')

        assert resp.status_code == 200
        mock_acquire.assert_called_once_with(test_olt, timeout=5)
        mock_release.assert_called_once_with(test_olt, 'token-123')

    def test_lock_released_even_if_collect_raises(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli, \
             patch('sync_lock.acquire_sync_lock') as mock_acquire, \
             patch('sync_lock.release_sync_lock') as mock_release:
            mock_acquire.return_value = 'token-456'
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.side_effect = Exception('boom')
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/{onu_id}/live-detail')

        assert resp.status_code == 200
        mock_release.assert_called_once_with(test_olt, 'token-456')

    def test_proceeds_without_lock_when_sync_in_progress(self, auth_client, test_olt):
        """If a sync is actively holding the lock, the fetch still proceeds
        (better than blocking the page indefinitely) rather than failing —
        acquire returning None must not stop collect_onu_detail from running,
        and release must not be called for a lock we never held."""
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli, \
             patch('sync_lock.acquire_sync_lock') as mock_acquire, \
             patch('sync_lock.release_sync_lock') as mock_release:
            mock_acquire.return_value = None
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.return_value = {'name': 'Customer C'}
            mock_cli.return_value = mock_tc
            resp = auth_client.get(f'/api/onu/{onu_id}/live-detail')

        data = resp.get_json()
        assert resp.status_code == 200
        assert data['live_detail']['name'] == 'Customer C'
        mock_tc.collect_onu_detail.assert_called_once()
        mock_release.assert_not_called()


# ==================== Factory Reset — Keep OLT Config ====================
# restore-factory-keep sends only the OMCI 'restore factory' to the ONU —
# the OLT-side interface config (tcont/gemport/service-port) and the
# pon-onu-mng section stay intact, so the OLT re-provisions the ONU via
# OMCI when it re-registers. Only the targeted ONU is affected.

class TestRestoreFactoryKeepConfig:
    def _make_onu(self, olt_id):
        with app.app_context():
            onu = ONU(olt_id=olt_id, frame=1, slot=1, port=1, onu_id=6,
                      serial_number='ZTEGKCFG01', pppoe='user@test', card='')
            db.session.add(onu)
            db.session.commit()
            return onu.id

    def test_calls_keep_config_method_and_does_not_wipe_db(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.restore_factory_keep_config_onu.return_value = (True, 'OK')
            mock_cli.return_value = mock_tc
            resp = auth_client.post(f'/api/onu/{onu_id}/action',
                                    json={'action': 'restore-factory-keep'},
                                    headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert data['success'] is True
        mock_tc.restore_factory_keep_config_onu.assert_called_once_with(1, 1, 1, 6, is_epon=False)
        # DB service fields must NOT be cleared — OLT still holds the config
        # and will push it back to the ONU on re-registration.
        with app.app_context():
            assert db.session.get(ONU, onu_id).pppoe == 'user@test'

    def test_cli_error_propagates(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.restore_factory_keep_config_onu.return_value = (False, 'CLI error: no such onu')
            mock_cli.return_value = mock_tc
            resp = auth_client.post(f'/api/onu/{onu_id}/action',
                                    json={'action': 'restore-factory-keep'},
                                    headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert data['success'] is False


# ==================== ONU Live Detail — actual type tersimpan ====================

class TestOnuLiveDetailActualType:
    def _make_onu(self, olt_id, actual=''):
        with app.app_context():
            onu = ONU(olt_id=olt_id, frame=1, slot=1, port=1, onu_id=7,
                      serial_number='ZTEGTYPE007', actual_type=actual)
            db.session.add(onu)
            db.session.commit()
            return onu.id

    def _refresh(self, auth_client, onu_id, detail):
        with patch('snmp_collector.create_cli_collector') as mock_cli:
            mock_tc = MagicMock()
            mock_tc.collect_onu_detail.return_value = detail
            mock_cli.return_value = mock_tc
            return auth_client.get(f'/api/onu/{onu_id}/live-detail')

    def test_actual_type_saved_from_live(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt)
        assert self._refresh(auth_client, onu_id, {'actual_type': 'F670L'}).status_code == 200
        with app.app_context():
            assert db.session.get(ONU, onu_id).actual_type == 'F670L'

    def test_actual_type_updated_when_changed(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt, actual='F609')
        self._refresh(auth_client, onu_id, {'actual_type': 'HG8145V5'})
        with app.app_context():
            assert db.session.get(ONU, onu_id).actual_type == 'HG8145V5'

    def test_vendor_name_not_saved_as_type(self, auth_client, test_olt):
        onu_id = self._make_onu(test_olt, actual='F609')
        self._refresh(auth_client, onu_id, {'actual_type': 'ZTE'})
        with app.app_context():
            assert db.session.get(ONU, onu_id).actual_type == 'F609'


class TestRefreshSignalSnmp:
    """refresh-signal memakai community/port OLT dan berhenti bila OLT diam."""

    def test_silent_olt_fails_with_configured_community(self, auth_client, test_olt):
        from models import OLT
        with app.app_context():
            olt = db.session.get(OLT, test_olt)
            olt.snmp_community = 'uji-baca'
            olt.snmp_port = 1161
            db.session.commit()
        calls = []

        class Silent:
            def __init__(self, *a):
                pass

            async def next(self, community, host, port, *a, **kw):
                calls.append((community, port))
                return 'requestTimedOut', 0, 0, []

            def close(self):
                pass

        with patch('pysnmp.hlapi.v1arch.asyncio.Slim', Silent):
            resp = auth_client.post(f'/api/olt/{test_olt}/refresh-signal',
                                    headers={'X-Requested-With': 'XMLHttpRequest'})
        data = resp.get_json()
        assert data['success'] is False and 'tidak menjawab' in data['message'], data
        assert set(calls) == {('uji-baca', 1161)}
        assert len(calls) <= 12


class TestCopyConfigRefusal:
    """copy-config tidak menghitung atau menyimpan item yang ditolak OLT."""

    def test_refused_command_is_not_counted(self, auth_client, test_olt):
        from models import ONUVlan
        with app.app_context():
            source = OLT(name='Sumber-OLT', ip_address='192.168.1.2')
            db.session.add(source)
            db.session.commit()
            source_id = source.id
            db.session.add_all([ONUVlan(olt_id=source_id, vlan_id=3001, vlan_name='uji'),
                                ONUVlan(olt_id=source_id, vlan_id=3002, vlan_name='tolak')])
            target = db.session.get(OLT, test_olt)
            target.cli_username = 'uji'
            target.cli_password = '-'.join(('uji', 'telnet'))
            db.session.commit()
        collector = MagicMock()
        collector._send_cmd_check.side_effect = lambda tn, command, **kw: (
            ('', '%Error 1: ditolak') if 'tolak' in command else ('', None))
        with patch('snmp_collector.create_cli_collector', return_value=collector):
            resp = auth_client.post('/api/olt/copy-config', headers={'X-Requested-With': 'XMLHttpRequest'},
                                    json={'source_olt_id': source_id, 'target_olt_id': test_olt})
        data = resp.get_json()
        assert data['copied']['vlans'] == 1, data
        assert data['errors'] == ['VLAN 3002: %Error 1: ditolak']
        with app.app_context():
            assert [v.vlan_id for v in ONUVlan.query.filter_by(olt_id=test_olt)] == [3001]


class TestReportPdfPages:
    """Kaki laporan PDF tidak membuka halaman tambahan."""

    def test_short_report_is_one_page(self, auth_client, test_olt):
        import re
        resp = auth_client.get('/api/reports/inventory.pdf')
        assert resp.status_code == 200
        assert len(re.findall(rb'/Type /Page\b', resp.data)) == 1


class TestMigrateOnu:
    """Migrasi: penolakan OLT terdeteksi, dan service ONU tidak ditambah."""

    class Fake:
        def __init__(self, reject=''):
            self.reject, self.sent, self.last = reject, [], ''

        def write(self, data):
            self.last = data.strip()
            self.sent.append(self.last)

        def read_until(self, *args, **kwargs):
            out = '%Error 1: ditolak\r\n' if self.last == self.reject else ''
            return f'{self.last}\r\n{out}ZXAN#'.encode()

        def close(self):
            pass

    def collector(self, fake):
        from telnet_client import TelnetCollector
        tc = TelnetCollector('192.0.2.1', 'uji', '-'.join(('uji', 'telnet')))
        tc._connect = lambda: fake
        return tc

    def test_register_reports_refusal(self):
        command = 'onu 7 type F670L sn ZTEGAAAA0001'
        ok, msg = self.collector(self.Fake(reject=command)).register_onu(1, 2, 3, 7, 'F670L', 'ZTEGAAAA0001')
        assert not ok and 'ditolak' in msg
        ok, _ = self.collector(self.Fake()).register_onu(1, 2, 3, 7, 'F670L', 'ZTEGAAAA0001')
        assert ok

    def test_name_only_without_service(self):
        fake = self.Fake()
        ok, _ = self.collector(fake).set_onu_name(1, 2, 3, 7, name='budi', description='rumah')
        assert ok and 'name budi' in fake.sent and 'description rumah' in fake.sent
        assert not [c for c in fake.sent if c.startswith(('tcont', 'gemport', 'service-port'))]
