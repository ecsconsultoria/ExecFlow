"""tests/test_so_history_po_cost.py — contabilidade do histórico do SO.

Regra (12/2026): no histórico do SO, "Total Custo" soma apenas as POs
válidas (fora de rascunho/cancelado/excluido). POs canceladas/rascunho/
excluídas continuam listadas (com badge), mas fora do somatório.
"""
from __future__ import annotations

import uuid
from datetime import date

import pytest

from app import create_app
from app.extensions import db
from app.models.client import Client
from app.models.company import Company
from app.models.order import Order
from app.models.purchase_order import PurchaseOrder, POItem
from app.models.user import User

ADMIN_EMAIL = "admin@executivecarsp.com"


@pytest.fixture(scope="session")
def testing_app():
    return create_app("testing")


@pytest.fixture(autouse=True)
def clean_tables(testing_app):
    with testing_app.app_context():
        for model in (POItem, PurchaseOrder, Order, Client):
            model.query.delete()
        db.session.commit()
    yield


@pytest.fixture
def admin_client(testing_app):
    c = testing_app.test_client()
    r = c.post("/auth/login",
               data={"email": ADMIN_EMAIL, "password": "admin123"},
               follow_redirects=False)
    assert r.status_code in (200, 302)
    return c


def _seed(app):
    """SO com 3 POs: aberta (300), cancelada (200) e rascunho (100)."""
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Custo Histórico")
        db.session.add(client)
        db.session.flush()
        order = Order(company_id=company.id, client_id=client.id,
                      number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
                      status="aberto", client_name=client.name,
                      total_amount=600.0, emission_date=date.today(),
                      created_by=admin.id)
        db.session.add(order)
        db.session.flush()
        for status, total in (("aberto", 300.0), ("cancelado", 200.0), ("rascunho", 100.0)):
            po = PurchaseOrder(company_id=company.id, order_id=order.id,
                               number=f"PO-TEST-{uuid.uuid4().hex[:6]}",
                               status=status)
            db.session.add(po)
            db.session.flush()
            db.session.add(POItem(po_id=po.id, description="Item",
                                  quantity=1, unit_cost=total, total_cost=total))
        db.session.commit()
        return order.id


class TestHistoricoCustoPo:
    def test_cancelada_e_rascunho_fora_do_total(self, testing_app, admin_client):
        import re
        oid = _seed(testing_app)
        r = admin_client.get(f"/orders/{oid}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Cancelada" in html
        assert "Rascunho" in html
        # PO cancelada e rascunho continuam listadas no histórico
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            for po in order.purchase_orders:
                if po.status in ("cancelado", "rascunho"):
                    assert po.number in html
        # Total Custo = só a PO aberta (300,00) — a linha do somatório
        m = re.search(r"Total Custo</span>\s*<span[^>]*>([^<]+)</span>", html)
        assert m, "linha Total Custo não encontrada"
        assert m.group(1).strip() == "R$ 300,00"
