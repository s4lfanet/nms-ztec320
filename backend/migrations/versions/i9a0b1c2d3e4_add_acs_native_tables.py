"""tabel Native ACS: acs_devices, acs_device_events, acs_parameters (Phase 6)

Ditulis oleh layanan `acs/` (Rust); NMS membaca. Aditif saja — downgrade hanya
membuang tabel yang dibuat revisi ini.

Revision ID: i9a0b1c2d3e4
Revises: h8a9b0c1d2e3
Create Date: 2026-12-11 07:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'i9a0b1c2d3e4'
down_revision = 'h8a9b0c1d2e3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'acs_devices',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('device_key', sa.String(200), nullable=False),
        sa.Column('oui', sa.String(16), nullable=False, server_default=''),
        sa.Column('product_class', sa.String(64), nullable=False, server_default=''),
        sa.Column('serial_number', sa.String(64), nullable=False, server_default=''),
        sa.Column('manufacturer', sa.String(128), nullable=False, server_default=''),
        sa.Column('model_name', sa.String(128), nullable=True),
        sa.Column('software_version', sa.String(128), nullable=True),
        sa.Column('hardware_version', sa.String(128), nullable=True),
        sa.Column('data_model', sa.String(8), nullable=True),
        sa.Column('conn_req_url', sa.String(512), nullable=True),
        sa.Column('last_ip', sa.String(64), nullable=True),
        sa.Column('inform_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('first_seen_at', sa.DateTime(), nullable=True),
        sa.Column('last_inform_at', sa.DateTime(), nullable=True),
        sa.Column('last_boot_at', sa.DateTime(), nullable=True),
        sa.Column('last_bootstrap_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('device_key', name='uq_acs_devices_key'),
    )
    op.create_index('ix_acs_devices_serial', 'acs_devices', ['serial_number'])
    op.create_index('ix_acs_devices_last_inform', 'acs_devices', ['last_inform_at'])
    op.create_table(
        'acs_device_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('device_id', sa.Integer(), sa.ForeignKey('acs_devices.id', ondelete='CASCADE'), nullable=False),
        sa.Column('code', sa.String(64), nullable=False),
        sa.Column('command_key', sa.String(64), nullable=False, server_default=''),
        sa.Column('detail', sa.String(256), nullable=True),
        sa.Column('at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_acs_events_device_at', 'acs_device_events', ['device_id', 'at'])
    op.create_index('ix_acs_events_at', 'acs_device_events', ['at'])
    op.create_table(
        'acs_parameters',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('device_id', sa.Integer(), sa.ForeignKey('acs_devices.id', ondelete='CASCADE'), nullable=False),
        sa.Column('path', sa.String(256), nullable=False),
        sa.Column('value', sa.Text(), nullable=False, server_default=''),
        sa.Column('xsd_type', sa.String(32), nullable=False, server_default='string'),
        sa.Column('writable', sa.Boolean(), nullable=True),
        sa.Column('secret', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('device_id', 'path', name='uq_acs_parameters_device_path'),
    )


def downgrade():
    op.drop_table('acs_parameters')
    op.drop_index('ix_acs_events_at', table_name='acs_device_events')
    op.drop_index('ix_acs_events_device_at', table_name='acs_device_events')
    op.drop_table('acs_device_events')
    op.drop_index('ix_acs_devices_last_inform', table_name='acs_devices')
    op.drop_index('ix_acs_devices_serial', table_name='acs_devices')
    op.drop_table('acs_devices')
