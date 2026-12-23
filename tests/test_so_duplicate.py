"""tests/test_so_duplicate.py — duplicar SO (igual à duplicação de RFQ).

POST /orders/<oid>/duplicate cria um novo SO:
  - número novo, status 'novo', data de emissão de hoje
  - cabeçalho e itens copiados (inclusive dados operacionais)
  - parcelas, faturamento, check-in e conclusão NÃO copiados
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time

import pytest

from app import create_app
from app.extensions import db
from app.models.client import Client
from app.models.company import Company
from app.models.order import Order, OrderItem, OrderPayment
from app.models.user import User

ADMIN_EMAIL = "admin@executivecarsp.com"


@pytest.fixture(scope="session")
def testing_app():
    return create_app("testing")


@pytest.fixture(autouse=True)
def clean_tables(testing_app):
    with testing_app.app_context():
        for model in (OrderPayment, OrderItem, Order, Client):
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


def _seed_order(app):
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Duplicar SO")
        db.session.add(client)
        db.session.flush()
        order = Order(
            company_id=company.id, client_id=client.id,
            number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
            status="faturado", client_name=client.name,
            contact_name="Contato", email="c@ex.com", phone="11 999",
            language="en", billing_type="nf",
            total_amount=1800.0, payment_method="Boleto", payment_terms="30 dias",
            obs="obs original", usd_rate=5.2,
            emission_date=date.today(), created_by=admin.id,
        )
        db.session.add(order)
        db.session.flush()
        db.session.add(OrderItem(
            order_id=order.id, description="Transfer GRU Airport",
            quantity=2, unit_price=800.0, discount_value=100.0, total_price=1500.0,
            sort_order=0, service_date=date(2026, 12, 20),
            service_time=time(14, 30),
            op_pickup_datetime=datetime(2026, 12, 20, 14, 30),
            op_service="Transfer CGH Airport",
            op_driver_name="Motorista A", op_driver_phone="11 98888",
            op_pickup_location="Hotel X", op_dropoff_location="Aeroporto",
            op_passenger_name="Fulano", op_flight_number="AA123",
            op_notes="nota op", op_driver_status="aceito",
            op_completed_at=datetime(2026, 12, 20, 16, 0),
        ))
        db.session.add(OrderPayment(
            order_id=order.id, installment_no=1, due_date=date(2026, 12, 25),
            amount=900.0, paid_at=datetime(2026, 12, 21, 10, 0), paid_amount=900.0,
        ))
        db.session.commit()
        return order.id


class TestDuplicarSo:
    def test_duplicar_cria_novo_so(self, testing_app, admin_client):
        oid = _seed_order(testing_app)
        r = admin_client.post(f"/orders/{oid}/duplicate", follow_redirects=False)
        assert r.status_code == 302, r.status_code
        assert f"/orders/" in r.headers["Location"]

        with testing_app.app_context():
            orig = db.session.get(Order, oid)
            new_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
            new = db.session.get(Order, new_id)
            assert new is not None
            assert new.id != oid
            assert new.number != orig.number
            assert new.number.startswith("SO-")
            assert new.status == "novo"
            assert new.client_id == orig.client_id
            assert new.client_name == orig.client_name
            assert new.language == "en"
            assert new.billing_type == "nf"
            assert new.payment_method == "Boleto"
            assert new.payment_terms == "30 dias"
            assert new.total_amount == 1800.0
            assert new.obs == "obs original"
            assert new.usd_rate == 5.2
            assert new.emission_date == date.today()
            # sem vínculo de RFQ nem faturamento
            assert new.quote_id is None
            assert new.invoiced_at is None

    def test_duplicar_copia_itens_com_operacionais(self, testing_app, admin_client):
        oid = _seed_order(testing_app)
        r = admin_client.post(f"/orders/{oid}/duplicate", follow_redirects=False)
        new_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
        with testing_app.app_context():
            new = db.session.get(Order, new_id)
            assert len(new.items) == 1
            it = new.items[0]
            assert it.description == "Transfer GRU Airport"
            assert it.quantity == 2
            assert it.unit_price == 800.0
            assert it.discount_value == 100.0
            assert it.total_price == 1500.0
            assert it.service_date == date(2026, 12, 20)
            assert it.op_service == "Transfer CGH Airport"
            assert it.op_driver_name == "Motorista A"
            assert it.op_pickup_location == "Hotel X"
            assert it.op_dropoff_location == "Aeroporto"
            assert it.op_passenger_name == "Fulano"
            assert it.op_flight_number == "AA123"
            assert it.op_notes == "nota op"
            # check-in e conclusão NÃO são copiados
            assert it.op_driver_status is None
            assert it.op_completed_at is None

    def test_duplicar_nao_copia_parcelas(self, testing_app, admin_client):
        oid = _seed_order(testing_app)
        r = admin_client.post(f"/orders/{oid}/duplicate", follow_redirects=False)
        new_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
        with testing_app.app_context():
            new = db.session.get(Order, new_id)
            assert len(new.payments) == 0

    def test_duplicar_de_outra_empresa_404(self, testing_app, admin_client):
        # SO de outro company_id não deve ser acessível
        with testing_app.app_context():
            company = Company.query.first()
            other_co = Company.query.filter(Company.id != company.id).first()
            admin = User.query.filter_by(email=ADMIN_EMAIL).first()
            if other_co is None:
                pytest.skip("sem segunda empresa no banco de teste")
            order = Order(company_id=other_co.id, number="SO-OTHER-1",
                          status="novo", created_by=admin.id)
            db.session.add(order)
            db.session.commit()
            oid = order.id
        r = admin_client.post(f"/orders/{oid}/duplicate", follow_redirects=False)
        assert r.status_code == 404

    def test_duplicar_exige_login(self, testing_app):
        oid = _seed_order(testing_app)
        anon = testing_app.test_client()
        r = anon.post(f"/orders/{oid}/duplicate", follow_redirects=False)
        assert r.status_code in (301, 302, 401, 403)
