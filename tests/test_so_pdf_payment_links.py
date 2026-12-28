"""tests/test_so_pdf_payment_links.py — formas de pagamento no PDF do SO.

Regra (12/2026): abaixo de Observações, o PDF lista as formas de pagamento
das parcelas ABERTAS:
  - PIX            → QR Code estático com o valor da parcela + copia-e-cola
  - CARTÃO DE CRÉDITO → ícone PayPal + hiperlink por parcela (rota pública)
  - TRANSFERÊNCIA  → dados bancários (PT: Banco Inter · EN: wire USD/EUR)
O link de cada parcela de cartão aponta para /so/pay/<nº>/<token>/<parcela>
(portal) e NÃO expira — o pedido no PayPal é criado na hora do clique.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest

from app import create_app
from app.extensions import db
from app.models.client import Client
from app.models.company import Company
from app.models.order import Order, OrderPayment
from app.models.user import User

ADMIN_EMAIL = "admin@executivecarsp.com"


@pytest.fixture(scope="session")
def testing_app():
    return create_app("testing")


@pytest.fixture(autouse=True)
def clean_tables(testing_app):
    with testing_app.app_context():
        for model in (OrderPayment, Order, Client):
            model.query.delete()
        db.session.commit()
    yield


def _seed_order(app):
    """SO faturado com 3 parcelas abertas: PIX, CARTÃO e TRANSFERÊNCIA."""
    with app.app_context():
        company = Company.query.first()
        admin = User.query.filter_by(email=ADMIN_EMAIL).first()
        client = Client(company_id=company.id, name="Cliente PDF Pagamento")
        db.session.add(client)
        db.session.flush()
        order = Order(
            company_id=company.id, client_id=client.id,
            number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
            status="faturado", client_name=client.name,
            language="pt", billing_type="recibo",
            total_amount=1800.0,
            emission_date=date.today(), created_by=admin.id,
        )
        db.session.add(order)
        db.session.flush()
        for no, method, amount, due in (
            (1, "PIX", 900.0, 1),
            (2, "CARTÃO DE CRÉDITO", 500.0, 10),
            (3, "TRANSFERÊNCIA", 400.0, 20),
        ):
            db.session.add(OrderPayment(
                order_id=order.id, installment_no=no,
                due_date=date(2027, 1, due), amount=amount, payment_method=method,
            ))
        db.session.commit()
        return order.id


def _pdf_text_and_uris(app, oid, lang):
    from app.services.order_pdf import generate_order_pdf
    with app.app_context():
        order = db.session.get(Order, oid)
        with app.test_request_context("/"):
            buf = generate_order_pdf(order, lang=lang)
    import io as _io
    buf.seek(0)
    import fitz
    doc = fitz.open(stream=buf.read(), filetype="pdf")
    text = " ".join(page.get_text() for page in doc)
    uris = [l["uri"] for page in doc for l in page.get_links() if l.get("uri")]
    return text, uris


class TestPdfFormasDePagamento:
    def test_pdf_pt_tem_qr_link_paypal_e_dados_bancarios(self, testing_app):
        oid = _seed_order(testing_app)
        text, uris = _pdf_text_and_uris(testing_app, oid, "pt")
        assert "Selecione sua forma de pagamento" in text
        assert "PIX" in text
        # cartão: link "Pay w/ Paypal" na coluna FORMA PAGAMENTO da tabela
        assert "Pay w/ Paypal" in text
        assert "TRANSFERÊNCIA BANCÁRIA" in text
        assert "BANCO INTER" in text
        assert "CÓD. 077" in text
        assert "FAVORECIDO" in text
        # cabeçalho da coluna de status: STATUS (Pagamento)
        assert "STATUS" in text
        assert "(Pagamento)" in text
        # link PayPal somente para a parcela de cartão
        pay_uris = [u for u in uris if "/so/pay/" in u]
        assert len(pay_uris) == 1
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            card = next(p for p in order.payments if "CART" in (p.payment_method or ""))
            assert f"{order.number}/" in pay_uris[0] and pay_uris[0].endswith(f"/{card.id}")

    def test_pdf_en_tem_wire_usd_eur(self, testing_app):
        oid = _seed_order(testing_app)
        text, uris = _pdf_text_and_uris(testing_app, oid, "en")
        assert "Payment Method" in text
        assert "Select your payment method" not in text
        assert "Pay w/ Paypal" in text
        assert "WIRE TRANSFER" in text
        assert "JP Morgan Chase" in text
        assert "Payment in Euro - EUR" in text
        assert "CHASDEFX" in text
        # rótulos das parcelas traduzidos no PDF EN
        assert "Installment 1/3" in text
        assert "Parcela" not in text
        # dados bancários PT NÃO aparecem no PDF EN
        assert "BANCO INTER" not in text
        # cabeçalho da coluna de status: STATUS (Payment)
        assert "STATUS" in text
        assert "(Payment)" in text

    def test_pdf_sem_parcelas_relevantes_nao_tem_secao(self, testing_app):
        with testing_app.app_context():
            company = Company.query.first()
            admin = User.query.filter_by(email=ADMIN_EMAIL).first()
            order = Order(company_id=company.id, number=f"SO-TEST-{uuid.uuid4().hex[:8]}",
                          status="novo", client_name="Sem parcela",
                          total_amount=0, emission_date=date.today(), created_by=admin.id)
            db.session.add(order)
            db.session.commit()
            oid = order.id
        text, uris = _pdf_text_and_uris(testing_app, oid, "pt")
        assert "Selecione sua forma de pagamento" not in text

    def test_pdf_parcela_quitada_nao_gera_links(self, testing_app):
        with testing_app.app_context():
            oid = _seed_order(testing_app)
            order = db.session.get(Order, oid)
            for p in order.payments:
                p.paid_amount = p.amount
                p.paid_at = datetime(2027, 1, 2)
            db.session.commit()
        text, uris = _pdf_text_and_uris(testing_app, oid, "pt")
        assert "Selecione sua forma de pagamento" not in text
        assert not [u for u in uris if "/so/pay/" in u]

    def test_link_paypal_abre_em_nova_aba(self, testing_app):
        """A ACTION do link do PayPal tem NewWindow=true — o clique não
        substitui a aba do PDF (Acrobat/Adobe e Firefox PDF.js honram)."""
        import io as _io
        import fitz
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            with testing_app.test_request_context("/"):
                from app.services.order_pdf import generate_order_pdf
                buf = generate_order_pdf(order, lang="pt")
        buf.seek(0)
        doc = fitz.open(stream=buf.read(), filetype="pdf")
        found = []
        for page in doc:
            for link in page.get_links():
                uri = link.get("uri") or ""
                if "/so/pay/" in uri:
                    found.append(doc.xref_object(link["xref"]))
        assert found, "link do PayPal não encontrado"
        for raw in found:
            assert "/NewWindow" in raw and "true" in raw, f"NewWindow ausente: {raw}"
        # todos os links externos do PDF (site no rodapé etc.) também abrem em nova aba
        site_raw = []
        for page in doc:
            for link in page.get_links():
                uri = link.get("uri") or ""
                if "executivecarsp.com" in uri:
                    site_raw.append(doc.xref_object(link["xref"]))
        assert site_raw and all("/NewWindow" in r for r in site_raw)


class TestRotaPagamento:
    def _urls(self, testing_app, oid):
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            from app.utils import make_doc_short_token
            from flask import current_app
            short = make_doc_short_token("so", order.id, current_app.config["SECRET_KEY"])
            card = next(p for p in order.payments if "CART" in (p.payment_method or ""))
            pix = next(p for p in order.payments if "PIX" in (p.payment_method or ""))
            return order.number, short, card.id, pix.id

    def test_pay_abre_pagina_ponte_com_paypal(self, testing_app, monkeypatch):
        oid = _seed_order(testing_app)
        number, short, card_id, _ = self._urls(testing_app, oid)

        import app.services.paypal_service as pps
        monkeypatch.setattr(pps, "paypal_approve_url",
                            lambda amount, ref, return_url, cancel_url:
                            (f"https://www.sandbox.paypal.com/checkoutnow?token=X&amt={amount:.2f}", None))
        c = testing_app.test_client()
        r = c.get(f"/so/pay/{number}/{short}/{card_id}", follow_redirects=False)
        assert r.status_code == 200
        body = r.get_data(as_text=True)
        assert "sandbox.paypal.com" in body
        assert "500.00" in body
        # a página-ponte abre em nova aba (window.open) e volta ao PDF
        assert "window.open" in body
        assert "history.back" in body

    def test_pay_token_invalido_404(self, testing_app):
        oid = _seed_order(testing_app)
        number, _, card_id, _ = self._urls(testing_app, oid)
        c = testing_app.test_client()
        assert c.get(f"/so/pay/{number}/tokeninvalido/{card_id}").status_code == 404

    def test_pay_parcela_quitada_404(self, testing_app, monkeypatch):
        oid = _seed_order(testing_app)
        number, short, card_id, _ = self._urls(testing_app, oid)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            card = db.session.get(OrderPayment, card_id)
            card.paid_amount = card.amount
            card.paid_at = datetime(2027, 1, 2)
            db.session.commit()
        import app.services.paypal_service as pps
        monkeypatch.setattr(pps, "paypal_approve_url",
                            lambda a, r, ru, cu: ("https://www.sandbox.paypal.com/x", None))
        c = testing_app.test_client()
        assert c.get(f"/so/pay/{number}/{short}/{card_id}").status_code == 404

    def test_done_captura_e_da_baixa(self, testing_app, monkeypatch):
        oid = _seed_order(testing_app)
        number, short, card_id, _ = self._urls(testing_app, oid)

        import app.services.paypal_service as pps
        monkeypatch.setattr(pps, "capture_order", lambda order_id: "COMPLETED")
        c = testing_app.test_client()
        r = c.get(f"/so/pay/{number}/{short}/{card_id}/done?token=PP123")
        assert r.status_code == 200
        assert "Pagamento concluído" in r.get_data(as_text=True)
        with testing_app.app_context():
            from app.models.audit import AuditLog
            card = db.session.get(OrderPayment, card_id)
            assert card.is_paid
            assert card.paid_amount == 500.0
            assert card.paid_by is None  # cliente pagou — sem usuário logado
            # HISTÓRICO DO SO: baixa aparece no audit do pedido (mesma
            # assinatura da baixa manual + "via PayPal")
            logs = AuditLog.query.filter_by(entity="order", entity_id=oid).all()
            assert any("Parcela 2 baixada R$ 500.00 via PayPal" in (l.action or "")
                       for l in logs), [l.action for l in logs]

    def test_done_sem_token_mostra_cancelado(self, testing_app):
        oid = _seed_order(testing_app)
        number, short, card_id, _ = self._urls(testing_app, oid)
        c = testing_app.test_client()
        r = c.get(f"/so/pay/{number}/{short}/{card_id}/done")
        assert r.status_code == 200
        assert "Pagamento não concluído" in r.get_data(as_text=True)

    def test_done_nao_da_baixa_dupla(self, testing_app, monkeypatch):
        oid = _seed_order(testing_app)
        number, short, card_id, _ = self._urls(testing_app, oid)

        import app.services.paypal_service as pps
        monkeypatch.setattr(pps, "capture_order", lambda order_id: "COMPLETED")
        c = testing_app.test_client()
        c.get(f"/so/pay/{number}/{short}/{card_id}/done?token=PP123")
        # segunda captura (cliente recarrega a página) não pode dobrar a baixa
        r = c.get(f"/so/pay/{number}/{short}/{card_id}/done?token=PP123")
        assert r.status_code == 200
        with testing_app.app_context():
            card = db.session.get(OrderPayment, card_id)
            assert card.paid_amount == 500.0
