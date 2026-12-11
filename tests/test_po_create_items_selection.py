"""tests/test_po_create_items_selection.py — Criar PO a partir do SO com seleção de itens.

Cobre o modal de seleção da tela do SO: POST /po/new com order_id + item_ids
cria a PO somente com os itens marcados; sem item_ids redireciona de volta ao
SO sem criar PO; fluxo antigo (sem order_id / create_from_order sem filtro)
continua copiando todos os itens. App próprio com TestingConfig (sqlite :memory:).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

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


def _login(app, email=ADMIN_EMAIL, password=ADMIN_PWD):
    c = app.test_client()
    r = c.post("/auth/login", data={"email": email, "password": password},
               follow_redirects=False)
    assert r.status_code in (200, 302)
    return c


def _seed_order(app):
    """SO aberto com 3 itens em datas diferentes."""
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente PO Itens")
        db.session.add(client)
        db.session.flush()
        order = Order(
            company_id=company.id, client_id=client.id,
            number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
            status="aberto", client_name=client.name,
            language="pt", billing_type="recibo",
            total_amount=1500.0, payment_method="PIX", payment_terms="À vista",
            emission_date=date.today(), created_by=admin.id,
        )
        db.session.add(order)
        db.session.flush()
        for i, (desc, d) in enumerate([
            ("Transfer GRU", date(2026, 12, 20)),
            ("Diária 05h", date(2026, 12, 21)),
            ("Diária 10h", date(2026, 12, 22)),
        ]):
            db.session.add(OrderItem(
                order_id=order.id, description=desc,
                quantity=1, unit_price=500.0, total_price=500.0,
                sort_order=i, service_date=d,
                service_time=datetime.min.time().replace(hour=9),
            ))
        db.session.commit()
        return order.id


def _item_ids(order_id):
    return [i.id for i in OrderItem.query.filter_by(order_id=order_id)
            .order_by(OrderItem.sort_order).all()]


class TestCreateFromOrderWithSelection:
    def test_item_ids_copia_somente_selecionados(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            ids = _item_ids(oid)
            po = pos.create_from_order(order, 1, item_ids=[ids[0], ids[2]])
            db.session.commit()
            assert po.id is not None
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            assert [i.description for i in items] == ["Transfer GRU", "Diária 10h"]
            # ordem do SO preservada (índices 0 e 1 no PO)
            assert [i.sort_order for i in items] == [0, 1]
            # datas copiadas corretamente
            assert items[0].service_date == date(2026, 12, 20)
            assert items[1].service_date == date(2026, 12, 22)

    def test_sem_item_ids_copia_todos_fluxo_antigo(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1)
            db.session.commit()
            assert len(po.items) == 3

    def test_rascunho_recria_com_selecao(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            ids = _item_ids(oid)
            pos.create_from_order(order, 1, item_ids=[ids[0], ids[2]])
            db.session.commit()
            po = pos.create_from_order(order, 1, item_ids=[ids[1]])
            db.session.commit()
            # mesmo rascunho, itens recriados só com o selecionado
            assert PurchaseOrder.query.filter_by(order_id=oid, status="rascunho").count() == 1
            assert [i.description for i in po.items] == ["Diária 05h"]


class TestRouteWithSelection:
    def test_post_com_item_ids_cria_po(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            ids = _item_ids(oid)
        c = _login(testing_app)
        r = c.post("/po/new", data={"order_id": str(oid), "item_ids": [str(ids[1])]},
                   follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            po = PurchaseOrder.query.filter_by(order_id=oid, status="rascunho").first()
            assert po is not None
            assert [i.description for i in po.items] == ["Diária 05h"]
            assert r.headers["Location"].endswith(f"/po/{po.id}")

    def test_post_sem_item_ids_volta_ao_so(self, testing_app):
        oid = _seed_order(testing_app)
        c = _login(testing_app)
        r = c.post("/po/new", data={"order_id": str(oid)},
                   follow_redirects=False)
        assert r.status_code == 302
        assert f"/orders/{oid}" in r.headers["Location"]
        with testing_app.app_context():
            assert PurchaseOrder.query.filter_by(order_id=oid).count() == 0
