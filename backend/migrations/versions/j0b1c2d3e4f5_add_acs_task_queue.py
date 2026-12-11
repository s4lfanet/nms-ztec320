"""antrean tugas Native ACS: acs_tasks, acs_task_attempts (Phase 10)

Revision ID: j0b1c2d3e4f5
Revises: i9a0b1c2d3e4
Create Date: 2026-12-11 08:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'j0b1c2d3e4f5'
down_revision = 'i9a0b1c2d3e4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'acs_tasks',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('device_key', sa.String(200), nullable=False),
        sa.Column('rpc', sa.String(40), nullable=False),
        sa.Column('payload', sa.Text(), nullable=False, server_default='{}'),
        sa.Column('payload_encrypted', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('status', sa.String(24), nullable=False, server_default='queued'),
        sa.Column('priority', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('idempotency_key', sa.String(100), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('max_attempts', sa.Integer(), nullable=False, server_default='3'),
        sa.Column('not_before', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('claimed_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('result', sa.Text(), nullable=True),
        sa.Column('fault_code', sa.Integer(), nullable=True),
        sa.Column('fault_string', sa.String(256), nullable=True),
        sa.Column('created_by', sa.String(100), nullable=True),
        sa.UniqueConstraint('idempotency_key', name='uq_acs_tasks_idempotency'),
    )
    op.create_index('ix_acs_tasks_device_status', 'acs_tasks', ['device_key', 'status', 'priority'])
    op.create_index('ix_acs_tasks_status_expires', 'acs_tasks', ['status', 'expires_at'])
    op.create_table(
        'acs_task_attempts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('task_id', sa.Integer(), sa.ForeignKey('acs_tasks.id', ondelete='CASCADE'), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('ended_at', sa.DateTime(), nullable=True),
        sa.Column('outcome', sa.String(24), nullable=True),
        sa.Column('detail', sa.String(256), nullable=True),
    )
    op.create_index('ix_acs_task_attempts_task', 'acs_task_attempts', ['task_id'])


def downgrade():
    op.drop_index('ix_acs_task_attempts_task', table_name='acs_task_attempts')
    op.drop_table('acs_task_attempts')
    op.drop_index('ix_acs_tasks_status_expires', table_name='acs_tasks')
    op.drop_index('ix_acs_tasks_device_status', table_name='acs_tasks')
    op.drop_table('acs_tasks')
