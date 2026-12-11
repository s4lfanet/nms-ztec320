"""DDL tabel Native ACS yang dihasilkan dari model SQLAlchemy.

Layanan Rust (`acs/`) tidak membuat tabel; tesnya memakai DDL ini agar skema
yang diuji sama persis dengan yang dibuat NMS (`db.create_all()`).
Perbarui file setelah mengubah model ACS:

    cd backend && python acs_schema.py

`tests/test_acs_schema.py` gagal bila file tertinggal dari model.
"""
import os
import sys

from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateIndex, CreateTable

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'acs', 'schema')
DIALECTS = {'sqlite': sqlite.dialect(), 'postgres': postgresql.dialect()}


def ddl(dialect_name):
    from models import ACS_SERVICE_TABLES, db
    dialect = DIALECTS[dialect_name]
    out = [f'-- Dihasilkan oleh backend/acs_schema.py dari models.py ({dialect_name}). Jangan diubah manual.']
    for name in ACS_SERVICE_TABLES:
        table = db.metadata.tables[name]
        out.append(str(CreateTable(table).compile(dialect=dialect)).strip() + ';')
        for idx in sorted(table.indexes, key=lambda i: i.name):
            out.append(str(CreateIndex(idx).compile(dialect=dialect)).strip() + ';')
    return '\n\n'.join(out) + '\n'


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for name in DIALECTS:
        with open(os.path.join(OUT_DIR, f'{name}.sql'), 'w', encoding='utf-8') as f:
            f.write(ddl(name))
    print('ok')


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
