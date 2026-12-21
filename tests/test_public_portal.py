"""tests/test_public_portal.py — Portal público (portal.executivecarsp.com).

Cobre as rotas novas /quote, /so, /so/schedule, /po, /po/schedule com o
TOKEN COMPOSTO (base36(id).assinatura) e a preservação das rotas legadas.
Nenhuma rota antiga é modificada — apenas convive.
"""
from __future__ import annotations

import io
import uuid
from datetime import date, time, timedelta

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
from app.services import purchase_order_service as pos
from app.services.checkin_service import CHECKIN_STATUSES
from app.services.quote_html import public_token
from app.services.so_agenda import so_token
from app.services.po_agenda import po_token
from app.utils import make_portal_token, make_doc_short_token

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
        client = Client(company_id=company.id, name="Cliente Portal RFQ")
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
                service_date=date.today() + timedelta(days=1 + i),
            ))
        db.session.commit()
        return quote.id


def _seed_order_po(app):
    """SO com 3 itens + PO criada a partir do SO (1 item)."""
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente Portal SO")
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
                sort_order=i, service_date=date.today() + timedelta(days=1 + i),
                service_time=time(9, 0),
                op_pickup_datetime=None,
            ))
        db.session.commit()
        po = pos.create_from_order(order, admin.id, item_ids=[order.items[0].id])
        db.session.commit()
        return order.id, po.id


def _seed_all(app):
    qid = _seed_quote(app)
    oid, po_id = _seed_order_po(app)
    return qid, oid, po_id


# ────────────────────────────────────────────────────────────────────────────
class TestPortalQuote:
    def test_token_valido_rfq(self, testing_app):
        """Caso 1 — Token válido de RFQ: página pública abre."""
        qid, _, _ = _seed_all(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            token = public_token(quote.id)
            number = quote.number
        c = testing_app.test_client()
        r = c.get(f"/quote/{number}/{token}")
        assert r.status_code == 200
        assert "Transfer RFQ Alpha" in r.get_data(as_text=True)

    def test_token_invalido_rfq(self, testing_app):
        """Caso 2 — Token inválido de RFQ: 404."""
        qid, _, _ = _seed_all(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            number = quote.number
        c = testing_app.test_client()
        assert c.get(f"/quote/{number}/token-errado").status_code == 404
        assert c.get("/quote/NAO-EXISTE/token-errado").status_code == 404


class TestPortalSo:
    def test_token_valido_so_agenda(self, testing_app):
        """Casos 3 e 11 — Token válido de SO: agenda HTML com os itens."""
        _, oid, _ = _seed_all(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = make_portal_token("so", order.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/so/schedule/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Gamma" in html

    def test_token_invalido_so(self, testing_app):
        """Caso 4 — Token inválido de SO: 404."""
        _, oid, _ = _seed_all(testing_app)
        c = testing_app.test_client()
        assert c.get("/so/schedule/token-errado").status_code == 404
        assert c.get("/so/abc.def").status_code == 404

    def test_pdf_so(self, testing_app):
        """Caso 9 — PDF do SO via portal (?lang=)."""
        _, oid, _ = _seed_all(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = make_portal_token("so", order.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/so/{token}?lang=en")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        from pypdf import PdfReader
        txt = "\n".join(pg.extract_text() for pg in PdfReader(io.BytesIO(r.data)).pages)
        assert "SALES ORDER" in txt


class TestPortalPo:
    def test_token_valido_po_agenda(self, testing_app):
        """Casos 5 e 12 — Token válido de PO: agenda HTML (mesmo template)."""
        _, _, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            token = make_portal_token("po", po.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/po/schedule/{token}")
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        # check-in aponta para as rotas do portal (mesmo token)
        assert f"/po/schedule/{token}/status" in html

    def test_token_invalido_po(self, testing_app):
        """Caso 6 — Token inválido de PO: 404."""
        _, _, _ = _seed_all(testing_app)
        c = testing_app.test_client()
        assert c.get("/po/schedule/token-errado").status_code == 404

    def test_pdf_po(self, testing_app):
        """Caso 10 — PDF da PO via portal (?lang=)."""
        _, _, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            token = make_portal_token("po", po.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        r = c.get(f"/po/{token}?lang=pt")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"


class TestCrossKind:
    def test_token_so_na_rota_po(self, testing_app):
        """Caso 7 — Token de SO usado na rota de PO: 404 (namespace)."""
        _, oid, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token_so = make_portal_token("so", order.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        assert c.get(f"/po/schedule/{token_so}").status_code == 404
        assert c.get(f"/po/{token_so}").status_code == 404

    def test_token_po_na_rota_so(self, testing_app):
        """Caso 8 — Token de PO usado na rota de SO: 404 (namespace)."""
        _, _, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            token_po = make_portal_token("po", po.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        assert c.get(f"/so/schedule/{token_po}").status_code == 404
        assert c.get(f"/so/{token_po}").status_code == 404


class TestCheckin:
    def test_checkin_status_e_revert(self, testing_app):
        """Casos 13 e 14 — Check-in do motorista e revert via portal.

        Revert volta UM passo no histórico: aplica dois status e confere
        que o revert retorna ao primeiro."""
        _, _, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            item = po.items[0]
            item_id = item.id
            token = make_portal_token("po", po.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        st1, st2 = CHECKIN_STATUSES[0], CHECKIN_STATUSES[1]
        r = c.post(f"/po/schedule/{token}/status",
                   data={"item_id": item_id, "status": st1},
                   follow_redirects=False)
        assert r.status_code == 302
        assert f"/po/schedule/{token}" in r.headers["Location"]
        r = c.post(f"/po/schedule/{token}/status",
                   data={"item_id": item_id, "status": st2},
                   follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status == st2
        # revert volta um passo (para st1)
        r = c.post(f"/po/schedule/{token}/revert", data={"item_id": item_id},
                   follow_redirects=False)
        assert r.status_code == 302
        with testing_app.app_context():
            item = db.session.get(POItem, item_id)
            assert item.op_driver_status == st1

    def test_checkin_item_de_outra_po_404(self, testing_app):
        """Check-in de item que não pertence à PO do token: 404."""
        _, oid, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            token = make_portal_token("po", po.id, testing_app.config["SECRET_KEY"])
            order = db.session.get(Order, oid)
            foreign_item = order.items[1].id  # item do SO, não da PO
        c = testing_app.test_client()
        r = c.post(f"/po/schedule/{token}/status",
                   data={"item_id": foreign_item, "status": CHECKIN_STATUSES[0]})
        assert r.status_code == 404


class TestFiltroIdiomaExcluido:
    def test_filtro_items(self, testing_app):
        """Caso 15 — ?items= mostra somente os itens selecionados."""
        _, oid, _ = _seed_all(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            items = sorted(order.items, key=lambda i: i.sort_order or 0)
            token = make_portal_token("so", order.id, testing_app.config["SECRET_KEY"])
            keep, drop = items[0].id, items[1].id
        c = testing_app.test_client()
        r = c.get(f"/so/schedule/{token}?items={keep}")
        html = r.get_data(as_text=True)
        assert "Transfer Alpha" in html
        assert "Transfer Beta" not in html

    def test_idiomas_pdf(self, testing_app):
        """Caso 16 — ?lang=pt|en nos PDFs do portal."""
        _, oid, _ = _seed_all(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = make_portal_token("so", order.id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        from pypdf import PdfReader
        for lang, titulo in (("pt", "PEDIDO DE VENDA"), ("en", "SALES ORDER")):
            r = c.get(f"/so/{token}?lang={lang}")
            assert r.status_code == 200
            txt = "\n".join(pg.extract_text() for pg in PdfReader(io.BytesIO(r.data)).pages)
            assert titulo in txt
        # lang inválido cai para pt
        r = c.get(f"/so/{token}?lang=xx")
        assert r.status_code == 200

    def test_registros_excluidos(self, testing_app):
        """Caso 17 — Registro excluído (soft delete): 404 no portal."""
        _, oid, _ = _seed_all(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            token = make_portal_token("so", order.id, testing_app.config["SECRET_KEY"])
            order.soft_delete()
            db.session.commit()
        c = testing_app.test_client()
        assert c.get(f"/so/schedule/{token}").status_code == 404
        assert c.get(f"/so/{token}").status_code == 404


class TestPreservacaoLegado:
    def test_endpoints_antigos_continuam(self, testing_app):
        """Caso 18 — Rotas legadas intactas (/q, /so-link, /po-link)."""
        qid, oid, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            quote = db.session.get(Quote, qid)
            order = db.session.get(Order, oid)
            po = db.session.get(PurchaseOrder, po_id)
            q_token = public_token(quote.id)
            s_token = so_token(order.id)
            p_token = po_token(po.id)
        c = testing_app.test_client()
        r = c.get(f"/q/{quote.number}/{q_token}")
        assert r.status_code == 200
        r = c.get(f"/so-link/{oid}/{s_token}")
        assert r.status_code == 200
        r = c.get(f"/so-link/{oid}/{s_token}/pdf?lang=en")
        assert r.status_code == 200
        r = c.get(f"/po-link/{po_id}/{p_token}")
        assert r.status_code == 200
        r = c.get(f"/po-link/{po_id}/{p_token}/pdf?lang=pt")
        assert r.status_code == 200


    def test_po_excluida_404_no_portal(self, testing_app):
        _, _, po_id = _seed_all(testing_app)
        with testing_app.app_context():
            po = db.session.get(PurchaseOrder, po_id)
            po.status = "excluido"
            db.session.commit()
            number = po.number
            short = make_doc_short_token("po", po_id, testing_app.config["SECRET_KEY"])
        c = testing_app.test_client()
        assert c.get(f"/po/schedule/{number}/{short}").status_code == 404
        assert c.get(f"/po/{number}/{short}").status_code == 404
