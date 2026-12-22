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
from app.models.service import Service, State
from app.models.user import User
from app.models.audit import AuditLog
from app.services import purchase_order_service as pos

ADMIN_EMAIL = "admin@executivecarsp.com"
ADMIN_PWD = "admin123"

SVC_GIG = "Transfer GIG Airport"   # nome do serviço no catálogo
OP_BSB = "Transfer BSB Airport"    # serviço operacional editado no SO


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
        # serviço do catálogo com nome diferente do serviço operacional
        # (caso do PO 134: catálogo GIG × operacional BSB)
        svc = Service.query.filter_by(
            company_id=company.id, name=SVC_GIG,
            state_id=State.query.first().id).first()
        if svc is None:
            svc = Service(company_id=company.id, state_id=State.query.first().id,
                          name=SVC_GIG, is_active=True)
            db.session.add(svc)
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
        # description original ≠ serviço operacional (caso do PO 132/134)
        db.session.add(OrderItem(
            order_id=order.id, description="Transfer GIG Airport",
            service_id=svc.id, quantity=1, unit_price=999.0, total_price=999.0,
            sort_order=0, service_date=date(2026, 12, 20),
            service_time=time(14, 30),
            op_pickup_datetime=datetime(2026, 12, 20, 14, 30),
            op_service=OP_BSB,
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

    def test_pagina_da_po_mostra_servico_operacional_no_modal(self, testing_app):
        """Regressão (PO 134): o modal operacional da PO priorizava o nome do
        serviço do CATÁLOGO (service.name) e mostrava o serviço errado;
        deve priorizar a description, que agora carrega o serviço operacional
        copiado do SO."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po_id = po.id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        assert r.status_code == 200
        r = c.get(f"/po/{po_id}")
        html = r.get_data(as_text=True)
        assert 'data-op-service="Transfer BSB Airport"' in html
        assert 'data-op-service="Transfer GIG Airport"' not in html


class TestAddItemsFromSo:
    """Adicionar itens do SO a uma PO EXISTENTE (não-destrutivo)."""

    def _seed_extra(self, app):
        oid = _seed_order(app)
        with app.app_context():
            order = db.session.get(Order, oid)
            db.session.add(OrderItem(
                order_id=order.id, description="Transfer GIG Airport",
                service_id=None, quantity=1, unit_price=50.0, total_price=50.0,
                sort_order=1, service_date=date(2026, 12, 21),
                service_time=time(9, 0),
                op_pickup_datetime=datetime(2026, 12, 21, 9, 0),
                op_service="Transfer CGH Airport",
            ))
            db.session.commit()
            return order.id, order.items[1].id

    def test_adiciona_somente_itens_nao_vinculados(self, testing_app):
        oid, novo_id = self._seed_extra(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            assert len(po.items) == 1
            created = pos.add_items_from_so(po, order, [it.id for it in order.items])
            db.session.commit()
            # só o item novo entra (o primeiro já está vinculado)
            assert [c.so_item_id for c in created] == [novo_id]
            assert len(po.items) == 2
            novo = po.items[-1]
            assert novo.description == "Transfer CGH Airport"  # op_service copiado
            assert novo.op_pickup_datetime == datetime(2026, 12, 21, 9, 0)
            assert novo.sort_order == 1  # entra no final
            # segunda chamada: nada duplica
            assert pos.add_items_from_so(po, order, [it.id for it in order.items]) == []

    def test_rota_so_add_item_to_po(self, testing_app):
        oid, novo_id = self._seed_extra(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po_id = po.id
            item_id = novo_id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/orders/{oid}/items/{item_id}/add-to-po",
                   data={"po_id": po_id}, follow_redirects=True)
        assert r.status_code == 200
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            assert len(po.items) == 2
            assert po.items[-1].so_item_id == novo_id
            assert po.items[-1].description == "Transfer CGH Airport"

    def test_rota_so_item_ja_vinculado_nao_duplica(self, testing_app):
        oid, _ = self._seed_extra(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po_id = po.id
            vinculado = order.items[0].id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/orders/{oid}/items/{vinculado}/add-to-po",
                   data={"po_id": po_id}, follow_redirects=True)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            assert len(po.items) == 1

    def test_rota_so_po_de_outro_pedido_bloqueada(self, testing_app):
        oid, novo_id = self._seed_extra(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            # cria OUTRO SO e PO
            outro = Order(
                company_id=order.company_id, client_id=order.client_id,
                number=f"SO-OUTRO-{uuid.uuid4().hex[:8]}", status="aberto",
                client_name=order.client_name, language="pt", billing_type="recibo",
                total_amount=100.0, payment_method="PIX", payment_terms="À vista",
                emission_date=date.today(), created_by=order.created_by,
            )
            db.session.add(outro)
            db.session.flush()
            db.session.add(OrderItem(
                order_id=outro.id, description="Outro Item", service_id=None,
                quantity=1, unit_price=10.0, total_price=10.0, sort_order=0,
            ))
            po_outro = pos.create_from_order(outro, 1, item_ids=[outro.items[0].id])
            db.session.commit()
            po_id, po_outro_id = po.id, po_outro.id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/orders/{oid}/items/{novo_id}/add-to-po",
                   data={"po_id": po_outro_id}, follow_redirects=True)
        with testing_app.app_context():
            po_outro = db.session.get(PurchaseOrder, po_outro_id)
            assert len(po_outro.items) == 1  # nada adicionado

    def test_rota_so_item_de_outro_pedido_404(self, testing_app):
        oid, _ = self._seed_extra(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po_id = po.id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/orders/{oid}/items/999999/add-to-po", data={"po_id": po_id})
        assert r.status_code == 404




class TestSyncSoParaPo:
    """Atualizar dados operacionais do SO espelha nos itens vinculados da PO."""

    def test_atualizar_op_do_so_espelha_na_po(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            from app.services import order_service
            order_service.update_item_operational(order.items[0], {
                "op_pickup_location": "BSB Airport",
                "op_dropoff_location": "Hotel Novo",
                "op_passenger_name": "Qiana",
                "op_driver_name": "Luiz",
                "op_driver_phone": "+55 61 99813-3935",
                "op_vehicle_model": "Jeep Commander",
                "op_vehicle_plate": "SHI3G31",
                "op_flight_number": "LA3793",
                "op_notes": "Receptivo atualizado",
                "op_service": "Transfer BSB Airport",
            })
            poi = po.items[0]
            assert poi.op_pickup_location == "BSB Airport"
            assert poi.op_dropoff_location == "Hotel Novo"
            assert poi.op_passenger_name == "Qiana"
            assert poi.op_driver_name == "Luiz"
            assert poi.op_driver_phone == "+55 61 99813-3935"
            assert poi.op_vehicle_model == "Jeep Commander"
            assert poi.op_vehicle_plate == "SHI3G31"
            assert poi.op_flight_number == "LA3793"
            assert poi.op_notes != "Receptivo atualizado"  # observações NÃO sincronizam
            assert poi.description == "Transfer BSB Airport"  # serviço espelhado

    def test_po_excluida_nao_recebe_espelho(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            po.status = "excluido"
            db.session.commit()
            from app.services import order_service
            order_service.update_item_operational(order.items[0], {
                "op_pickup_location": "Mudou",
                "op_service": "Mudou Serviço",
            })
            poi = po.items[0]
            assert poi.op_pickup_location != "Mudou"
            assert poi.description != "Mudou Serviço"

    def test_item_avulso_nao_e_tocado(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            poi = po.items[0]
            poi.so_item_id = None  # vira avulso (sem vínculo)
            db.session.commit()
            from app.services import order_service
            order_service.update_item_operational(order.items[0], {
                "op_pickup_location": "Mudou",
                "op_service": "Mudou Serviço",
            })
            assert poi.op_pickup_location != "Mudou"
            assert poi.description != "Mudou Serviço"

    def test_multiplas_pos_recebem_espelho(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po1 = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po1.status = "aberto"
            db.session.commit()
            po2 = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            from app.services import order_service
            order_service.update_item_operational(order.items[0], {
                "op_pickup_location": "Em Dois Lugares",
                "op_service": "Serviço em Dois",
            })
            for po in (po1, po2):
                assert po.items[0].op_pickup_location == "Em Dois Lugares"
                assert po.items[0].description == "Serviço em Dois"


class TestSyncPoParaSoCampos:
    """Atualizar dados operacionais da PO espelha TODOS os campos no SO."""

    def test_atualizar_op_da_po_espelha_no_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            poi = po.items[0]
            pos.update_item_operational(poi, {
                "op_pickup_location": "GIG Airport T2",
                "op_dropoff_location": "Hotel Emiliano",
                "op_passenger_name": "Qiana",
                "op_passenger_phone": "+55 21 98888-7777",
                "op_flight_number": "AA905",
                "op_notes": "Receptivo atualizado",
            })
            db.session.commit()
            from app.models.order import OrderItem
            oi = db.session.get(OrderItem, poi.so_item_id)
            assert oi.op_pickup_location == "GIG Airport T2"
            assert oi.op_dropoff_location == "Hotel Emiliano"
            assert oi.op_passenger_name == "Qiana"
            assert oi.op_passenger_phone == "+55 21 98888-7777"
            assert oi.op_flight_number == "AA905"
            assert oi.op_notes != "Receptivo atualizado"  # observações NÃO sincronizam


class TestEditServicoAtualizaOperacional:
    """Editar o serviço do item no SO atualiza o texto operacional (op_service)."""

    def test_edicao_do_servico_atualiza_op_service_e_a_po(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            assert it.op_service == "Transfer BSB Airport"  # seed
            from app.services import order_service
            order_service.update_item(it, {"description": "Transfer GRU Airport"})
            db.session.commit()
            assert it.op_service == "Transfer GRU Airport"
            # PO criada DEPOIS da edição usa o texto novo
            po = pos.create_from_order(order, 1, item_ids=[it.id])
            db.session.commit()
            assert po.items[0].description == "Transfer GRU Airport"


class TestEspelhoServicoOperacionalEditar:
    """O serviço editado nos dados operacionais espelha no editar item (e vice-versa)."""

    def test_operacional_espelha_na_description(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            from app.services import order_service
            order_service.update_item_operational(it, {"op_service": "Serviço Novo Operacional"})
            db.session.commit()
            assert it.op_service == "Serviço Novo Operacional"
            assert it.description == "Serviço Novo Operacional"  # espelho p/ editar item

    def test_editar_item_espelha_no_operacional(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            from app.services import order_service
            order_service.update_item(it, {"description": "Serviço Novo Edição"})
            db.session.commit()
            assert it.description == "Serviço Novo Edição"
            assert it.op_service == "Serviço Novo Edição"

    def test_pagina_mostra_op_service_no_modal(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            order.items[0].op_service = "Texto Operacional Visível"
            db.session.commit()
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get(f"/orders/{oid}")
        html = r.get_data(as_text=True)
        assert "Texto Operacional Visível" in html


class TestDescontoItem:
    """Desconto POR ITEM na tela de SO (coluna entre Unit e Total)."""

    def test_update_item_com_desconto_recalcula_total(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            from app.services import order_service
            order_service.update_item(it, {"discount": "100,00"})
            db.session.commit()
            # unit 999,00 * qtd 1 - 100,00 = 899,00
            assert it.discount_value == 100.0
            assert it.total_price == 899.0
            assert order.total_amount == 899.0

    def test_save_all_aplica_desconto_inline(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it_id = order.items[0].id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        import re as _re
        r = c.get(f"/orders/{oid}")
        tok = _re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r.get_data(as_text=True)).group(1)
        r = c.post(f"/orders/{oid}/save-all",
                   data={"csrf_token": tok, f"item_discount_{it_id}": "150,00"},
                   follow_redirects=True)
        assert r.status_code == 200
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            assert it.discount_value == 150.0
            assert it.total_price == 849.0  # 999 - 150

    def test_desconto_nao_deixa_total_negativo(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            from app.services import order_service
            order_service.update_item(it, {"discount": "99999,00"})
            db.session.commit()
            assert it.total_price == 0.0

    def test_pagina_tem_coluna_e_campo_desconto(self, testing_app):
        oid = _seed_order(testing_app)
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get(f"/orders/{oid}")
        html = r.get_data(as_text=True)
        assert ">Desconto<" in html
        assert "item_discount_" in html


class TestListaSoColunaPo:
    """A listagem de SO mostra a coluna Nº PO (após Nº RFQ)."""

    def test_listagem_mostra_po_vinculada(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po_number = po.number
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get("/orders/")
        html = r.get_data(as_text=True)
        assert ">Nº PO<" in html
        assert po_number in html

    def test_listagem_com_varias_pos_mostra_dropdown(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            from app.models.supplier import Supplier
            sup = Supplier(company_id=order.company_id, name="Fornecedor Teste")
            db.session.add(sup)
            db.session.flush()
            po1 = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po1.status = "aberto"
            po1.supplier_id = sup.id
            db.session.commit()
            po2 = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            po2.supplier_id = sup.id
            db.session.commit()
            n1, n2 = po1.number, po2.number
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get("/orders/")
        html = r.get_data(as_text=True)
        assert n1 in html and n2 in html
        assert "Fornecedor Teste" in html
        assert '">2 POs<' not in html  # botão agora mostra o nº do primeiro PO
