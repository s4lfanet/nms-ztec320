"""Rangkuman redaman per jam: jam yang belum lewat batas simpan tidak boleh tertimpa sebagian."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import rx_history  # noqa: E402
from app import app, db  # noqa: E402
from models import OnuRxHourly, OnuRxSample  # noqa: E402


class _Clock(datetime):
    current = datetime(2026, 3, 10, 10, 30, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.current


def test_jam_batas_tidak_ditimpa_sebagian(monkeypatch):
    monkeypatch.setattr(rx_history, 'datetime', _Clock)
    monkeypatch.setattr(rx_history, '_cfg_int', lambda key, default: default)
    hour = datetime(2026, 3, 8, 10, 0)  # 48 jam sebelum "sekarang"
    with app.app_context():
        db.create_all()
        OnuRxSample.query.filter_by(onu_id=990001).delete()
        OnuRxHourly.query.filter_by(onu_id=990001).delete()
        for minute, rx in ((10, -20.0), (50, -30.0)):
            db.session.add(OnuRxSample(onu_id=990001, olt_id=1, rx_dbm=rx,
                                       polled_at=hour + timedelta(minutes=minute)))
        db.session.commit()
        for later in (0, 1):
            _Clock.current = datetime(2026, 3, 10, 10 + later, 30, tzinfo=timezone.utc)
            rx_history.aggregate_rx_hourly()
        row = OnuRxHourly.query.filter_by(onu_id=990001).one()
        try:
            assert (row.samples, row.rx_min, row.rx_avg, row.rx_max) == (2, -30.0, -25.0, -20.0)
        finally:
            db.session.delete(row)
            db.session.commit()
