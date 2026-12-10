"""tests/test_quote_duplicate_item.py — botão Duplicar item na tela RFQ.

Cobre o endpoint POST /quotes/items/<iid>/duplicate (QuoteService.duplicate_item):
cópia integral do item (preços, categoria, motorista, data/hora), inserção abaixo
do original, deslocamento de sort_order e recálculo do total incluindo o item
novo (regressão do padrão de coleção stale). App próprio com TestingConfig
(sqlite :memory:).
"""
from __future__ import annotations

import uuid
from datetime import date, time

import pytest

from app import create_app
from app.extensions import db
from app.models.client import Client
from app.models.company import Company
from app.models.quote import Quote, QuoteItem, QuoteInclusion
from app.models.order import Order, OrderItem
from app.models.user import User
from app.models.financial import FinancialRecord, AccountReceivable
from app.models.purchase_order import PurchaseOrder, POPayment
from app.models.service_order import ServiceOrder
from app.models.audit import AuditLog

ADMIN_EMAIL = "admin@executivecarsp.com"
ADMIN_PWD = "admin123"


@pytest.fixture(scope="session")
def testing_app():
    return create_app("testing")


@pytest.fixture(autouse=True)
def clean_tables(testing_app):
    with testing_app.app_context():
        for model in (AuditLog, POPayment, PurchaseOrder, ServiceOrder,
                      OrderItem, Order, AccountReceivable, FinancialRecord,
                      QuoteInclusion, QuoteItem, Quote, Client):
            model.query.delete()
        db.session.commit()
    yield


def _login(app, email=ADMIN_EMAIL, password=ADMIN_PWD):
    c = app.test_client()
    r = c.post("/auth/login", data={"email": email, "password": password},
               follow_redirects=False)
    assert r.status_code in (200, 302)
    return c


def _seed_quote(app, status="pendente"):
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Duplicar")
        db.session.add(client)
        db.session.flush()
        quote = Quote(
            company_id=company.id, client_id=client.id,
            number=f"RFQ-TEST-{uuid.uuid4().hex[:8]}",
            status=status, total_amount=750.0, created_by=admin.id,
        )
        db.session.add(quote)
        db.session.flush()
        db.session.add(QuoteItem(
            quote_id=quote.id, description="Transfer Teste",
            quantity=1, unit_price=750.0, total_price=750.0, sort_order=0,
            driver_name="Bilíngue", state_code="SP", ref_note="A1",
            service_date=date(2026, 12, 15), service_time=time(9, 30),
            vehicle_description="Toyota Corolla",
            price_base=650.0, price_nf=715.0, price_cartao=698.0,
            price_nf_cartao=763.0, km_extra=0.0, km_extra_rate=5.0,
        ))
        db.session.commit()
        return quote.id


class TestDuplicateItemEndpoint:
    def test_duplica_item_e_recalcula_total(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            item_id = QuoteItem.query.filter_by(quote_id=qid).first().id
        c = _login(testing_app)
        r = c.post(f"/quotes/items/{item_id}/duplicate")
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] is True
        assert d["item"]["description"] == "Transfer Teste"
        assert d["item"]["quantity"] == 1
        with testing_app.app_context():
            items = sorted(QuoteItem.query.filter_by(quote_id=qid).all(),
                           key=lambda i: i.sort_order or 0)
            assert len(items) == 2
            assert [i.sort_order for i in items] == [0, 1]
            quote = db.session.get(Quote, qid)
            # total inclui o item novo (regressão da coleção stale)
            assert quote.total_amount == 1500.0

    def test_copia_todos_os_campos(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            item_id = QuoteItem.query.filter_by(quote_id=qid).first().id
        c = _login(testing_app)
        r = c.post(f"/quotes/items/{item_id}/duplicate")
        assert r.status_code == 200
        with testing_app.app_context():
            orig, dup = sorted(QuoteItem.query.filter_by(quote_id=qid).all(),
                               key=lambda i: i.sort_order or 0)
            for field in ("description", "quantity", "unit_price", "total_price",
                          "driver_name", "state_code", "ref_note",
                          "service_date", "service_time", "vehicle_description",
                          "price_base", "price_nf", "price_cartao",
                          "price_nf_cartao", "km_extra", "km_extra_rate"):
                assert getattr(dup, field) == getattr(orig, field), field

    def test_bloqueado_com_so_ativa(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            company = Company.query.first()
            admin = User.query.filter_by(email=ADMIN_EMAIL).first()
            client = Client(company_id=company.id, name="Cliente SO Ativa")
            db.session.add(client)
            db.session.flush()
            order = Order(
                company_id=company.id, client_id=client.id,
                number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
                status="aberto", client_name=client.name,
                language="pt", billing_type="recibo",
                total_amount=750.0, payment_method="PIX", payment_terms="À vista",
                emission_date=date.today(), created_by=admin.id,
                quote_id=qid,
            )
            db.session.add(order)
            db.session.commit()
            item_id = QuoteItem.query.filter_by(quote_id=qid).first().id
        c = _login(testing_app)
        r = c.post(f"/quotes/items/{item_id}/duplicate")
        assert r.status_code == 403
        assert r.get_json()["ok"] is False
        with testing_app.app_context():
            assert QuoteItem.query.filter_by(quote_id=qid).count() == 1

    def test_bloqueado_quando_cancelado(self, testing_app):
        qid = _seed_quote(testing_app, status="cancelado")
        with testing_app.app_context():
            item_id = QuoteItem.query.filter_by(quote_id=qid).first().id
        c = _login(testing_app)
        r = c.post(f"/quotes/items/{item_id}/duplicate")
        assert r.status_code == 403
        assert r.get_json()["ok"] is False

    def test_aprovado_volta_para_pendente(self, testing_app):
        qid = _seed_quote(testing_app, status="aprovado")
        with testing_app.app_context():
            item_id = QuoteItem.query.filter_by(quote_id=qid).first().id
        c = _login(testing_app)
        r = c.post(f"/quotes/items/{item_id}/duplicate")
        assert r.status_code == 200
        with testing_app.app_context():
            assert db.session.get(Quote, qid).status == "pendente"
