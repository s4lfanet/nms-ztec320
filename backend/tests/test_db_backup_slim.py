"""Backup DB: ramping (tabel telemetri dikosongkan), cek ruang disk, sisa -journal tak dihitung."""
import os
import sqlite3
import time

import backup_health
import db_backup


def _make_db(path, telemetry_rows=500):
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)')
    con.execute('CREATE TABLE snmp_samples (id INTEGER PRIMARY KEY, v TEXT)')
    con.execute('CREATE TABLE flow_buckets (id INTEGER PRIMARY KEY, v TEXT)')
    con.executemany('INSERT INTO users(name) VALUES (?)', [('a',), ('b',)])
    con.executemany('INSERT INTO snmp_samples(v) VALUES (?)', [('x' * 200,)] * telemetry_rows)
    con.executemany('INSERT INTO flow_buckets(v) VALUES (?)', [('y' * 200,)] * telemetry_rows)
    con.commit(); con.close()


def test_slim_backup_keeps_data_drops_telemetry(tmp_path):
    src = tmp_path / 'nms.db'; _make_db(str(src))
    dest = tmp_path / 'bk'
    ok, path, err = db_backup.create_db_backup(f'sqlite:///{src}', str(dest))
    assert ok, err
    con = sqlite3.connect(path)
    assert con.execute('SELECT count(*) FROM users').fetchone()[0] == 2
    assert con.execute('SELECT count(*) FROM snmp_samples').fetchone()[0] == 0
    assert con.execute('SELECT count(*) FROM flow_buckets').fetchone()[0] == 0
    con.close()
    assert os.path.getsize(path) < os.path.getsize(src) / 3


def test_backup_refused_when_disk_low(tmp_path, monkeypatch):
    src = tmp_path / 'nms.db'; _make_db(str(src))
    class DU:  # sisa 1 KB
        free = 1024
    monkeypatch.setattr(db_backup.shutil, 'disk_usage', lambda p: DU)
    ok, path, err = db_backup.create_db_backup(f'sqlite:///{src}', str(tmp_path / 'bk'))
    assert not ok and path is None and 'Disk hampir penuh' in err
    assert not [f for f in os.listdir(tmp_path / 'bk')]


def test_journal_leftovers_not_listed_and_pruned(tmp_path):
    good = tmp_path / 'nms_db_backup_20261128_100000.db'; good.write_bytes(b'x' * 10)
    old_j = tmp_path / 'nms_db_backup_20261128_090000.db-journal'; old_j.write_bytes(b'j')
    new_j = tmp_path / 'nms_db_backup_20261129_090000.db-journal'; new_j.write_bytes(b'j')
    past = time.time() - 3600
    os.utime(old_j, (past, past))
    names = [i['name'] for i in backup_health.db_backups(str(tmp_path))]
    assert names == [good.name]
    assert backup_health.safe_backup_path(old_j.name, str(tmp_path)) is None
    db_backup.prune_old_db_backups(str(tmp_path))
    assert good.exists() and new_j.exists() and not old_j.exists()
