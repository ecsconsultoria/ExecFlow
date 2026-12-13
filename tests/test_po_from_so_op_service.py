"""tests/test_po_from_so_op_service.py — criação de PO a partir do SO copia
o serviço OPERACIONAL (op_service) do item do SO para a descrição do item da PO.

Regressão (PO 132 em produção): a PO nascia com a description original do
item do SO (ex.: "Transfer GIG Airport") ignorando o op_service editado nos
dados operacionais do SO (ex.: "Transfer BSB Airport"). A PO não tem coluna
op_service — o campo "Serviço" dos dados operacionais da PO é a description.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time

import pytest

from app import create_app
from app.extensions import db
from app.models.client import Client
from app.models.company import Company
from app.models.order import Order, OrderItem
from app.models.purchase_order import PurchaseOrder, POItem, POPayment
from app.models.financial import FinancialRecord, AccountReceivable
from app.models.user import User
from app.models.audit import AuditLog
from app.services import purchase_order_service as pos

ADMIN_EMAIL = "admin@executivecarsp.com"
ADMIN_PWD = "admin123"


@pytest.fixture(scope="session")
def testing_app():
    return create_app("testing")


@pytest.fixture(autouse=True)
def clean_tables(testing_app):
    with testing_app.app_context():
        for model in (AuditLog, POPayment, PurchaseOrder, POItem,
                      AccountReceivable, FinancialRecord,
                      OrderItem, Order, Client):
            model.query.delete()
        db.session.commit()
    yield


def _seed_order(app):
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente PO Serviço Op")
        db.session.add(client)
        db.session.flush()
        order = Order(
            company_id=company.id, client_id=client.id,
            number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
            status="aberto", client_name=client.name,
            language="pt", billing_type="recibo",
            total_amount=999.0, payment_method="PIX", payment_terms="À vista",
            emission_date=date.today(), created_by=admin.id,
        )
        db.session.add(order)
        db.session.flush()
        # description original ≠ serviço operacional (caso do PO 132)
        db.session.add(OrderItem(
            order_id=order.id, description="Transfer GIG Airport",
            service_id=None, quantity=1, unit_price=999.0, total_price=999.0,
            sort_order=0, service_date=date(2026, 12, 20),
            service_time=time(14, 30),
            op_pickup_datetime=datetime(2026, 12, 20, 14, 30),
            op_service="Transfer BSB Airport",
        ))
        db.session.commit()
        return order.id


class TestPoFromSoCopiaServicoOperacional:
    def test_description_da_po_usa_op_service_do_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            assert po.items[0].description == "Transfer BSB Airport"

    def test_sem_op_service_mantem_description_do_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            it.op_service = None
            db.session.commit()
            po = pos.create_from_order(order, 1, item_ids=[it.id])
            db.session.commit()
            assert po.items[0].description == "Transfer GIG Airport"

    def test_rascunho_existente_tambem_copia_op_service(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            # fluxo de reabrir rascunho: recria itens a partir do SO atual
            order.items[0].op_service = "Transfer CGH Airport"
            db.session.commit()
            po2 = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            assert po2.id == po.id
            assert po2.items[0].description == "Transfer CGH Airport"
