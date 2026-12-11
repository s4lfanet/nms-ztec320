"""profil vendor per perangkat Native ACS: kolom acs_devices.profile_* (Phase 3)

Revision ID: l2d3e4f5a6b7
Revises: k1c2d3e4f5a6
Create Date: 2026-12-11 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'l2d3e4f5a6b7'
down_revision = 'k1c2d3e4f5a6'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('acs_devices') as b:
        b.add_column(sa.Column('profile_key', sa.String(64), nullable=True))
        b.add_column(sa.Column('profile_version', sa.Integer(), nullable=True))
        b.add_column(sa.Column('profile_status', sa.String(24), nullable=True))


def downgrade():
    with op.batch_alter_table('acs_devices') as b:
        b.drop_column('profile_status')
        b.drop_column('profile_version')
        b.drop_column('profile_key')
