"""tests/test_so_po_date_sync_link.py — espelhamento SO<->PO por vínculo estável.

Regressão do bug de datas: a sincronização casava itens por POSIÇÃO
(sort_order) + service_id e, com POs de subconjunto, sobrescrevia datas de
itens errados do mesmo tipo de serviço. Agora o casamento é pelo vínculo
so_item_id gravado na criação da PO; itens sem vínculo nunca são tocados.
App próprio com TestingConfig (sqlite :memory:).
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
from app.services import order_service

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


def _seed_order(app, n=2):
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Sync Link")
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
        for i in range(n):
            db.session.add(OrderItem(
                order_id=order.id, description=f"Transfer {i + 1}",
                service_id=None,
                quantity=1, unit_price=500.0, total_price=500.0,
                sort_order=i, service_date=date(2026, 12, 20 + i),
                service_time=time(9, 0),
            ))
        db.session.commit()
        return order.id


def _items(oid):
    return sorted(OrderItem.query.filter_by(order_id=oid).all(),
                  key=lambda i: i.sort_order or 0)


class TestCreationLink:
    def test_criacao_grava_vinculo_estavel(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1)
            db.session.commit()
            so_ids = [i.id for i in _items(oid)]
            po_items = sorted(po.items, key=lambda i: i.sort_order or 0)
            assert [i.so_item_id for i in po_items] == so_ids

    def test_selecao_parcial_grava_vinculos_corretos(self, testing_app):
        oid = _seed_order(testing_app, n=3)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            so_items = _items(oid)
            po = pos.create_from_order(order, 1, item_ids=[so_items[0].id, so_items[2].id])
            db.session.commit()
            po_items = sorted(po.items, key=lambda i: i.sort_order or 0)
            assert [i.so_item_id for i in po_items] == [so_items[0].id, so_items[2].id]


class TestSyncByLink:
    def test_edicao_na_so_atualiza_so_o_item_vinculado(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            pos.create_from_order(order, 1)
            db.session.commit()
            so_items = _items(oid)
            order_service.update_item(so_items[0], {
                "service_date": "2026-12-25", "service_time": "10:30",
            })
            db.session.commit()
            po_items = sorted(PurchaseOrder.query.filter_by(order_id=oid).first().items,
                              key=lambda i: i.sort_order or 0)
            # item 0 vinculado atualizado; item 1 (mesmo tipo em outra data) intacto
            assert po_items[0].service_date == date(2026, 12, 25)
            assert po_items[0].service_time == time(10, 30)
            assert po_items[0].op_pickup_datetime == datetime(2026, 12, 25, 10, 30)
            assert po_items[1].service_date == date(2026, 12, 21)
            # pickup do item 1 continua o da CRIACAO (21/12 09:00) — nao foi tocado
            assert po_items[1].op_pickup_datetime == datetime(2026, 12, 21, 9, 0)

    def test_po_subconjunto_nao_recebe_data_de_item_nao_selecionado(self, testing_app):
        oid = _seed_order(testing_app, n=3)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            so_items = _items(oid)
            # PO so com o 3o item (data 22/12)
            pos.create_from_order(order, 1, item_ids=[so_items[2].id])
            db.session.commit()
            # edita o 1o item da SO (nao selecionado na PO)
            order_service.update_item(so_items[0], {"service_date": "2026-12-25"})
            db.session.commit()
            po_item = PurchaseOrder.query.filter_by(order_id=oid).first().items[0]
            assert po_item.so_item_id == so_items[2].id
            # continua com a data do item vinculado (22/12), NAO 25/12
            assert po_item.service_date == date(2026, 12, 22)

    def test_edicao_na_po_atualiza_so_o_item_vinculado_da_so(self, testing_app):
        oid = _seed_order(testing_app, n=3)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            so_items = _items(oid)
            po = pos.create_from_order(order, 1, item_ids=[so_items[1].id])
            db.session.commit()
            po_item = po.items[0]
            pos.update_item(po_item, {"service_date": "2026-12-30", "service_time": "11:00"})
            db.session.commit()
            assert so_items[1].service_date == date(2026, 12, 30)
            assert so_items[1].op_pickup_datetime == datetime(2026, 12, 30, 11, 0)
            # demais itens da SO intactos
            assert so_items[0].service_date == date(2026, 12, 20)
            assert so_items[2].service_date == date(2026, 12, 22)

    def test_item_sem_vinculo_nunca_e_tocado(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            so_items = _items(oid)
            po = pos.create_from_order(order, 1)
            # simula item legado (sem vinculo) — ex.: PO criada antes da migracao
            po.items[0].so_item_id = None
            db.session.commit()
            order_service.update_item(so_items[0], {"service_date": "2026-12-25"})
            db.session.commit()
            # o item legado mantem a data original (sem sobrescrita)
            assert po.items[0].service_date == date(2026, 12, 20)
            # o vinculado (item 1 da PO <- item 2 da SO) nao foi atingido
            assert po.items[1].service_date == date(2026, 12, 21)

    def test_duplicar_item_de_po_nao_copia_vinculo(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1)
            db.session.commit()
            dup = pos.duplicate_item(po.items[0])
            db.session.commit()
            assert dup.so_item_id is None
            assert dup.service_date == date(2026, 12, 20)  # data copiada, vinculo nao
