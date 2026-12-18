"""add discount_value to order_items (desconto por item no SO)

Revision ID: 9f8e7d6c5b4a
Revises: f1e2d3c4b5a6
Create Date: 2026-12-18

Coluna de desconto POR ITEM na tela de SO (entre Unit e Total).
O total do item passa a ser (unit * qtd) - desconto, sem valor negativo.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '9f8e7d6c5b4a'
down_revision = 'f1e2d3c4b5a6'
branch_labels = None
depends_on = None


def _column_exists(table, column):
    conn = op.get_bind()
    insp = sa.inspect(conn)
    return column in [c['name'] for c in insp.get_columns(table)]


def upgrade():
    if not _column_exists('order_items', 'discount_value'):
        with op.batch_alter_table('order_items', schema=None) as batch_op:
            batch_op.add_column(sa.Column('discount_value', sa.Float(),
                                          nullable=True, server_default='0'))


def downgrade():
    if _column_exists('order_items', 'discount_value'):
        with op.batch_alter_table('order_items', schema=None) as batch_op:
            batch_op.drop_column('discount_value')
