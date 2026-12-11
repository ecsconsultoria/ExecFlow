"""add so_item_id to po_items (vinculo estavel SO->PO)

Revision ID: f1e2d3c4b5a6
Revises: e3f4a5b6c7d8
Create Date: 2026-12-11

O espelhamento de datas SO<->PO casava itens por POSICAO (sort_order) +
service_id. Com POs de subconjunto (itens removidos / selecao parcial),
posicoes nao correspondem e a sincronizacao sobrescrevia datas de itens
ERRADOS do mesmo tipo de servico.

Esta migracao cria o vinculo estavel so_item_id. SEM backfill: itens de
POs ja existentes ficam NULL (sem vinculo) e a sincronizacao passa a
ignora-los — nenhuma data existente e alterada. POs novas (ou rascunhos
recriados) gravam o vinculo na criacao.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f1e2d3c4b5a6'
down_revision = 'e3f4a5b6c7d8'
branch_labels = None
depends_on = None


def _column_exists(table, column):
    conn = op.get_bind()
    insp = sa.inspect(conn)
    return column in [c['name'] for c in insp.get_columns(table)]


def upgrade():
    if not _column_exists('po_items', 'so_item_id'):
        with op.batch_alter_table('po_items', schema=None) as batch_op:
            batch_op.add_column(sa.Column('so_item_id', sa.Integer(), nullable=True))
    # Sem backfill de proposito: itens legados ficam NULL e a sincronizacao
    # por posicao deixa de existir — dados atuais nao sao tocados.


def downgrade():
    if _column_exists('po_items', 'so_item_id'):
        with op.batch_alter_table('po_items', schema=None) as batch_op:
            batch_op.drop_column('so_item_id')
