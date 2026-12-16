"""MAC modem Native ACS: kolom acs_devices.mac_address (+ indeks untuk pencarian)

Revision ID: o6a7b8c9d0e1
Revises: n5f6a7b8c9d0
Create Date: 2026-12-16 21:50:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'o6a7b8c9d0e1'
down_revision = 'n5f6a7b8c9d0'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('acs_devices') as b:
        b.add_column(sa.Column('mac_address', sa.String(17), nullable=True))
        b.create_index('ix_acs_devices_mac', ['mac_address'])


def downgrade():
    with op.batch_alter_table('acs_devices') as b:
        b.drop_index('ix_acs_devices_mac')
        b.drop_column('mac_address')
