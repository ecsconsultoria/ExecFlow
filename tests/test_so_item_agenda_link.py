"""tests/test_so_item_agenda_link.py — link da agenda com seleção de itens.

O botão "Copiar agenda" do SO abre um modal onde o usuário escolhe quais
itens entram no link: a página pública recebe ?items=<ids> e mostra SOMENTE
os selecionados. Cobre o filtro do contexto e a rota pública.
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
from app.services.so_agenda import build_agenda_context, so_token
from app.services import purchase_order_service as pos
from app.services.short_link import encode_lower
from app.utils import make_portal_token, make_doc_short_token, signed_items_token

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
        client = Client(company_id=company.id, name="Cliente Link Agenda")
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
        for i, desc in enumerate(["Transfer Alpha", "Transfer Beta", "Transfer Gamma"]):
            db.session.add(OrderItem(
                order_id=order.id, description=desc, service_id=None,
                quantity=1, unit_price=500.0, total_price=500.0,
                sort_order=i, service_date=date(2026, 12, 20 + i),
                service_time=time(9, 0),
                op_pickup_datetime=datetime(2026, 12, 20 + i, 9, 0),
            ))
        db.session.commit()
        return order.id


def _items(oid):
    return sorted(OrderItem.query.filter_by(order_id=oid).all(),
                  key=lambda i: i.sort_order or 0)


class TestContextFilter:
    def test_filtra_um_item(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = _items(oid)
            ctx = build_agenda_context(order, only_item_ids=[items[1].id])
            assert [i["service_pt"] for i in ctx["items"]] == ["Transfer Beta"]

    def test_filtra_varios_itens_na_ordem_do_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = _items(oid)
            ctx = build_agenda_context(order, only_item_ids=[items[2].id, items[0].id])
            # ordem do SO preservada, mesmo com ids fora de ordem
            assert [i["service_pt"] for i in ctx["items"]] == [
                "Transfer Alpha", "Transfer Gamma"]

    def test_sem_filtro_mostra_todos(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            ctx = build_agenda_context(order)
            assert len(ctx["items"]) == 3


class TestPublicRoute:
    def test_items_selecionados_renderiza_so_eles(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = _items(oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}?items={items[0].id},{items[2].id}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Gamma" in html
        assert "Transfer Beta" not in html

    def test_item_unico_legado_continua(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = _items(oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}?item={items[1].id}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Beta" in html
        assert "Transfer Alpha" not in html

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
        assert "Transfer Gamma" in html

    def test_ids_invalidos_ignorados_sem_quebrar(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = _items(oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        # id válido + inválidos: mostra só o válido
        r = c.get(f"/so-link/{oid}/{token}?items={items[0].id},99999,abc")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Beta" not in html
        # todos inválidos: agenda completa (leniente)
        r2 = c.get(f"/so-link/{oid}/{token}?items=99999")
        assert r2.status_code == 200
        html2 = r2.get_data(as_text=True)
        assert "Transfer Beta" in html2

    def test_token_invalido_404(self, testing_app):
        oid = _seed_order(testing_app)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/token-errado")
        assert r.status_code == 404


class TestPublicPdf:
    """PDF público do SO — mesmo token da agenda (padrão do link da PO:
    <base>/so-link/<id>/<token>/pdf?lang=pt|en)."""

    def test_pdf_publico_com_token_en(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}/pdf?lang=en")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(r.data))
        txt = "\n".join(pg.extract_text() for pg in reader.pages)
        assert "SALES ORDER" in txt
        assert "Transfer Alpha" in txt

    def test_pdf_publico_pt_sem_lang(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}/pdf")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"

    def test_pdf_token_invalido_404(self, testing_app):
        oid = _seed_order(testing_app)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/token-errado/pdf")
        assert r.status_code == 404

    def test_pagina_do_so_embute_link_publico_do_pdf(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            short = make_doc_short_token("so", order.id, testing_app.config["SECRET_KEY"])
            number = order.number
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get(f"/orders/{oid}")
        html = r.get_data(as_text=True)
        # links bonitos do portal (token curto)
        assert f"/so/{number}/{short}" in html
        assert f"/so/schedule/{number}/{short}" in html
        assert "copySoPdfLink" in html


class TestShortLink:
    """Link curto da agenda do SO (/l/s) — portal, com itens validados."""

    def test_l_s_redireciona_para_o_link_bonito(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            number = order.number
            short = make_doc_short_token("so", oid, testing_app.config["SECRET_KEY"])
        code = encode_lower(oid)
        c = testing_app.test_client()
        r = c.get(f"/l/s/{code}", follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert f"/so/schedule/{number}/{short}" in loc
        assert "src=" not in loc

    def test_l_s_com_itens_validados(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
        code = encode_lower(oid)
        c = testing_app.test_client()
        r = c.get(f"/l/s/{code}-{encode_lower(keep)}-{encode_lower(drop)}",
                  follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert "?items=" not in loc and "src=" not in loc
        tok = loc.rstrip("/").rsplit("/", 1)[1]
        assert "." in tok and encode_lower(keep) in tok
        # inválidos filtrados → agenda completa (token curto, sem seleção)
        r = c.get(f"/l/s/{code}-zzz", follow_redirects=False)
        assert r.status_code == 302
        assert "." not in r.headers["Location"].rstrip("/").rsplit("/", 1)[1]

    def test_l_s_invalido_404(self, testing_app):
        c = testing_app.test_client()
        assert c.get("/l/s/zzzzz").status_code == 404

    def test_pagina_embute_link_bonito(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            number = order.number
            short = make_doc_short_token("so", oid, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get(f"/orders/{oid}")
        html = r.get_data(as_text=True)
        assert f"/so/schedule/{number}/{short}" in html
        assert f"/so/{number}/{short}" in html

    def test_rotas_bonitas_do_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            number = order.number
            short = make_doc_short_token("so", oid, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/so/{number}/{short}?lang=en")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        r = c.get(f"/so/schedule/{number}/{short}")
        assert r.status_code == 200
        assert "Transfer Alpha" in r.get_data(as_text=True)
        assert c.get(f"/so/{number}/errado123").status_code == 404
        assert c.get(f"/so/schedule/{number}/errado123").status_code == 404


class TestSignedItems:
    """Seleção de itens ASSINADA na agenda do SO (Opção A)."""

    def test_agenda_assinada_mostra_so_os_itens(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            number = order.number
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
            token = signed_items_token("so", oid, [keep],
                                       testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/so/schedule/{number}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Beta" not in html
        # ?items= da URL é IGNORADO — não amplia a seleção assinada
        r = c.get(f"/so/schedule/{number}/{token}?items={drop}")
        assert "Transfer Beta" not in r.get_data(as_text=True)

    def test_assinatura_adulterada_404(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            number = order.number
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
            token = signed_items_token("so", oid, [keep],
                                       testing_app.config["SECRET_KEY"])
            code, _, sig = token.partition(".")
        c = testing_app.test_client()
        forged = f"{encode_lower(drop)}.{sig}"
        assert c.get(f"/so/schedule/{number}/{forged}").status_code == 404
        assert c.get(f"/so/schedule/{number}/{code}.{'0' * 16}").status_code == 404

    def test_endpoint_signed_agenda_link(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            number = order.number
            keep = sorted(order.items, key=lambda i: i.sort_order or 0)[0].id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/orders/{oid}/signed-agenda-link",
                   data={"item_ids": str(keep)},
                   headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] and f"/so/schedule/{number}/" in d["url"] and "." in d["url"]


class TestSoAgendaStatusReadonly:
    """Status do atendimento SOMENTE LEITURA no link da agenda do SO."""

    def test_so_agenda_mostra_status_da_po_somente_leitura(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            # fornecedor avança o status na PO
            from app.services.checkin_service import apply_status
            apply_status(po.items[0], "a_caminho_cliente")
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Status Atendimento" in html
        assert "tl-readonly" in html
        assert "Aceito" in html
        assert "A Caminho do Cliente" in html
        # somente leitura: sem formulário de check-in no link do SO
        assert 'name="item_id"' not in html

    def test_contexto_carrega_status_vinculado(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            from app.services.checkin_service import apply_status
            apply_status(po.items[0], "cliente_embarcou")
            ctx = build_agenda_context(order)
            ls = ctx["items"][0]["linked_status"]
            assert ls["status"] == "cliente_embarcou"
            assert ls["tl_steps"][3]["cur"] is True
            assert ls["tl_steps"][3]["done"] is True
            assert ls["tl_steps"][4]["done"] is False

    def test_sem_po_vinculada_nao_mostra_status(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        # seção de status não renderiza (sem a div da linha do tempo)
        assert 'class="timeline tl-readonly"' not in html


class TestSoAgendaPoExcluida:
    """PO excluída/cancelada não gera agendamento no link do SO."""

    def test_po_excluida_some_do_link_do_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            # PO excluída: só o status muda (deleted_at fica None)
            po.status = "excluido"
            db.session.commit()
            ctx = build_agenda_context(order)
            assert ctx["items"][0]["linked_status"] is None
            token = so_token(order.id)
        c = testing_app.test_client()
        r = c.get(f"/so-link/{oid}/{token}")
        assert 'class="timeline tl-readonly"' not in r.get_data(as_text=True)

    def test_po_cancelada_some_do_link_do_so(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            po.status = "cancelado"
            db.session.commit()
            ctx = build_agenda_context(order)
            assert ctx["items"][0]["linked_status"] is None


class TestOrdemPorDataHora:
    """Itens da agenda do SO ordenados por data/horário (link e PDF)."""

    def test_itens_ordenados_por_data_hora(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            # bagunça as datas: item 0 -> dia 22, item 1 -> dia 20, item 2 -> dia 21
            items[0].service_date = date(2026, 12, 22)
            items[0].op_pickup_datetime = datetime(2026, 12, 22, 9, 0)
            items[1].service_date = date(2026, 12, 20)
            items[1].op_pickup_datetime = datetime(2026, 12, 20, 9, 0)
            items[2].service_date = date(2026, 12, 21)
            items[2].op_pickup_datetime = datetime(2026, 12, 21, 9, 0)
            db.session.commit()
            ctx = build_agenda_context(order)
            ordem = [i["service_pt"] for i in ctx["items"]]
            assert ordem == ["Transfer Beta", "Transfer Gamma", "Transfer Alpha"]

    def test_itens_sem_data_vao_para_o_final(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            # item 0 sem data (iria para o início pela ordem antiga)
            items[0].service_date = None
            items[0].op_pickup_datetime = None
            db.session.commit()
            ctx = build_agenda_context(order)
            ordem = [i["service_pt"] for i in ctx["items"]]
            assert ordem == ["Transfer Beta", "Transfer Gamma", "Transfer Alpha"]
