"""package files, deliveries, settings

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('package_files',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tier', sa.String(length=12), nullable=False),
    sa.Column('title', sa.String(length=120), nullable=False),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('ref', sa.Text(), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_package_files_tier'), 'package_files', ['tier'], unique=False)
    op.create_table('package_deliveries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tg_id', sa.BigInteger(), nullable=False),
    sa.Column('tier', sa.String(length=12), nullable=False),
    sa.Column('order_public_id', sa.String(length=32), nullable=True),
    sa.Column('sent_by', sa.String(length=64), nullable=False),
    sa.Column('files_count', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('order_public_id')
    )
    op.create_index(op.f('ix_package_deliveries_tg_id'), 'package_deliveries', ['tg_id'], unique=False)
    op.create_table('package_settings',
    sa.Column('tier', sa.String(length=12), nullable=False),
    sa.Column('auto_send', sa.Boolean(), nullable=False),
    sa.PrimaryKeyConstraint('tier')
    )


def downgrade() -> None:
    op.drop_table('package_settings')
    op.drop_index(op.f('ix_package_deliveries_tg_id'), table_name='package_deliveries')
    op.drop_table('package_deliveries')
    op.drop_index(op.f('ix_package_files_tier'), table_name='package_files')
    op.drop_table('package_files')
