"""nilai ternormalisasi Native ACS: acs_device_state (Phase 4)

Revision ID: m3e4f5a6b7c8
Revises: l2d3e4f5a6b7
Create Date: 2026-12-11 11:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'm3e4f5a6b7c8'
down_revision = 'l2d3e4f5a6b7'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'acs_device_state',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('device_id', sa.Integer(), sa.ForeignKey('acs_devices.id', ondelete='CASCADE'), nullable=False),
        sa.Column('domain', sa.String(48), nullable=False),
        sa.Column('raw_path', sa.String(256), nullable=False),
        sa.Column('raw_value', sa.Text(), nullable=False),
        sa.Column('value', sa.Text(), nullable=True),
        sa.Column('unit', sa.String(16), nullable=False),
        sa.Column('encoding', sa.String(24), nullable=False),
        sa.Column('valid', sa.Boolean(), nullable=False),
        sa.Column('note', sa.String(128), nullable=True),
        sa.Column('profile_key', sa.String(64), nullable=True),
        sa.Column('profile_version', sa.Integer(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('device_id', 'domain', name='uq_acs_device_state_domain'),
    )


def downgrade():
    op.drop_table('acs_device_state')
