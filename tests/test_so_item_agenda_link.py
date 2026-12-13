"""tests/test_so_item_agenda_link.py — link individual da agenda por serviço.

O SO ganhou um botão por item que copia o link da agenda com ?item=<id>:
a página pública mostra SOMENTE aquele serviço. Cobre o filtro do contexto
e a rota pública. App próprio com TestingConfig (sqlite :memory:).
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
from app.services.so_agenda import build_agenda_context, so_token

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
        client = Client(company_id=company.id, name="Cliente Link Item")
        db.session.add(client)
        db.session.flush()
        order = Order(
            company_id=company.id, client_id=client.id,
            number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
            status="aberto", client_name=client.name,
            language="pt", billing_type="recibo",
            total_amount=1000.0, payment_method="PIX", payment_terms="À vista",
            emission_date=date.today(), created_by=admin.id,
        )
        db.session.add(order)
        db.session.flush()
        for i, desc in enumerate(["Transfer Alpha", "Transfer Beta"]):
            db.session.add(OrderItem(
                order_id=order.id, description=desc, service_id=None,
                quantity=1, unit_price=500.0, total_price=500.0,
                sort_order=i, service_date=date(2026, 12, 20 + i),
                service_time=time(9, 0),
                op_pickup_datetime=datetime(2026, 12, 20 + i, 9, 0),
            ))
        db.session.commit()
        return order.id


class TestContextFilter:
    def test_only_item_id_filtra_um_item(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            ctx = build_agenda_context(order, only_item_id=items[1].id)
            assert len(ctx["items"]) == 1
            assert ctx["items"][0]["service_pt"] == "Transfer Beta"

    def test_sem_filtro_mostra_todos(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            ctx = build_agenda_context(order)
            assert len(ctx["items"]) == 2


class TestPublicRoute:
    def test_item_individual_renderiza_so_o_item(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}?item={items[0].id}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Beta" not in html

    def test_link_geral_renderiza_todos(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Beta" in html

    def test_item_invalido_volta_para_agenda_completa(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}?item=99999")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Beta" in html

    def test_token_invalido_404(self, testing_app):
        oid = _seed_order(testing_app)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/token-errado")
        assert r.status_code == 404
