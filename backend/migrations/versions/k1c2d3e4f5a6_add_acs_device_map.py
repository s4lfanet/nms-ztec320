"""pemetaan ONU ↔ Native ACS: acs_device_map, acs_map_history (Phase 7)

Tabel baru (bukan mengubah genieacs_device_map) agar tidak perlu membangun ulang
tabel lama di SQLite dan agar GenieACS & Native ACS dapat berjalan berdampingan.

Revision ID: k1c2d3e4f5a6
Revises: j0b1c2d3e4f5
Create Date: 2026-12-11 09:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'k1c2d3e4f5a6'
down_revision = 'j0b1c2d3e4f5'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'acs_device_map',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('onu_id', sa.Integer(), sa.ForeignKey('onus.id'), nullable=False),
        sa.Column('device_id', sa.Integer(), sa.ForeignKey('acs_devices.id', ondelete='CASCADE'), nullable=False),
        sa.Column('confidence', sa.String(16), nullable=False),
        sa.Column('reason', sa.String(256), nullable=True),
        sa.Column('pinned', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('stale', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('linked_at', sa.DateTime(), nullable=False),
        sa.Column('linked_by', sa.String(100), nullable=True),
        sa.Column('checked_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('onu_id', name='uq_acs_map_onu'),
        sa.UniqueConstraint('device_id', name='uq_acs_map_device'),
    )
    op.create_table(
        'acs_map_history',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('onu_id', sa.Integer(), nullable=True),
        sa.Column('device_key', sa.String(200), nullable=False),
        sa.Column('action', sa.String(16), nullable=False),
        sa.Column('confidence', sa.String(16), nullable=True),
        sa.Column('by_user', sa.String(100), nullable=True),
        sa.Column('note', sa.String(256), nullable=True),
        sa.Column('at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_acs_map_history_onu', 'acs_map_history', ['onu_id'])
    op.create_index('ix_acs_map_history_device', 'acs_map_history', ['device_key'])


def downgrade():
    op.drop_index('ix_acs_map_history_device', table_name='acs_map_history')
    op.drop_index('ix_acs_map_history_onu', table_name='acs_map_history')
    op.drop_table('acs_map_history')
    op.drop_table('acs_device_map')
