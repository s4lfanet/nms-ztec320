"""hibrida OMCI/ACS: onu_config_lock, onu_config_owner, acs_config_change (Phase 9)

Revision ID: n5f6a7b8c9d0
Revises: m3e4f5a6b7c8
Create Date: 2026-12-11 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'n5f6a7b8c9d0'
down_revision = 'm3e4f5a6b7c8'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'onu_config_lock',
        sa.Column('onu_id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('method', sa.String(8), nullable=False),
        sa.Column('operation', sa.String(64), nullable=False),
        sa.Column('holder', sa.String(100), nullable=True),
        sa.Column('ref', sa.Integer(), nullable=True),
        sa.Column('acquired_at', sa.DateTime(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'onu_config_owner',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('onu_id', sa.Integer(), nullable=False),
        sa.Column('domain', sa.String(16), nullable=False),
        sa.Column('method', sa.String(8), nullable=False),
        sa.Column('changed_at', sa.DateTime(), nullable=False),
        sa.Column('changed_by', sa.String(100), nullable=True),
        sa.UniqueConstraint('onu_id', 'domain', name='uq_onu_config_owner'),
    )
    op.create_table(
        'acs_config_change',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('onu_id', sa.Integer(), nullable=False),
        sa.Column('device_id', sa.Integer(), nullable=False),
        sa.Column('domain', sa.String(16), nullable=False),
        sa.Column('spv_task_id', sa.Integer(), nullable=True),
        sa.Column('verify_task_id', sa.Integer(), nullable=True),
        sa.Column('expected', sa.Text(), nullable=False),
        sa.Column('previous', sa.Text(), nullable=False),
        sa.Column('secrets', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('detail', sa.String(256), nullable=True),
        sa.Column('created_by', sa.String(100), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_acs_config_change_onu', 'acs_config_change', ['onu_id', 'id'])


def downgrade():
    op.drop_index('ix_acs_config_change_onu', table_name='acs_config_change')
    op.drop_table('acs_config_change')
    op.drop_table('onu_config_owner')
    op.drop_table('onu_config_lock')
