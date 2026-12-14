"""tests/test_supplier_form_contact.py — formulário de fornecedores.

- O campo "Nome" do cadastro passa a se chamar "Fornecedor *".
- Depois do campo nome, o formulário tem o campo "Contato".
- O Contato cadastrado aparece no campo Contato da PO (via supplier).
"""
from __future__ import annotations

import re
import uuid
from datetime import date

import pytest

from app import create_app
from app.extensions import db
from app.models.company import Company
from app.models.user import User
from app.models.supplier import Supplier
from app.models.purchase_order import PurchaseOrder, POItem, POPayment
from app.models.financial import FinancialRecord, AccountReceivable
from app.models.client import Client
from app.models.order import Order, OrderItem
from app.models.audit import AuditLog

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
                      OrderItem, Order, Client, Supplier):
            model.query.delete()
        db.session.commit()
    yield


def _login(c):
    return c.post("/auth/login",
                  data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                  follow_redirects=True)


class TestSupplierFormContact:
    def test_form_tem_rotulo_fornecedor_e_campo_contato(self, testing_app):
        c = testing_app.test_client()
        _login(c)
        r = c.get("/suppliers/new")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert 'name="contact"' in html        # campo Contato no formulário
        assert "Fornecedor *" in html          # rótulo renomeado
        assert 'name="name"' in html

    def test_post_cadastra_contato(self, testing_app):
        c = testing_app.test_client()
        _login(c)
        r = c.get("/suppliers/new")
        tok = re.search(r'name="csrf_token"[^>]*value="([^"]+)"',
                        r.get_data(as_text=True)).group(1)
        r = c.post("/suppliers/new",
                   data={"csrf_token": tok, "name": "Fornecedor Teste",
                         "contact": "Ana Contato", "email": "ana@x.com",
                         "phone": "11 99999-0000"},
                   headers={"Referer": "/suppliers/new"},
                   follow_redirects=True)
        assert r.status_code == 200
        with testing_app.app_context():
            s = Supplier.query.filter_by(name="Fornecedor Teste").first()
            assert s is not None
            assert s.contact == "Ana Contato"

    def test_po_mostra_contato_do_fornecedor(self, testing_app):
        with testing_app.app_context():
            company = Company.query.first()
            admin = User.query.filter_by(email=ADMIN_EMAIL).first()
            s = Supplier(company_id=company.id, name="Fornecedor Contato",
                         contact="Pessoa de Contato", email="f@x.com",
                         phone="11 1")
            db.session.add(s)
            db.session.flush()
            client = Client(company_id=company.id, name="Cliente PO Contato")
            db.session.add(client)
            db.session.flush()
            order = Order(
                company_id=company.id, client_id=client.id,
                number=f"SO-{uuid.uuid4().hex[:8]}", status="aberto",
                client_name=client.name, language="pt", billing_type="recibo",
                total_amount=100.0, payment_method="PIX", payment_terms="À vista",
                emission_date=date.today(), created_by=admin.id,
            )
            db.session.add(order)
            db.session.flush()
            db.session.add(OrderItem(
                order_id=order.id, description="T", service_id=None,
                quantity=1, unit_price=100.0, total_price=100.0, sort_order=0,
            ))
            po = PurchaseOrder(
                number="PO-TEST-1", company_id=company.id, created_by=admin.id,
                order_id=order.id, status="rascunho", supplier_id=s.id,
                discount_type="R$", discount_value=0,
                freight_amount=0, other_costs_amount=0, other_costs_label="",
            )
            db.session.add(po)
            db.session.commit()
            po_id = po.id
        c = testing_app.test_client()
        _login(c)
        r = c.get(f"/po/{po_id}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        # campo Contato da PO preenchido com o contato do fornecedor
        assert 'value="Pessoa de Contato"' in html
