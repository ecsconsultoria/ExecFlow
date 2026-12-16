"""tests/test_agenda_pdf.py — PDF da agenda do SO (link público em PDF).

Mesmo conteúdo do link público da agenda: sem preços, com dados operacionais
(op_*) por item, identidade preto/dourado, PT e EN. App próprio com
TestingConfig (sqlite :memory:).
"""
from __future__ import annotations

import io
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
from app.services import order_service
from app.services import purchase_order_service as pos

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
            op_passenger_name="Mr Test", op_passenger_phone="+55 21 98888-7777",
            op_flight_number="LA1234",
            op_notes="Receptivo na chegada",
        ))
        db.session.commit()
        return order.id


def _extract(app, order_id, lang, only_item_ids=None):
    with app.app_context():
        order = db.session.get(Order, order_id)
        buf = generate_agenda_pdf(order, lang=lang, only_item_ids=only_item_ids)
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
        conteúdo na MESMA página (painéis sobrepostos). Novo layout: marca
        somente na 1ª página, itens em 2 colunas, páginas seguintes sem
        cabeçalho."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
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
            texts = [pg.extract_text() for pg in reader.pages]
            # marca/cabeçalho SOMENTE na primeira página
            assert "DETALHES DA AGENDA" in texts[0]
            for t in texts[1:]:
                assert "DETALHES DA AGENDA" not in t
                assert "S H U T T L E" not in t
            # todos os 15 itens presentes uma única vez (linha exata)
            full = "\n".join(texts)
            lines = full.splitlines()
            for i in range(1, 16):
                n_i = sum(1 for l in lines if l.strip() == f"ITEM {i}")
                assert n_i == 1, f"ITEM {i} repetido/ausente ({n_i}x)"
            # o último item está presente (a última página pode ter só o rodapé)
            assert "Serviço Extra 14" in full
            # 2 colunas: ITEM 1 e ITEM 2 na mesma linha (mesma y, x diferentes)
            import fitz
            doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
            blocks = [b for b in doc[0].get_text("blocks") if b[4].strip()]
            b1 = next(b for b in blocks if b[4].strip() == "ITEM 1")
            b2 = next(b for b in blocks if b[4].strip() == "ITEM 2")
            assert abs(b1[1] - b2[1]) < 5, "ITEM 1 e 2 devem estar na mesma linha"
            assert abs(b1[0] - b2[0]) > 100, "ITEM 1 e 2 devem estar em colunas diferentes"
            # nenhuma sobreposição de blocos em nenhuma página
            def _ov(a, b):
                x0, y0 = max(a.x0, b.x0), max(a.y0, b.y0)
                x1, y1 = min(a.x1, b.x1), min(a.y1, b.y1)
                return (x1 - x0) * (y1 - y0) if x1 > x0 and y1 > y0 else 0.0
            for pg in doc:
                bl = [fitz.Rect(x[:4]) for x in pg.get_text("blocks") if x[4].strip()]
                overlaps = sum(1 for i in range(len(bl)) for j in range(i + 1, len(bl))
                               if _ov(bl[i], bl[j]) > 8)
                assert overlaps == 0, f"sobreposições na página"

    def test_sem_sobreposicao_entre_rotulos_e_valores(self, testing_app):
        """Regressão: o valor de cada campo era desenhado 12pt abaixo do
        previsto e invadia o rótulo da linha seguinte (texto sobreposto).
        Verifica a nível de span (blocos do PyMuPDF fundem textos que se
        sobrepõem, escondendo o bug)."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            buf = generate_agenda_pdf(order, lang="pt")
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")

        def _ov(a, b):
            x0, y0 = max(a.x0, b.x0), max(a.y0, b.y0)
            x1, y1 = min(a.x1, b.x1), min(a.y1, b.y1)
            return (x1 - x0) * (y1 - y0) if x1 > x0 and y1 > y0 else 0.0

        for pg in doc:
            spans = []
            for blk in pg.get_text("dict")["blocks"]:
                if blk.get("type") != 0:
                    continue
                for line in blk["lines"]:
                    for sp in line["spans"]:
                        if sp["text"].strip():
                            r = fitz.Rect(sp["bbox"])
                            # área dos cards (abaixo do bloco da marca)
                            if r.y0 >= 92:
                                spans.append(r)
            for i in range(len(spans)):
                for j in range(i + 1, len(spans)):
                    ov = _ov(spans[i], spans[j])
                    # Limiar 20pt²: o bug original (valor 12pt abaixo) dá
                    # ~500pt² de colisão; o layout correto fica ≤ ~10pt²,
                    # que é só o padding do bbox (em-box do rótulo encostando
                    # na caixa de leading do valor — sem tinta sobreposta).
                    assert ov < 20, (
                        f"sobreposição de spans na página {pg.number}: "
                        f"{spans[i]} x {spans[j]} = {ov:.1f}pt²")

    def test_rotulo_e_valor_na_mesma_linha(self, testing_app):
        """Regressão: os campos ficavam com o rótulo em uma linha e o valor
        embaixo; o padrão do link público é rótulo e valor na MESMA linha
        (baselines alinhadas)."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            buf = generate_agenda_pdf(order, lang="pt")
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
        pg = doc[0]
        spans = {}
        for blk in pg.get_text("dict")["blocks"]:
            if blk.get("type") != 0:
                continue
            for line in blk["lines"]:
                for sp in line["spans"]:
                    if sp["text"].strip():
                        spans[sp["text"].strip()] = sp
        for label, value in [("SERVIÇO", "Transfer Teste"),
                             ("VEÍCULO", "Kia Carnival"),
                             ("EMBARQUE", "GIG Airport"),
                             ("DATA/HORA", "20/12/2026 às 02:30 PM")]:
            assert label in spans, f"rótulo {label!r} ausente"
            assert value in spans, f"valor {value!r} ausente"
            l_y = spans[label]["origin"][1]
            v_y = spans[value]["origin"][1]
            assert abs(l_y - v_y) < 1.0, (
                f"{label!r} (y={l_y:.2f}) e {value!r} (y={v_y:.2f}) "
                f"deveriam estar na mesma linha")

    def test_cards_mesmo_tamanho_independente_dos_campos(self, testing_app):
        """Padronização: todos os cards têm a MESMA altura, mesmo com itens
        de quantidade diferente de campos (grid uniforme)."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            for i, dsc in enumerate(["Serviço Mínimo", "Serviço Mínimo 2"], start=1):
                db.session.add(OrderItem(
                    order_id=order.id, description=dsc, service_id=None,
                    quantity=1, unit_price=0, total_price=0, sort_order=i,
                    service_date=date(2026, 12, 20 + i), service_time=time(10, 0),
                    op_pickup_datetime=datetime(2026, 12, 20 + i, 10, 0),
                ))
            db.session.commit()
            buf = generate_agenda_pdf(order, lang="pt")
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
        heights = []
        widths = []
        for pg in doc:
            for dr in pg.get_drawings():
                f = dr.get("fill")
                # cor do painel (PANEL #11100d) — não confundir com o fundo
                if (f and abs(f[0] - 17 / 255) < 0.005
                        and abs(f[1] - 16 / 255) < 0.005
                        and abs(f[2] - 13 / 255) < 0.005):
                    r = dr["rect"]
                    if r.width > 50:
                        heights.append(round(r.height, 1))
                        widths.append(round(r.width, 1))
        assert len(heights) >= 3, f"cards não encontrados: {heights}"
        assert len(set(heights)) == 1, (
            f"cards com alturas diferentes: {heights}")
        # item ímpar final tem a MESMA largura dos demais (não largura total)
        assert len(set(widths)) == 1, (
            f"cards com larguras diferentes: {widths}")

    def test_grid_2x3_seis_cards_por_pagina(self, testing_app):
        """Grid padronizado 2 colunas × 3 linhas: 6 cards por página,
        inclusive na 1ª página (marca compacta). Itens mínimos para a
        altura dos cards caber nas 3 linhas."""
        with testing_app.app_context():
            company = Company.query.first()
            admin = User.query.filter_by(email=ADMIN_EMAIL).first()
            client = Client(company_id=company.id, name="Cliente Grid 2x3")
            db.session.add(client)
            db.session.flush()
            order = Order(
                company_id=company.id, client_id=client.id,
                number=f"SO-GRID-{uuid.uuid4().hex[:8]}",
                status="aberto", client_name=client.name,
                language="pt", billing_type="recibo",
                total_amount=999.0, payment_method="PIX", payment_terms="À vista",
                emission_date=date.today(), created_by=admin.id,
            )
            db.session.add(order)
            db.session.flush()
            for i in range(7):
                db.session.add(OrderItem(
                    order_id=order.id, description=f"Serviço G{i + 1}",
                    service_id=None, quantity=1, unit_price=0, total_price=0,
                    sort_order=i, service_date=date(2026, 12, 20 + i),
                    service_time=time(10, 0),
                    op_pickup_datetime=datetime(2026, 12, 20 + i, 10, 0),
                ))
            db.session.commit()
            buf = generate_agenda_pdf(order, lang="pt")
        from pypdf import PdfReader
        reader = PdfReader(buf)
        texts = [pg.extract_text() for pg in reader.pages]
        assert len(reader.pages) >= 2, "esperava 2 páginas (7 itens, 6 por página)"
        # 1ª página: grid completo ITEM 1–6, com a marca
        assert "DETALHES DA AGENDA" in texts[0]
        for i in range(1, 7):
            assert f"ITEM {i}" in texts[0], f"ITEM {i} ausente da página 1"
        assert "ITEM 7" not in texts[0]
        assert "ITEM 7" in texts[1]

    def test_whatsapp_links_nos_celulares(self, testing_app):
        """Celulares da agenda (motorista e passageiro) viram hiperlinks
        wa.me clicáveis no PDF, com o ícone do WhatsApp embutido."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            buf = generate_agenda_pdf(order, lang="pt")
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
        uris = []
        n_images = 0
        for pg in doc:
            for lk in pg.get_links():
                if lk.get("uri"):
                    uris.append(lk["uri"])
            n_images += len(pg.get_images())
        assert "https://wa.me/5511999990000" in uris   # celular do motorista
        assert "https://wa.me/5521988887777" in uris   # celular do passageiro
        assert n_images >= 1, "ícone do WhatsApp deveria estar embutido no PDF"


class TestPdfItemSelection:
    """PDF da agenda com seleção de itens (?items= — mesma regra do link)."""

    def test_pdf_filtra_itens_selecionados(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            db.session.add(OrderItem(
                order_id=order.id, description="Transfer Excluído",
                service_id=None, quantity=1, unit_price=100.0, total_price=100.0,
                sort_order=1, service_date=date(2026, 12, 21),
                service_time=time(9, 0),
                op_pickup_datetime=datetime(2026, 12, 21, 9, 0),
            ))
            db.session.commit()
            keep = order.items[0].id
            drop = order.items[1].id
        txt = _extract(testing_app, oid, "pt", only_item_ids=[keep])
        assert "Transfer Teste" in txt
        assert "Transfer Excluído" not in txt
        assert "ITEM 1" in txt and "ITEM 2" not in txt

    def test_pdf_sem_filtro_mostra_todos(self, testing_app):
        oid = _seed_order(testing_app)
        txt = _extract(testing_app, oid, "pt")
        assert "Transfer Teste" in txt
        assert "ITEM 1" in txt

    def test_rota_pdf_aceita_items(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            db.session.add(OrderItem(
                order_id=order.id, description="Transfer Excluído",
                service_id=None, quantity=1, unit_price=100.0, total_price=100.0,
                sort_order=1, service_date=date(2026, 12, 21),
                service_time=time(9, 0),
                op_pickup_datetime=datetime(2026, 12, 21, 9, 0),
            ))
            db.session.commit()
            keep_id = order.items[0].id
        c = testing_app.test_client()
        r = c.post("/auth/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PWD},
                   follow_redirects=True)
        assert r.status_code == 200
        r = c.get(f"/orders/{oid}/agenda-pdf/pt?items={keep_id}")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(r.data))
        txt = "\n".join(pg.extract_text() for pg in reader.pages)
        assert "Transfer Teste" in txt
        assert "Transfer Excluído" not in txt


class TestHoraEmBranco:
    """Hora não preenchida nos dados operacionais → agenda mostra só a data."""

    def test_so_op_sem_hora_mostra_so_data(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            order_service.update_item_operational(
                it, {"op_pickup_date": "2026-12-20", "op_pickup_time": ""})
            db.session.commit()
            # sentinela: service_time None (não grava 00:00)
            assert it.service_time is None
            assert it.op_pickup_datetime == datetime(2026, 12, 20, 0, 0)
        txt = _extract(testing_app, oid, "pt")
        assert "20/12/2026" in txt
        assert "12:00 AM" not in txt
        assert "às" not in txt

    def test_so_op_com_hora_mantem_am_pm(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            order_service.update_item_operational(
                it, {"op_pickup_date": "2026-12-20", "op_pickup_time": "18:45"})
            db.session.commit()
            assert it.service_time == time(18, 45)
        txt = _extract(testing_app, oid, "pt")
        assert "20/12/2026 às 06:45 PM" in txt

    def test_meia_noite_real_mostra_12_am(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            it = order.items[0]
            order_service.update_item_operational(
                it, {"op_pickup_date": "2026-12-20", "op_pickup_time": "00:00"})
            db.session.commit()
            assert it.service_time == time(0, 0)
        txt = _extract(testing_app, oid, "pt")
        assert "20/12/2026 às 12:00 AM" in txt

    def test_po_op_sem_hora_mostra_so_data(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            poi = po.items[0]
            pos.update_item_operational(
                poi, {"op_pickup_date": "2026-12-20", "op_pickup_time": ""})
            db.session.commit()
            assert poi.service_time is None
            from app.services.po_agenda import build_agenda_context
            ctx = build_agenda_context(po)
            assert ctx["items"][0]["dt_pt"] == "20/12/2026"
            assert ctx["items"][0]["dt_en"] == "12/20/2026"


class TestAgendaPdfStatus:
    """O PDF da agenda do SO inclui o espelho do Status Atendimento da PO."""

    def test_pdf_inclui_status_atendimento_da_po(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            from app.services.checkin_service import apply_status
            apply_status(po.items[0], "a_caminho_cliente")
            db.session.commit()
            buf = generate_agenda_pdf(order, lang="pt")
        from pypdf import PdfReader
        txt = "\n".join(pg.extract_text() for pg in PdfReader(buf).pages)
        assert "STATUS ATENDIMENTO" in txt
        assert "Aceito" in txt
        # rótulos podem quebrar em 2 linhas no passo — normaliza espaços
        norm = " ".join(txt.split())
        assert "A Caminho do Cliente" in norm
        assert "Aguardando Cliente" in norm

    def test_pdf_sem_po_nao_mostra_status(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            buf = generate_agenda_pdf(order, lang="pt")
        from pypdf import PdfReader
        txt = "\n".join(pg.extract_text() for pg in PdfReader(buf).pages)
        assert "STATUS ATENDIMENTO" not in txt


    def test_status_title_centralizado_no_card(self, testing_app):
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            po = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            from app.services.checkin_service import apply_status
            apply_status(po.items[0], "aceito")
            db.session.commit()
            buf = generate_agenda_pdf(order, lang="en")
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
        pg = doc[0]
        span = None
        for blk in pg.get_text("dict")["blocks"]:
            if blk.get("type") != 0:
                continue
            for line in blk["lines"]:
                for sp in line["spans"]:
                    if sp["text"].strip() == "SERVICE STATUS":
                        span = sp
        assert span is not None, "título SERVICE STATUS ausente"
        bbox = span["bbox"]
        centro_texto = (bbox[0] + bbox[2]) / 2
        # card de coluna: x de 40 até 40 + col_w
        col_w = (595.28 - 2 * 40 - 16) / 2
        centro_card = 40 + col_w / 2
        assert abs(centro_texto - centro_card) < 2, (
            f"título descentralizado: {centro_texto:.1f} vs {centro_card:.1f}")

    def test_timeline_posicao_padronizada_no_card(self, testing_app):
        """A linha do tempo fica na MESMA posição em todos os cards,
        independente da quantidade de campos do item (ancorada na base)."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            db.session.add(OrderItem(
                order_id=order.id, description="Serviço Mínimo",
                service_id=None, quantity=1, unit_price=0, total_price=0,
                sort_order=1, service_date=date(2026, 12, 21),
                service_time=time(10, 0),
                op_pickup_datetime=datetime(2026, 12, 21, 10, 0),
            ))
            db.session.commit()
            # POs com status para os DOIS itens (espelho nos dois cards)
            from app.services.checkin_service import apply_status
            po1 = pos.create_from_order(order, 1, item_ids=[order.items[0].id])
            db.session.commit()
            po1.status = "aberto"  # evita reuso do rascunho pela 2ª criação
            db.session.commit()
            po2 = pos.create_from_order(order, 1, item_ids=[order.items[1].id])
            db.session.commit()
            apply_status(po1.items[0], "aceito")
            apply_status(po2.items[0], "aceito")
            buf = generate_agenda_pdf(order, lang="pt")
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
        pg = doc[0]
        ys = []
        for blk in pg.get_text("dict")["blocks"]:
            if blk.get("type") != 0:
                continue
            for line in blk["lines"]:
                for sp in line["spans"]:
                    if sp["text"].strip() == "STATUS ATENDIMENTO":
                        ys.append(round(sp["origin"][1], 1))
        assert len(ys) == 2, f"esperava 2 títulos de status, veio {ys}"
        assert abs(ys[0] - ys[1]) < 1.0, (
            f"linha do tempo em posições diferentes nos cards: {ys}")

    def test_rodape_na_mesma_pagina_do_ultimo_conteudo(self, testing_app):
        """Regressão: o rodapé ia para uma página em branco mesmo com
        espaço após o último card — deve ficar na mesma página."""
        oid = _seed_order(testing_app)
        with testing_app.app_context():
            order = db.session.get(Order, oid)
            for i in range(1, 5):
                db.session.add(OrderItem(
                    order_id=order.id, description=f"Serviço R{i}",
                    service_id=None, quantity=1, unit_price=0, total_price=0,
                    sort_order=i, service_date=date(2026, 12, 20 + i),
                    service_time=time(10, 0),
                    op_pickup_datetime=datetime(2026, 12, 20 + i, 10, 0),
                ))
            db.session.commit()
            buf = generate_agenda_pdf(order, lang="pt")
        from pypdf import PdfReader
        texts = [pg.extract_text() for pg in PdfReader(buf).pages]
        for i, t in enumerate(texts):
            if "Excelência e Conforto" in t:
                assert "ITEM" in t, (
                    f"rodapé sozinho na página {i} (deveria estar com o último card)")
