"""Rak diagram C300: kartu EPON (ETGOB) harus menggambar port; kartu OFFLINE kosong tidak."""
import os
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app, db
from models import OLT, OLTCard, OLTPort, ONU
from test_sync_helper import db_ctx  # noqa: F401  (fixture DB sementara)

app.config['TESTING'] = True


def test_etgo_slot_has_ports_and_offline_card_none(db_ctx):
    from olt_adapters.zte_adapter import ZteAdapter
    with app.app_context():
        olt = OLT(name='C300', ip_address='10.9.9.30', vendor='ZTE', model='C300')
        db.session.add(olt); db.session.commit()
        db.session.add_all([
            OLTCard(olt_id=olt.id, slot=8, card_type='ETGOB', status='INSERVICE', total_ports=8),
            OLTCard(olt_id=olt.id, slot=17, card_type='ETGO', status='OFFLINE', total_ports=0),
            OLTCard(olt_id=olt.id, slot=4, card_type='GTGOG', status='INSERVICE', total_ports=8),
        ])
        db.session.add(OLTPort(olt_id=olt.id, port_number=1, port_name='epon-olt_1/8/1', admin_status='up'))
        db.session.add(ONU(olt_id=olt.id, frame=1, slot=8, port=1, onu_id=1, onu_index=180101,
                           serial_number='64F88AB342B7', status='online'))
        db.session.commit()
        rack = ZteAdapter(olt).get_rack_data()
        by = {s.slot_index: s for s in rack.slots}
    assert len(by[4].ports) == 8
    assert [p.port_index for p in by[8].ports] == [1]          # port yang terdata (port 1 + ONU)
    assert by[8].ports[0].total == 1 and by[8].ports[0].online == 1
    assert by[17].ports == []                                   # offline -> tidak ada 16 port palsu
