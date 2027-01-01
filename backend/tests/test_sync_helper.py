"""Tests for sync_helper.save_sync_result — specifically the light-sync path,
where a partial SNMP walk (some concurrent bulk-walks in
snmp_core.py:_collect_onus_light_async time out while others don't) can
return far fewer ONUs than actually exist on the OLT.

Run with: py -3 -m pytest tests/test_sync_helper.py -v
"""
import os
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app, db
from models import OLT, ONU, OLTSyncStatus

app.config['TESTING'] = True


@pytest.fixture
def db_ctx():
    import tempfile
    from sqlalchemy import create_engine as _create_engine

    _tmpdb = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    _tmpdb.close()
    _test_engine = _create_engine(f'sqlite:///{_tmpdb.name}')

    with app.app_context():
        _orig_engine = db.engines.get(None)
        db.engines[None] = _test_engine
        db.create_all()
        yield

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


class TestLightSyncPartialWalk:
    def test_missed_onus_kept_and_counted_in_totals(self, db_ctx):
        """3 ONUs already in DB; a light-sync result only reports 1 of them
        (simulating a partial SNMP walk). The other 2 must not be deleted
        (existing protection) AND olt.total_onu must still be 3, not 1."""
        from sync_helper import save_sync_result

        with app.app_context():
            olt = OLT(name='Partial-Walk-OLT', ip_address='10.9.9.9', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()

            onus = [
                ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=1, onu_index=110101,
                    serial_number='ZTEGA001', status='online'),
                ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=2, onu_index=110102,
                    serial_number='ZTEGA002', status='los'),
                ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=3, onu_index=110103,
                    serial_number='ZTEGA003', status='offline'),
            ]
            db.session.add_all(onus)
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            olt_id = olt.id

            # Partial light-sync result: only the first ONU came back (its
            # status flips to 'online' — should still register that update).
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [{
                    'onu_index': 110101, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial_number': 'ZTEGA001', 'name': 'Cust A', 'status': 'online',
                    'oper_state': 1, 'reg_status': 1,
                }],
            }
            onu_count, stale_count = save_sync_result(olt, result, sync, light=True)
            db.session.commit()

            reloaded = db.session.get(OLT, olt_id)
            all_onus = ONU.query.filter_by(olt_id=olt_id).all()

        assert stale_count == 0  # light mode never deletes
        assert len(all_onus) == 3  # all 3 rows still present
        assert reloaded.total_onu == 3  # not 1 — the fix under test
        # The 2 missed ONUs keep their last-known status (los + offline);
        # the 1 seen ONU is now online. So online=1, los=1, offline=1.
        assert reloaded.online_onu == 1
        assert reloaded.los_onu == 1
        assert reloaded.offline_onu == 1

    def test_full_sync_still_deletes_stale_onus(self, db_ctx):
        """Sanity check the fix didn't touch full-sync behavior: a full sync
        (light=False) still deletes ONUs missing from the result."""
        from sync_helper import save_sync_result

        with app.app_context():
            olt = OLT(name='Full-Sync-OLT', ip_address='10.9.9.10', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()
            db.session.add(ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=1,
                                onu_index=110201, serial_number='ZTEGB001', status='online'))
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            olt_id = olt.id

            result = {'system': {}, 'snmp_ok': True, 'telnet_ok': True, 'onus': []}
            onu_count, stale_count = save_sync_result(olt, result, sync, light=False)
            db.session.commit()

            remaining = ONU.query.filter_by(olt_id=olt_id).count()
            reloaded = db.session.get(OLT, olt_id)

        assert stale_count == 1
        assert remaining == 0
        assert reloaded.total_onu == 0


class TestFullSyncPartialWalk:
    """A full sync (light=False) does more work per ONU than a light sync
    (CLI enrichment on top of SNMP), so it's at least as exposed to the same
    per-batch timeouts light mode already guards against — more so on a
    large OLT (500+ ONUs, per a real user report). Before this fix, a full
    sync that only partially completed its collection (for any reason — a
    walk timeout, a network blip, an overloaded OLT) had its "missing" ONUs
    unconditionally deleted, silently wiping out perfectly-online ONUs the
    walk simply didn't reach in time on a single unlucky cycle."""

    def _make_olt_with_onus(self, name, ip, count):
        olt = OLT(name=name, ip_address=ip, vendor='ZTE', model='C320')
        db.session.add(olt)
        db.session.commit()
        for i in range(1, count + 1):
            db.session.add(ONU(
                olt_id=olt.id, frame=1, slot=1, port=1, onu_id=i,
                onu_index=110000 + i, serial_number=f'ZTEGC{i:04d}', status='online',
            ))
        sync = OLTSyncStatus(olt_id=olt.id)
        db.session.add(sync)
        db.session.commit()
        return olt, sync

    def test_dramatically_short_full_sync_result_skips_deletion(self, db_ctx):
        """500 ONUs known from before; this full-sync result only found 50
        of them (a walk that gave up ~90% of the way through). None of the
        450 missing ones should be deleted — and the OLT's total_onu tile
        must still reflect all 500, not 50."""
        from sync_helper import save_sync_result

        with app.app_context():
            olt, sync = self._make_olt_with_onus('Big-OLT-Partial', '10.9.9.20', 500)
            olt_id = olt.id

            # Only the first 50 ONUs came back in this (partial) full sync.
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': True,
                'onus': [
                    {'onu_index': 110000 + i, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': i,
                     'serial_number': f'ZTEGC{i:04d}', 'name': '', 'status': 'online',
                     'oper_state': 1, 'reg_status': 1}
                    for i in range(1, 51)
                ],
            }
            onu_count, stale_count = save_sync_result(olt, result, sync, light=False)
            db.session.commit()

            remaining = ONU.query.filter_by(olt_id=olt_id).count()
            reloaded = db.session.get(OLT, olt_id)

        assert stale_count == 0, "partial full-sync result must not delete the ONUs it missed"
        assert remaining == 500
        assert reloaded.total_onu == 500

    def test_dramatically_short_full_sync_logs_warning(self, db_ctx, caplog):
        from sync_helper import save_sync_result
        import logging

        with app.app_context():
            olt, sync = self._make_olt_with_onus('Big-OLT-Warn', '10.9.9.21', 500)
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': True,
                'onus': [
                    {'onu_index': 110000 + i, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': i,
                     'serial_number': f'ZTEGC{i:04d}', 'name': '', 'status': 'online',
                     'oper_state': 1, 'reg_status': 1}
                    for i in range(1, 51)
                ],
            }
            with caplog.at_level(logging.WARNING):
                save_sync_result(olt, result, sync, light=False)

        assert any('partial walk' in r.message for r in caplog.records)

    def test_genuine_small_scale_removal_still_works(self, db_ctx):
        """A small OLT (below the 20-ONU threshold) losing a handful of ONUs
        in one pass is very plausibly real (someone unplugged a unit) —
        must still delete normally, not get treated as a partial walk."""
        from sync_helper import save_sync_result

        with app.app_context():
            olt, sync = self._make_olt_with_onus('Small-OLT', '10.9.9.22', 5)
            olt_id = olt.id
            # Only 2 of the 5 ONUs still respond — plausible for a small OLT.
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': True,
                'onus': [
                    {'onu_index': 110001, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                     'serial_number': 'ZTEGC0001', 'name': '', 'status': 'online',
                     'oper_state': 1, 'reg_status': 1},
                    {'onu_index': 110002, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 2,
                     'serial_number': 'ZTEGC0002', 'name': '', 'status': 'online',
                     'oper_state': 1, 'reg_status': 1},
                ],
            }
            onu_count, stale_count = save_sync_result(olt, result, sync, light=False)
            db.session.commit()
            remaining = ONU.query.filter_by(olt_id=olt_id).count()

        assert stale_count == 3
        assert remaining == 2

    def test_mildly_lower_count_still_deletes_normally(self, db_ctx):
        """500 known, 480 found this round (a handful of ONUs genuinely
        went offline/were removed) — well within the "this looks like a
        real, not a partial walk" range, so normal deletion still applies."""
        from sync_helper import save_sync_result

        with app.app_context():
            olt, sync = self._make_olt_with_onus('Big-OLT-Mild', '10.9.9.23', 500)
            olt_id = olt.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': True,
                'onus': [
                    {'onu_index': 110000 + i, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': i,
                     'serial_number': f'ZTEGC{i:04d}', 'name': '', 'status': 'online',
                     'oper_state': 1, 'reg_status': 1}
                    for i in range(1, 481)
                ],
            }
            onu_count, stale_count = save_sync_result(olt, result, sync, light=False)
            db.session.commit()
            remaining = ONU.query.filter_by(olt_id=olt_id).count()

        assert stale_count == 20
        assert remaining == 480


class TestUnknownStatusPreservesPrevious:
    """When the SNMP oper_state walk is incomplete, ONUs missing from the
    walk get status='unknown' from snmp_core. save_sync_result must preserve
    their previous status instead of flipping them to 'offline'."""

    def test_unknown_preserves_online(self, db_ctx):
        """ONU was 'online' in DB; sync reports 'unknown' → stays 'online'."""
        from sync_helper import save_sync_result
        with app.app_context():
            olt = OLT(name='Unknown-OLT', ip_address='10.9.9.11', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()
            db.session.add(ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=1,
                              onu_index=110301, serial_number='ZTEGC001', status='online'))
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            olt_id = olt.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [{
                    'onu_index': 110301, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial_number': 'ZTEGC001', 'name': 'Cust C', 'status': 'unknown',
                    'oper_state': 0, 'reg_status': 0,
                }],
            }
            save_sync_result(olt, result, sync, light=True)
            db.session.commit()
            onu = ONU.query.filter_by(olt_id=olt_id).first()
            reloaded = db.session.get(OLT, olt_id)
        assert onu.status == 'online'  # preserved, not flipped to offline
        assert reloaded.online_onu == 1  # still counted as online

    def test_known_offline_still_updates(self, db_ctx):
        """When oper_state IS present and shows offline, status still
        updates normally — the 'unknown' guard only applies to missing data."""
        from sync_helper import save_sync_result
        with app.app_context():
            olt = OLT(name='Known-Offline-OLT', ip_address='10.9.9.12', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()
            db.session.add(ONU(olt_id=olt.id, frame=1, slot=1, port=1, onu_id=1,
                              onu_index=110401, serial_number='ZTEGD001', status='online'))
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            olt_id = olt.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [{
                    'onu_index': 110401, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial_number': 'ZTEGD001', 'name': 'Cust D', 'status': 'los',
                    'oper_state': 2, 'reg_status': 0,
                }],
            }
            save_sync_result(olt, result, sync, light=True)
            db.session.commit()
            onu = ONU.query.filter_by(olt_id=olt_id).first()
        assert onu.status == 'los'  # real status update, not preserved


class TestSameSerialDedupe:
    """An OLT can report the same physical ONU at two positions — e.g. it was
    re-registered on another PON port while the old authorization entry still
    exists (observed live on HiOSO HA7304V: same MAC at 1/1/3:3 online and
    1/1/4:34 los). On a fresh install this produced "double" ONU rows."""

    def _mk_olt(self, name, ip):
        olt = OLT(name=name, ip_address=ip, vendor='hioso', model='HA7304V')
        db.session.add(olt)
        db.session.commit()
        sync = OLTSyncStatus(olt_id=olt.id)
        db.session.add(sync)
        db.session.commit()
        return olt, sync

    def test_same_serial_two_positions_keeps_active(self, db_ctx):
        """Fresh-install case: one sync result carries the same serial at
        1/1/3:3 (online) and 1/1/4:34 (los) — only the active entry is saved."""
        from sync_helper import save_sync_result
        with app.app_context():
            olt, sync = self._mk_olt('Dup-SN-OLT', '10.9.9.20')
            olt_id = olt.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [
                    {'onu_index': 103003, 'frame': 1, 'slot': 1, 'port': 3, 'onu_id': 3,
                     'serial_number': '94:A4:F9:F7:39:76', 'name': 'NA', 'status': 'los'},
                    {'onu_index': 104034, 'frame': 1, 'slot': 1, 'port': 4, 'onu_id': 34,
                     'serial_number': '94:A4:F9:F7:39:76', 'name': 'NA', 'status': 'online'},
                ],
            }
            save_sync_result(olt, result, sync, light=True)
            db.session.commit()
            onus = ONU.query.filter_by(olt_id=olt_id).all()
        assert len(onus) == 1
        # 'online' outranks 'los' — the 1/1/4:34 entry wins
        assert onus[0].onu_index == 104034
        assert onus[0].status == 'online'

    def test_stale_binding_row_deleted_when_position_taken(self, db_ctx):
        """DB already holds BOTH positions for one serial (the live dup in
        production). Next sync reports only the active position — the stale
        los row must be deleted immediately, not left as a phantom LOS ONU
        that the 2-sample alert debounce would eventually confirm."""
        from sync_helper import save_sync_result
        with app.app_context():
            olt, sync = self._mk_olt('Stale-Bind-OLT', '10.9.9.21')
            db.session.add(ONU(olt_id=olt.id, frame=1, slot=1, port=3, onu_id=3,
                              onu_index=103003, serial_number='94:A4:F9:F7:39:76',
                              status='online'))
            db.session.add(ONU(olt_id=olt.id, frame=1, slot=1, port=4, onu_id=34,
                              onu_index=104034, serial_number='94:A4:F9:F7:39:76',
                              status='los'))
            db.session.commit()
            olt_id = olt.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [
                    {'onu_index': 103003, 'frame': 1, 'slot': 1, 'port': 3, 'onu_id': 3,
                     'serial_number': '94:A4:F9:F7:39:76', 'name': 'NA', 'status': 'online'},
                ],
            }
            save_sync_result(olt, result, sync, light=True)
            db.session.commit()
            onus = ONU.query.filter_by(olt_id=olt_id).all()
        assert len(onus) == 1
        assert onus[0].onu_index == 103003
        assert onus[0].status == 'online'

    def test_moved_port_row_repointed_keeps_identity(self, db_ctx):
        """ONU legitimately moved ports (old position now free): the existing
        row must be repointed — same id, custom name preserved."""
        from sync_helper import save_sync_result
        with app.app_context():
            olt, sync = self._mk_olt('Moved-Port-OLT', '10.9.9.22')
            old = ONU(olt_id=olt.id, frame=1, slot=1, port=4, onu_id=34,
                      onu_index=104034, serial_number='94:A4:F9:F7:39:76',
                      status='los', name='Pelanggan-X')
            db.session.add(old)
            db.session.commit()
            olt_id, old_id = olt.id, old.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [
                    {'onu_index': 103003, 'frame': 1, 'slot': 1, 'port': 3, 'onu_id': 3,
                     'serial_number': '94:A4:F9:F7:39:76', 'name': 'NA', 'status': 'online'},
                ],
            }
            save_sync_result(olt, result, sync, light=True)
            db.session.commit()
            onus = ONU.query.filter_by(olt_id=olt_id).all()
        assert len(onus) == 1
        assert onus[0].id == old_id          # same row, not a new one
        assert onus[0].onu_index == 103003   # repointed to the new position
        assert (onus[0].slot, onus[0].port, onus[0].onu_id) == (1, 3, 3)
        assert onus[0].name == 'Pelanggan-X' # custom name survives ('NA' not applied)

    def test_same_index_twice_in_one_result_no_dup(self, db_ctx):
        """If an adapter ever emits two entries with the SAME onu_index in
        one result, they must merge into a single row — previously the second
        entry created a duplicate only next sync's dedup would remove."""
        from sync_helper import save_sync_result
        with app.app_context():
            olt, sync = self._mk_olt('Dup-Idx-OLT', '10.9.9.23')
            olt_id = olt.id
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [
                    {'onu_index': 103003, 'frame': 1, 'slot': 1, 'port': 3, 'onu_id': 3,
                     'serial_number': 'AA:BB:CC:DD:EE:01', 'name': 'First', 'status': 'los'},
                    {'onu_index': 103003, 'frame': 1, 'slot': 1, 'port': 3, 'onu_id': 3,
                     'serial_number': 'AA:BB:CC:DD:EE:02', 'name': 'Second', 'status': 'online'},
                ],
            }
            save_sync_result(olt, result, sync, light=True)
            db.session.commit()
            onus = ONU.query.filter_by(olt_id=olt_id).all()
        assert len(onus) == 1
        assert onus[0].status == 'online'  # second entry updated the same row


class TestCountersMatchOnuTable:
    def test_duplicate_entries_and_live_counts(self, db_ctx):
        """Entri ganda onu_index dalam satu hasil walk tidak boleh menggandakan hitungan, dan
        hitungan OLT/dashboard harus sama dengan isi tabel ONU."""
        from sync_helper import save_sync_result
        from helpers import onu_counts_by_olt
        from app import app
        with app.app_context():
            olt = OLT(name='Count-OLT', ip_address='10.9.9.50', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            row = lambda: {'onu_index': 110101, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                           'serial_number': 'ZTEGD001', 'name': 'A', 'status': 'online', 'oper_state': 1, 'reg_status': 1}
            row2 = dict(row(), onu_index=110102, onu_id=2, serial_number='ZTEGD002', status='offline')
            result = {'system': {}, 'snmp_ok': True, 'telnet_ok': True, 'onus': [row(), row(), row2]}
            save_sync_result(olt, result, sync, light=False)
            olt_id = olt.id
            assert ONU.query.filter_by(olt_id=olt_id).count() == 2
            o = db.session.get(OLT, olt_id)
            assert (o.total_onu, o.online_onu, o.offline_onu) == (2, 1, 1)
            # kolom OLT sengaja dibuat basi: perhitungan langsung tetap benar
            o.total_onu = 99
            db.session.commit()
            live = onu_counts_by_olt([olt_id])[olt_id]
            assert live['total'] == 2 and live['online'] == 1 and live['offline'] == 1


class TestEponCardPortsUp:
    def test_etgo_card_gets_ports_up(self, db_ctx):
        """Kartu EPON (ETGOB di C300) harus dihitung ports_up/ports_down seperti GTG*.
        Dulu hanya GTG/GTC sehingga diagram OLT dan tabel kartu menampilkan 0 port untuk ETGO."""
        from sync_helper import save_sync_result
        from models import OLTCard

        with app.app_context():
            olt = OLT(name='C300-EPON', ip_address='10.9.9.20', vendor='ZTE', model='C300')
            db.session.add(olt)
            db.session.commit()
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': True, 'onus': [],
                'chassis': {'cards': [
                    {'slot': 4, 'type': 'GTGOG', 'status': 'INSERVICE', 'port_count': 8},
                    {'slot': 8, 'type': 'ETGOB', 'status': 'INSERVICE', 'port_count': 8},
                ], 'fans': []},
                'pon_ports': [{'port_number': n, 'port_name': f'epon-olt_1/8/{n}', 'admin_status': 'up'}
                              for n in range(1, 9)]
                             + [{'port_number': 1, 'port_name': 'gpon-olt_1/4/1', 'admin_status': 'up'}],
            }
            save_sync_result(olt, result, sync, light=False)
            db.session.commit()
            cards = {c.slot: c for c in OLTCard.query.filter_by(olt_id=olt.id).all()}
        assert cards[8].ports_up == 8 and cards[8].ports_down == 0
        assert cards[4].ports_up == 1


class TestSaveSyncTiming:
    def test_logs_db_timing_and_keeps_return_value(self, db_ctx, caplog):
        """Pembungkus timing harus mencatat [timing] dan tidak mengubah hasil."""
        import logging
        from sync_helper import save_sync_result

        with app.app_context():
            olt = OLT(name='Timing-OLT', ip_address='10.9.9.11', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            result = {
                'system': {}, 'snmp_ok': True, 'telnet_ok': False,
                'onus': [{
                    'onu_index': 110301, 'frame': 1, 'slot': 1, 'port': 1, 'onu_id': 1,
                    'serial_number': 'ZTEGT001', 'status': 'online',
                    'oper_state': 1, 'reg_status': 1,
                }],
            }
            with caplog.at_level(logging.INFO, logger='sync_helper'):
                onu_count, stale_count = save_sync_result(olt, result, sync, light=True)
            db.session.commit()

        assert (onu_count, stale_count) == (1, 0)
        msgs = [r.getMessage() for r in caplog.records if '[timing] save' in r.getMessage()]
        assert len(msgs) == 1
        assert 'mode=light' in msgs[0] and 'onus=1' in msgs[0] and 'db_secs=' in msgs[0]


class TestStaleDuplicateRowWithDependents:
    def test_moved_serial_onto_occupied_index_removes_dependents(self, db_ctx):
        """Serial pindah ke posisi yang sudah ada barisnya: baris lama dihapus.
        Bila baris lama punya status link (kolom onu_id NOT NULL), penghapusan
        polos membuat commit gagal IntegrityError dan seluruh sync batal."""
        from sync_helper import save_sync_result
        from models import OnuLinkState

        with app.app_context():
            olt = OLT(name='Move-OLT', ip_address='10.9.9.8', vendor='ZTE', model='C320')
            db.session.add(olt)
            db.session.commit()
            old = ONU(olt_id=olt.id, onu_index=110101, serial_number='ZTEGMOVE', status='online')
            held = ONU(olt_id=olt.id, onu_index=110202, serial_number='ZTEGHELD', status='offline')
            db.session.add_all([old, held])
            db.session.commit()
            db.session.add(OnuLinkState(onu_id=old.id))
            sync = OLTSyncStatus(olt_id=olt.id)
            db.session.add(sync)
            db.session.commit()
            olt_id = olt.id

            result = {'system': {}, 'snmp_ok': True, 'onus': [{
                'onu_index': 110202, 'frame': 1, 'slot': 2, 'port': 2, 'onu_id': 2,
                'serial_number': 'ZTEGMOVE', 'status': 'online'}]}
            save_sync_result(olt, result, sync, light=True)

            rows = ONU.query.filter_by(olt_id=olt_id).all()
            assert [(o.onu_index, o.serial_number) for o in rows] == [(110202, 'ZTEGMOVE')]
            assert OnuLinkState.query.count() == 0
