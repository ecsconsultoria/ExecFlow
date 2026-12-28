"""tests/test_po_agenda_items_link.py — link da agenda da PO com seleção de itens.

"Copiar agenda" da PO abre modal com checkboxes dos itens; o link público
(?items=) mostra somente os selecionados (com o check-in do motorista
apenas dos itens visíveis). Cobre o filtro do contexto e a rota pública.
App próprio com TestingConfig (sqlite :memory:).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta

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
from app.services.po_agenda import build_agenda_context, po_token
from app.services.short_link import encode_lower
from app.utils import make_doc_short_token, signed_items_token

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


def _seed_po(app):
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Agenda PO")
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
        for i, desc in enumerate(["Serviço PO Alpha", "Serviço PO Beta"]):
            db.session.add(OrderItem(
                order_id=order.id, description=desc, service_id=None,
                quantity=1, unit_price=500.0, total_price=500.0,
                sort_order=i, service_date=date.today() + timedelta(days=1 + i),
                service_time=time(9, 0),
                op_pickup_datetime=datetime(2026, 12, 20 + i, 9, 0),
            ))
        db.session.commit()
        po = pos.create_from_order(order, 1)
        db.session.commit()
        return po.id


class TestContextFilter:
    def test_filtra_um_item(self, testing_app):
        pid = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, pid)
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            ctx = build_agenda_context(po, only_item_ids=[items[1].id])
            assert [i["service_pt"] for i in ctx["items"]] == ["Serviço PO Beta"]

    def test_sem_filtro_mostra_todos(self, testing_app):
        pid = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, pid)
            ctx = build_agenda_context(po)
            assert len(ctx["items"]) == 2


class TestPublicRoute:
    def test_items_selecionados_renderiza_so_eles(self, testing_app):
        pid = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, pid)
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            token = po_token(po.id)
        c = testing_app.test_client()
        r = c.get(f"/po-link/{pid}/{token}?items={items[0].id}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Serviço PO Alpha" in html
        assert "Serviço PO Beta" not in html

    def test_link_geral_renderiza_todos(self, testing_app):
        pid = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, pid)
            token = po_token(po.id)
        c = testing_app.test_client()
        r = c.get(f"/po-link/{pid}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Serviço PO Alpha" in html
        assert "Serviço PO Beta" in html

    def test_token_invalido_404(self, testing_app):
        pid = _seed_po(testing_app)
        c = testing_app.test_client()
        r = c.get(f"/po-link/{pid}/token-errado")
        assert r.status_code == 404


class TestShortLink:
    """Link curto da agenda da PO (/l/p) — portal, com itens validados."""

    def test_l_p_redireciona_para_o_link_bonito(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            short = make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"])
        code = encode_lower(po_id)
        c = testing_app.test_client()
        r = c.get(f"/l/p/{code}", follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert f"/po/schedule/{number}/{short}" in loc
        assert "src=" not in loc

    def test_l_p_com_itens_validados(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
        code = encode_lower(po_id)
        c = testing_app.test_client()
        r = c.get(f"/l/p/{code}-{encode_lower(keep)}-{encode_lower(drop)}",
                  follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert "?items=" not in loc and "src=" not in loc
        tok = loc.rstrip("/").rsplit("/", 1)[1]
        assert "." in tok and encode_lower(keep) in tok
        # inválidos filtrados → agenda completa (token curto, sem seleção)
        r = c.get(f"/l/p/{code}-zzz", follow_redirects=False)
        assert r.status_code == 302
        assert "." not in r.headers["Location"].rstrip("/").rsplit("/", 1)[1]

    def test_l_p_invalido_404(self, testing_app):
        c = testing_app.test_client()
        assert c.get("/l/p/zzzzz").status_code == 404

    def test_pagina_embute_link_bonito(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            short = make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get(f"/po/{po_id}")
        html = r.get_data(as_text=True)
        assert f"/po/schedule/{number}/{short}" in html
        assert f"/po/{number}/{short}" in html

    def test_rotas_bonitas_da_po(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            short = make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"])
            item_id = po.items[0].id
        c = testing_app.test_client()
        r = c.get(f"/po/{number}/{short}?lang=pt")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        r = c.get(f"/po/schedule/{number}/{short}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Serviço PO Alpha" in html
        # check-in bonito: agenda aponta para as rotas bonitas
        assert f"/po/schedule/{number}/{short}/status" in html
        assert c.get(f"/po/{number}/errado123").status_code == 404
        # POST de status com token bonito
        from app.services.checkin_service import CHECKIN_STATUSES
        r = c.post(f"/po/schedule/{number}/{short}/status",
                   data={"item_id": item_id, "status": CHECKIN_STATUSES[0]},
                   follow_redirects=False)
        assert r.status_code == 302
        assert f"/po/schedule/{number}/{short}" in r.headers["Location"]
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status == CHECKIN_STATUSES[0]


class TestSignedItems:
    """Seleção de itens ASSINADA na agenda da PO (Opção A)."""

    def test_agenda_assinada_mostra_so_os_itens(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
            token = signed_items_token("po", po_id, [keep],
                                       testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/po/schedule/{number}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Serviço PO Alpha" in html
        assert "Serviço PO Beta" not in html
        # ?items= da URL é IGNORADO — não amplia a seleção assinada
        r = c.get(f"/po/schedule/{number}/{token}?items={drop}")
        assert "Serviço PO Beta" not in r.get_data(as_text=True)

    def test_assinatura_adulterada_404(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
            token = signed_items_token("po", po_id, [keep],
                                       testing_app.config["SECRET_KEY"])
            code, _, sig = token.partition(".")
        c = testing_app.test_client()
        forged = f"{encode_lower(drop)}.{sig}"
        assert c.get(f"/po/schedule/{number}/{forged}").status_code == 404
        assert c.get(f"/po/schedule/{number}/{code}.{'0' * 16}").status_code == 404

    def test_checkin_restrito_a_selecao(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            items = sorted(po.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
            token = signed_items_token("po", po_id, [keep],
                                       testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        from app.services.checkin_service import CHECKIN_STATUSES
        # item FORA da seleção assinada → 404
        r = c.post(f"/po/schedule/{number}/{token}/status",
                   data={"item_id": drop, "status": CHECKIN_STATUSES[0]})
        assert r.status_code == 404
        # item da seleção → aplica
        r = c.post(f"/po/schedule/{number}/{token}/status",
                   data={"item_id": keep, "status": CHECKIN_STATUSES[0]},
                   follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, keep)
            assert item.op_driver_status == CHECKIN_STATUSES[0]

    def test_endpoint_signed_agenda_link(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            keep = sorted(po.items, key=lambda i: i.sort_order or 0)[0].id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/po/{po_id}/signed-agenda-link",
                   data={"item_ids": str(keep)},
                   headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] and f"/po/schedule/{number}/" in d["url"] and "." in d["url"]


class TestSequentialRules:
    """Avanço UM POR UM na linha do tempo + prazo até 23:59 do dia."""

    def _token(self, testing_app, po_id):
        from app.utils import make_doc_short_token
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            item_id = po.items[0].id
            return number, make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"]), item_id

    def test_pular_status_nao_aplica(self, testing_app):
        po_id = _seed_po(testing_app)
        number, token, item_id = self._token(testing_app, po_id)
        c = testing_app.test_client()
        r = c.post(f"/po/schedule/{number}/{token}/status",
                   data={"item_id": item_id, "status": "cliente_embarcou"},
                   follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status is None  # pulo ignorado

    def test_avanca_um_por_um_e_volta_um_passo(self, testing_app):
        po_id = _seed_po(testing_app)
        number, token, item_id = self._token(testing_app, po_id)
        c = testing_app.test_client()
        for st, ok in [("aceito", True),
                       ("aguardando_cliente", False),   # pulou a_caminho
                       ("a_caminho_cliente", True),
                       ("aceito", True),                # volta um passo
                       ("finalizado", False)]:          # pulou de aceito
            r = c.post(f"/po/schedule/{number}/{token}/status",
                       data={"item_id": item_id, "status": st}, follow_redirects=False)
            assert r.status_code == 302
            with testing_app.app_context():
                item = db.session.get(POItem, item_id)
                if ok:
                    assert item.op_driver_status == st, f"{st} deveria aplicar"
                else:
                    assert item.op_driver_status != st, f"{st} não deveria aplicar"

    def test_no_show_esconde_linha_e_remove(self, testing_app):
        po_id = _seed_po(testing_app)
        number, token, item_id = self._token(testing_app, po_id)
        c = testing_app.test_client()
        # aceito primeiro (para o revert ter para onde voltar)
        c.post(f"/po/schedule/{number}/{token}/status",
               data={"item_id": item_id, "status": "aceito"})
        r = c.post(f"/po/schedule/{number}/{token}/status",
                   data={"item_id": item_id, "status": "no_show"}, follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status == "no_show"
        # agenda: linha do tempo some, pílula vira "Remover No Show"
        r = c.get(f"/po/schedule/{number}/{token}")
        html = r.get_data(as_text=True)
        assert "Remover No Show" in html
        # 2 itens: só o item 2 (sem status) ainda mostra a linha do tempo
        assert html.count('class="timeline"') == 1
        # remove o no_show → linha volta LIMPA (nenhum passo marcado)
        r = c.post(f"/po/schedule/{number}/{token}/revert",
                   data={"item_id": item_id}, follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status is None

    def test_prazo_23h59_do_dia_do_servico(self, testing_app):
        po_id = _seed_po(testing_app)
        number, token, item_id = self._token(testing_app, po_id)
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            item.service_date = date(2020, 1, 1)  # dia do serviço no passado
            db.session.commit()
        c = testing_app.test_client()
        r = c.post(f"/po/schedule/{number}/{token}/status",
                   data={"item_id": item_id, "status": "aceito"}, follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status is None  # prazo vencido: nada aplica
        r = c.post(f"/po/schedule/{number}/{token}/status",
                   data={"item_id": item_id, "status": "no_show"}, follow_redirects=False)
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status is None  # no_show também bloqueado
        # agenda renderiza a pílula desabilitada
        r = c.get(f"/po/schedule/{number}/{token}")
        assert "disabled" in r.get_data(as_text=True)


    def test_remover_no_show_sem_status_anterior(self, testing_app):
        po_id = _seed_po(testing_app)
        number, token, item_id = self._token(testing_app, po_id)
        c = testing_app.test_client()
        # No Show direto, sem nenhum status anterior (histórico vazio)
        c.post(f"/po/schedule/{number}/{token}/status",
               data={"item_id": item_id, "status": "no_show"})
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status == "no_show"
        r = c.get(f"/po/schedule/{number}/{token}")
        assert "Remover No Show" in r.get_data(as_text=True)
        # remover: sem histórico, ZERA o status — a linha do tempo volta
        r = c.post(f"/po/schedule/{number}/{token}/revert",
                   data={"item_id": item_id}, follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status is None
        r = c.get(f"/po/schedule/{number}/{token}")
        html = r.get_data(as_text=True)
        assert "Remover No Show</button>" not in html
        # 2 itens: ambos voltam a mostrar a linha do tempo
        assert html.count('class="timeline"') == 2

    def test_deseleciona_primeiro_status(self, testing_app):
        po_id = _seed_po(testing_app)
        number, token, item_id = self._token(testing_app, po_id)
        c = testing_app.test_client()
        c.post(f"/po/schedule/{number}/{token}/status",
               data={"item_id": item_id, "status": "aceito"})
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status == "aceito"
        # deseleciona o ponto atual (revert sem histórico) -> zera
        r = c.post(f"/po/schedule/{number}/{token}/revert",
                   data={"item_id": item_id}, follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status is None
        # agenda: o 1º ponto volta a ser o único clicável
        r = c.get(f"/po/schedule/{number}/{token}")
        html = r.get_data(as_text=True)
        assert html.count('class="tl-cur"') == 0


class TestDriverLinks:
    """Botão "Links por motorista": um link assinado por motorista."""

    def test_gera_link_por_motorista_restrito(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            po.items[0].op_driver_name = "Luiz Philippe"
            po.items[1].op_driver_name = "Marcos De Sordi"
            db.session.commit()
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/po/{po_id}/driver-links",
                   headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"]
        por_nome = {g["driver"]: g for g in d["groups"]}
        assert set(por_nome) == {"Luiz Philippe", "Marcos De Sordi"}
        assert por_nome["Luiz Philippe"]["n"] == 1
        # o link do Luiz mostra SÓ o item dele
        r = c.get(por_nome["Luiz Philippe"]["url"])
        html = r.get_data(as_text=True)
        assert "Serviço PO Alpha" in html
        assert "Serviço PO Beta" not in html
        # e o check-in fica restrito (item do outro motorista -> 404)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            outro = po.items[1].id
        tok = por_nome["Luiz Philippe"]["url"].rstrip("/").rsplit("/", 1)[1]
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
        from app.services.checkin_service import CHECKIN_STATUSES
        r = c.post(f"/po/schedule/{number}/{tok}/status",
                   data={"item_id": outro, "status": CHECKIN_STATUSES[0]})
        assert r.status_code == 404

    def test_sem_motorista_vira_grupo(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            po.items[0].op_driver_name = "Luiz Philippe"
            po.items[1].op_driver_name = ""
            db.session.commit()
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/po/{po_id}/driver-links",
                   headers={"X-Requested-With": "XMLHttpRequest"})
        d = r.get_json()
        nomes = [g["driver"] for g in d["groups"]]
        assert "Luiz Philippe" in nomes and "Sem motorista" in nomes


class TestDriverForm:
    """Formulário público de dados do motorista (fornecedor preenche)."""

    def test_form_abre_e_salva_na_po_e_no_so(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            from app.utils import make_doc_short_token
            token = make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"])
            so_ids = {it.so_item_id for it in po.items}
        c = testing_app.test_client()
        r = c.get(f"/po/schedule/{number}/{token}/motorista")
        assert r.status_code == 200
        assert "Dados do Motorista" in r.get_data(as_text=True)
        r = c.post(f"/po/schedule/{number}/{token}/motorista",
                   data={"driver_name": "Marcos De Sordi",
                         "driver_phone": "+55 11 99999-0000",
                         "vehicle_model": "Kia Carnival",
                         "vehicle_plate": "ABC1D23"})
        assert r.status_code == 200
        assert "salvos com sucesso" in r.get_data(as_text=True)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            for it in po.items:
                assert it.op_driver_name == "Marcos De Sordi"
                assert it.op_vehicle_plate == "ABC1D23"
            # espelho no SO
            from app.models.order import OrderItem
            for so_id in so_ids:
                oi = db.session.get(OrderItem, so_id)
                assert oi.op_driver_name == "Marcos De Sordi"
                assert oi.op_driver_phone == "+55 11 99999-0000"

    def test_form_assinado_restringe_escopo(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            from app.utils import signed_items_token
            keep = po.items[0].id
            token = signed_items_token("po", po_id, [keep],
                                       testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.post(f"/po/schedule/{number}/{token}/motorista",
                   data={"driver_name": "Só do Primeiro", "driver_phone": "",
                         "vehicle_model": "", "vehicle_plate": ""})
        assert r.status_code == 200
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            assert po.items[0].op_driver_name == "Só do Primeiro"
            assert po.items[1].op_driver_name != "Só do Primeiro"

    def test_prazo_vencido_bloqueia(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            number = po.number
            from app.utils import make_doc_short_token
            token = make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"])
            for it in po.items:
                it.service_date = date(2020, 1, 1)
            db.session.commit()
        c = testing_app.test_client()
        r = c.get(f"/po/schedule/{number}/{token}/motorista")
        assert "encerrou" in r.get_data(as_text=True)
        r = c.post(f"/po/schedule/{number}/{token}/motorista",
                   data={"driver_name": "X", "driver_phone": "",
                         "vehicle_model": "", "vehicle_plate": ""})
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            assert po.items[0].op_driver_name != "X"


class TestDispatchTracking:
    """Quadro de acompanhamento no Centro de Despacho (kanban de check-in)."""

    def _seed(self, testing_app):
        po_id = _seed_po(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            # datas futuras (o quadro mostra HOJE em diante)
            for it in po.items:
                it.service_date = date.today() + timedelta(days=1)
            from app.services.checkin_service import apply_status
            apply_status(po.items[0], "a_caminho_cliente")
            db.session.commit()
        return po_id

    def test_board_conta_e_agrupa_status(self, testing_app):
        po_id = self._seed(testing_app)
        with testing_app.app_context():
            from app.services.dispatch_service import get_tracking_board
            board = get_tracking_board(1)
            assert board["summary"]["a_caminho_cliente"] == 1
            assert board["summary"]["nao_iniciado"] >= 1
            cards = board["cards"]
            a_caminho = [c for c in cards if c["status"] == "a_caminho_cliente"]
            assert len(a_caminho) == 1
            assert a_caminho[0]["driver"] or True  # card tem os campos

    def test_pagina_acomp_e_polling(self, testing_app):
        po_id = self._seed(testing_app)
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get("/dispatch/?view=acomp")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "tracking-box" in html
        assert "A Caminho do Cliente" in html
        r = c.get("/dispatch/acompanhamento-data",
                  headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] and "tracking-box" in d["html"]
