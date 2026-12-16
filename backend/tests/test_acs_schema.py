"""Skema tabel Native ACS: model ↔ DDL untuk tes Rust ↔ migrasi Alembic."""
import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

import acs_schema
from models import ACS_TABLES, db

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATIONS = [os.path.join(HERE, '..', 'migrations', 'versions', f) for f in (
    'i9a0b1c2d3e4_add_acs_native_tables.py',
    'j0b1c2d3e4f5_add_acs_task_queue.py',
    'k1c2d3e4f5a6_add_acs_device_map.py',
    'l2d3e4f5a6b7_add_acs_device_profile.py',
    'm3e4f5a6b7c8_add_acs_device_state.py',
    'n5f6a7b8c9d0_add_onu_config_hybrid.py',
    'o6a7b8c9d0e1_add_acs_device_mac.py',
)]


def test_rust_schema_files_match_models():
    for name in acs_schema.DIALECTS:
        path = os.path.join(acs_schema.OUT_DIR, f'{name}.sql')
        with open(path, encoding='utf-8') as f:
            assert f.read() == acs_schema.ddl(name), (
                f'{path} tertinggal dari models.py — jalankan: cd backend && python acs_schema.py')


def _columns(engine):
    insp = sa.inspect(engine)
    return {t: sorted(c['name'] for c in insp.get_columns(t)) for t in ACS_TABLES}


def _indexes(engine):
    insp = sa.inspect(engine)
    return {t: sorted(i['name'] for i in insp.get_indexes(t)) for t in ACS_TABLES}


def _load(path):
    spec = importlib.util.spec_from_file_location(os.path.basename(path)[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_alembic_migrations_match_models_and_downgrade_cleanly():
    migs = [_load(p) for p in MIGRATIONS]
    # Rantai revisi harus berurutan.
    for prev, nxt in zip(migs, migs[1:]):
        assert nxt.down_revision == prev.revision

    # acs_device_map → onus (FK); onus dibuat di kedua sisi sebagai prasyarat.
    via_models = sa.create_engine('sqlite://')
    db.metadata.create_all(via_models, tables=[db.metadata.tables[t] for t in ('olts', 'onus', *ACS_TABLES)])

    via_alembic = sa.create_engine('sqlite://')
    db.metadata.create_all(via_alembic, tables=[db.metadata.tables[t] for t in ('olts', 'onus')])
    with via_alembic.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            for m in migs:
                m.upgrade()
    assert _columns(via_alembic) == _columns(via_models)
    assert _indexes(via_alembic) == _indexes(via_models)

    with via_alembic.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            for m in reversed(migs):
                m.downgrade()
    assert not set(ACS_TABLES) & set(sa.inspect(via_alembic).get_table_names())


def test_acs_events_are_telemetry_in_backups():
    import db_backup
    assert 'acs_device_events' in db_backup.TELEMETRY_TABLES
