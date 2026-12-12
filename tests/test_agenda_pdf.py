"""tests/test_agenda_pdf.py — PDF da agenda do SO (link público em PDF).

Mesmo conteúdo do link público da agenda: sem preços, com dados operacionais
(op_*) por item, identidade preto/dourado, PT e EN. App próprio com
TestingConfig (sqlite :memory:).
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
from app.services.agenda_pdf import generate_agenda_pdf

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
        client = Client(company_id=company.id, name="Cliente Agenda PDF")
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
        db.session.add(OrderItem(
            order_id=order.id, description="Transfer Teste",
            service_id=None, quantity=1, unit_price=999.0, total_price=999.0,
            sort_order=0, service_date=date(2026, 12, 20),
            service_time=time(14, 30),
            op_pickup_datetime=datetime(2026, 12, 20, 14, 30),
            op_driver_name="Marcos De Sordi", op_driver_phone="+55 11 99999-0000",
            op_vehicle_model="Kia Carnival", op_vehicle_plate="ABC1D23",
            op_pickup_location="GIG Airport", op_dropoff_location="Hotel Emiliano",
            op_passenger_name="Mr Test", op_flight_number="LA1234",
            op_notes="Receptivo na chegada",
        ))
        db.session.commit()
        return order.id


def _extract(app, order_id, lang):
    with app.app_context():
        order = db.session.get(Order, order_id)
        buf = generate_agenda_pdf(order, lang=lang)
        from pypdf import PdfReader
        reader = PdfReader(buf)
        return "\n".join(pg.extract_text() for pg in reader.pages)


class TestAgendaPdf:
    def test_pt_com_dados_operacionais_e_sem_precos(self, testing_app):
        oid = _seed_order(testing_app)
        txt = _extract(testing_app, oid, "pt")
        assert "DETALHES DA AGENDA" in txt
        assert "ITEM 1" in txt
        assert "20/12/2026 às 02:30 PM" in txt
        assert "Transfer Teste" in txt
        assert "Kia Carnival" in txt
        assert "ABC1D23" in txt
        assert "Marcos De Sordi" in txt
        assert "GIG Airport" in txt
        assert "Hotel Emiliano" in txt
        assert "Mr Test" in txt
        assert "LA1234" in txt
        assert "Receptivo na chegada" in txt
        assert "Excelência e Conforto em cada trajeto." in txt
        assert "R$" not in txt  # agenda não tem preços

    def test_en_traduzido(self, testing_app):
        oid = _seed_order(testing_app)
        txt = _extract(testing_app, oid, "en")
        assert "SCHEDULE DETAILS" in txt
        assert "12/20/2026 at 02:30 PM" in txt
        assert "PICKUP" in txt
        assert "DROP-OFF" in txt
        assert "PASSENGER" in txt
        assert "FLIGHT" in txt
        assert "Excellence and Comfort on every journey." in txt

    def test_item_sem_data_nao_gera_linha_de_data(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            it.service_date = None
            it.service_time = None
            it.op_pickup_datetime = None
            db.session.commit()
        txt = _extract(testing_app, oid, "pt")
        assert "DATA/HORA" not in txt

    def test_muitos_itens_geram_paginas_separadas(self, testing_app):
        """Regressão: new_page() sem showPage() repintava o fundo por cima do
        conteúdo na MESMA página (painéis sobrepostos). O PDF deve ter uma
        página por "página visual", com cabeçalho repetido."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            base = order.items[0]
            for i in range(14):
                db.session.add(OrderItem(
                    order_id=order.id, description=f"Serviço Extra {i + 1}",
                    service_id=None, quantity=1, unit_price=0, total_price=0,
                    sort_order=i + 1, service_date=date(2026, 12, 21 + i % 10),
                    service_time=time(10, 0),
                    op_pickup_datetime=datetime(2026, 12, 21 + i % 10, 10, 0),
                    op_driver_name="Motorista Teste", op_vehicle_model="Van",
                ))
            db.session.commit()
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            from pypdf import PdfReader
            buf = generate_agenda_pdf(order, lang="pt")
            reader = PdfReader(buf)
            n = len(reader.pages)
            assert n >= 2, f"esperava multi-página, veio {n}"
            # cada página tem o cabeçalho da marca
            for pg in reader.pages:
                assert "DETALHES DA AGENDA" in pg.extract_text()
            # o último item aparece apenas na última página
            last_txt = reader.pages[-1].extract_text()
            assert "Serviço Extra 14" in last_txt
            first_txt = reader.pages[0].extract_text()
            assert "Serviço Extra 14" not in first_txt
