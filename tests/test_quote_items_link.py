"""tests/test_quote_items_link.py — link do orçamento (RFQ) com seleção de itens.

"Copiar link" da RFQ abre modal com checkboxes dos itens; o link público
(?items=) mostra somente os selecionados com o total recalculado para a
soma deles (cobrança PayPal/Pix acompanha). App próprio com TestingConfig.
"""
from __future__ import annotations

import uuid
from datetime import date

import pytest

from app import create_app
from app.extensions import db
from app.models.client import Client
from app.models.company import Company
from app.models.quote import Quote, QuoteItem, QuoteInclusion
from app.models.order import Order, OrderItem
from app.models.purchase_order import PurchaseOrder, POItem, POPayment
from app.models.financial import FinancialRecord, AccountReceivable
from app.models.user import User
from app.models.audit import AuditLog
from app.services.quote_html import build_context, public_token
from app.services.short_link import encode_lower
from app.utils import make_quote_short_token, signed_items_token
from app.blueprints.public_quotes.routes import _parse_item_ids, _selected_total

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
                      OrderItem, Order, QuoteInclusion, QuoteItem, Quote, Client):
            model.query.delete()
        db.session.commit()
    yield


def _seed_quote(app):
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Link RFQ")
        db.session.add(client)
        db.session.flush()
        quote = Quote(
            company_id=company.id, client_id=client.id,
            number=f"RFQ-TEST-{uuid.uuid4().hex[:8]}",
            status="pendente", total_amount=900.0, created_by=admin.id,
        )
        db.session.add(quote)
        db.session.flush()
        for i, (desc, price) in enumerate([
            ("Transfer RFQ Alpha", 300.0),
            ("Transfer RFQ Beta", 500.0),
            ("Transfer RFQ Gamma", 100.0),
        ]):
            db.session.add(QuoteItem(
                quote_id=quote.id, description=desc, quantity=1,
                unit_price=price, total_price=price, sort_order=i,
                service_date=date(2026, 12, 20 + i),
            ))
        db.session.commit()
        return quote.id


class TestContextFilter:
    def test_filtra_itens_e_recalcula_total(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            items = sorted(quote.items, key=lambda i: i.sort_order or 0)
            ctx = build_context(quote, only_item_ids=[items[0].id, items[1].id])
            assert len(ctx["items"]) == 2
            assert ctx["total"] == 800.0  # 300 + 500 (Gamma fora)

    def test_sem_filtro_total_integral(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            ctx = build_context(quote)
            assert len(ctx["items"]) == 3
            assert ctx["total"] == 900.0


class TestPublicRoute:
    def test_link_com_selecao_mostra_so_os_itens(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            items = sorted(quote.items, key=lambda i: i.sort_order or 0)
            token = public_token(quote.id)
            number = quote.number
        c = testing_app.test_client()
        r = c.get(f"/q/{number}/{token}?items={items[0].id},{items[1].id}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer RFQ Alpha" in html
        assert "Transfer RFQ Beta" in html
        assert "Transfer RFQ Gamma" not in html

    def test_link_geral_mostra_todos(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            token = public_token(quote.id)
            number = quote.number
        c = testing_app.test_client()
        r = c.get(f"/q/{number}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer RFQ Gamma" in html


class TestSelectedTotal:
    def test_total_selecionado_para_cobranca(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            items = sorted(quote.items, key=lambda i: i.sort_order or 0)
            with testing_app.test_request_context(
                    f"/x?items={items[0].id},{items[2].id}"):
                assert _parse_item_ids(quote) == [items[0].id, items[2].id]
                assert _selected_total(quote) == 400.0

    def test_sem_filtro_total_integral_para_cobranca(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            with testing_app.test_request_context("/x"):
                assert _parse_item_ids(quote) is None
                assert _selected_total(quote) == 900.0


class TestShortLinks:
    """Links curtos do RFQ (/l/q e /l/qi) — Opção A da padronização."""

    def test_l_q_redireciona_para_o_portal(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
        code = encode_lower(qid)
        c = testing_app.test_client()
        r = c.get(f"/l/q/{code}", follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert f"/quote/{number}/" in loc
        # link bonito: token curto de 8 chars, sem ?src (a barra mostra o bonito)
        from app import create_app as _ca
        with testing_app.app_context():
            _short = make_quote_short_token(qid, testing_app.config["SECRET_KEY"])
        assert f"/{_short}" in loc and "src=" not in loc
        r2 = c.get(f"/l/q/{code}", follow_redirects=True)
        assert r2.status_code == 200
        html = r2.get_data(as_text=True)
        assert "Transfer RFQ Alpha" in html
        assert "history.replaceState" in html  # barra reescrita p/ link curto

    def test_l_qi_redireciona_para_link_assinado(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
            items = sorted(quote.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
        code = encode_lower(qid)
        c = testing_app.test_client()
        # itens válidos → redirect para o link bonito com seleção ASSINADA
        r = c.get(f"/l/qi/{code}-{encode_lower(keep)}-{encode_lower(drop)}",
                  follow_redirects=False)
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert f"/quote/{number}/" in loc
        assert "?items=" not in loc
        tok = loc.rstrip("/").rsplit("/", 1)[1]
        assert "." in tok and encode_lower(keep) in tok
        r2 = c.get(f"/l/qi/{code}-{encode_lower(keep)}-{encode_lower(drop)}",
                   follow_redirects=True)
        html = r2.get_data(as_text=True)
        assert "Transfer RFQ Alpha" in html
        assert "Transfer RFQ Beta" in html
        assert "Transfer RFQ Gamma" not in html
        # item inválido filtrado → link com seleção só dos válidos
        r = c.get(f"/l/qi/{code}-zzz-{encode_lower(keep)}", follow_redirects=False)
        assert r.status_code == 302
        assert encode_lower(keep) in r.headers["Location"].rstrip("/").rsplit("/", 1)[1]
        # todos inválidos → orçamento completo (token curto, sem seleção)
        r = c.get(f"/l/qi/{code}-zzz", follow_redirects=False)
        assert r.status_code == 302
        assert "." not in r.headers["Location"].rstrip("/").rsplit("/", 1)[1]

    def test_l_q_invalido_e_excluido_404(self, testing_app):
        qid = _seed_quote(testing_app)
        code = encode_lower(qid)
        c = testing_app.test_client()
        assert c.get("/l/q/zzzzz").status_code == 404
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            quote.soft_delete()
            db.session.commit()
        assert c.get(f"/l/q/{code}").status_code == 404

    def test_pagina_embute_link_bonito(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
            short = make_quote_short_token(qid, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.get(f"/quotes/{qid}")
        html = r.get_data(as_text=True)
        assert f"/quote/{number}/{short}" in html

    def test_portal_aceita_token_curto_e_completo(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
            short = make_quote_short_token(qid, testing_app.config["SECRET_KEY"])
            full = public_token(qid)
        c = testing_app.test_client()
        assert c.get(f"/quote/{number}/{short}").status_code == 200
        assert c.get(f"/quote/{number}/{full}").status_code == 200
        assert c.get(f"/quote/{number}/errado123").status_code == 404


class TestSignedItems:
    """Seleção de itens ASSINADA no link bonito do RFQ (Opção A)."""

    def test_link_assinado_mostra_so_os_itens(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
            items = sorted(quote.items, key=lambda i: i.sort_order or 0)
            keep, drop = items[0].id, items[1].id
            token = signed_items_token("quote", qid, [keep],
                                       testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/quote/{number}/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer RFQ Alpha" in html
        assert "Transfer RFQ Beta" not in html
        # ?items= da URL é IGNORADO — não amplia a seleção assinada
        r = c.get(f"/quote/{number}/{token}?items={drop}")
        assert "Transfer RFQ Beta" not in r.get_data(as_text=True)

    def test_link_assinado_adulterado_404(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
            items = sorted(quote.items, key=lambda i: i.sort_order or 0)
            keep = items[0].id
            drop = items[1].id
            token = signed_items_token("quote", qid, [keep],
                                       testing_app.config["SECRET_KEY"])
            code, _, sig = token.partition(".")
        c = testing_app.test_client()
        # troca o item no código mantendo a assinatura → 404
        forged = f"{encode_lower(drop)}.{sig}"
        assert c.get(f"/quote/{number}/{forged}").status_code == 404
        # altera a assinatura → 404
        assert c.get(f"/quote/{number}/{code}.{'0' * 16}").status_code == 404
        # item de outro RFQ → 404
        with testing_app.app_context():
            from app.models.quote import Quote as _Q
            other = _Q.query.filter(_Q.id != qid, _Q.deleted_at.is_(None)).first()
            if other:
                assert c.get(f"/quote/{number}/{encode_lower(other.id)}.{sig}").status_code == 404

    def test_endpoint_signed_link(self, testing_app):
        qid = _seed_quote(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
            keep = sorted(quote.items, key=lambda i: i.sort_order or 0)[0].id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        r = c.post(f"/quotes/{qid}/signed-link",
                   data={"item_ids": str(keep)},
                   headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] and f"/quote/{number}/" in d["url"] and "." in d["url"]
