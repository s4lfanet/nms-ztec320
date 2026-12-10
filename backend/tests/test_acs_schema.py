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
MIGRATION = os.path.join(HERE, '..', 'migrations', 'versions', 'i9a0b1c2d3e4_add_acs_native_tables.py')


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


def test_alembic_migration_matches_models_and_downgrades_cleanly():
    spec = importlib.util.spec_from_file_location('acs_mig', MIGRATION)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    via_models = sa.create_engine('sqlite://')
    db.metadata.create_all(via_models, tables=[db.metadata.tables[t] for t in ACS_TABLES])

    via_alembic = sa.create_engine('sqlite://')
    with via_alembic.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
    assert _columns(via_alembic) == _columns(via_models)
    assert _indexes(via_alembic) == _indexes(via_models)

    with via_alembic.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            mig.downgrade()
    assert not set(ACS_TABLES) & set(sa.inspect(via_alembic).get_table_names())


def test_acs_events_are_telemetry_in_backups():
    import db_backup
    assert 'acs_device_events' in db_backup.TELEMETRY_TABLES
