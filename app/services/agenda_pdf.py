"""agenda_pdf.py — PDF da agenda do SO (mesmo conteúdo do link público).

Sem preços, com os dados operacionais (op_*) por item — identidade
preto/dourado do link da agenda. Língua PT ou EN.

Layout: grid padronizado de 2 colunas × 3 linhas (6 cards por página,
todos do mesmo tamanho); marca compacta SOMENTE na primeira página.
Rótulo e valor na MESMA linha (padrão do link público); valores longos
quebram com recuo alinhado ao valor. Celulares viram hiperlinks wa.me
(verde) com o ícone do WhatsApp ao lado.
"""
from __future__ import annotations

import io
import os as _os
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen import canvas as _canvas
from reportlab.platypus import Paragraph

BG         = HexColor("#080807")
PANEL      = HexColor("#11100d")
BORDER     = HexColor("#6b5431")
GOLD       = HexColor("#d9ad56")
GOLD_LIGHT = HexColor("#f6d17d")
WHITE      = HexColor("#f7f7f5")
MUTED      = HexColor("#c3c1bd")

_GUTTER   = 16   # espaço entre as duas colunas
_PAD      = 14   # padding interno do painel
BRAND_H   = 92   # altura do bloco compacto da marca na 1ª página
ROW_GAP   = 10   # espaço entre linhas de cards (grid uniforme)


def _t(lang: str) -> dict:
    return {
        "title":    "DETALHES DA AGENDA" if lang != "en" else "SCHEDULE DETAILS",
        "dt":       "Data/Hora"     if lang != "en" else "Date/Time",
        "svc":      "Serviço"       if lang != "en" else "Service",
        "veh":      "Veículo"       if lang != "en" else "Vehicle",
        "plate":    "Placa"         if lang != "en" else "License Plate",
        "driver":   "Motorista"     if lang != "en" else "Driver",
        "mobile":   "Celular"       if lang != "en" else "Mobile",
        "pickup":   "Embarque"      if lang != "en" else "Pickup",
        "dropoff":  "Desembarque"   if lang != "en" else "Drop-off",
        "pax":      "Passageiro"    if lang != "en" else "Passenger",
        "flight":   "Voo"           if lang != "en" else "Flight",
        "notes":    "Notas"         if lang != "en" else "Notes",
        "included": "INCLUSO"       if lang != "en" else "INCLUDED",
        "status":   "STATUS ATENDIMENTO" if lang != "en" else "SERVICE STATUS",
        "brand":    "Excelência e Conforto em cada trajeto."
                    if lang != "en" else "Excellence and Comfort on every journey.",
    }


def _clean(v) -> str:
    """Normaliza valor para Paragraph (escapa XML e apara espaços)."""
    return escape(str(v or "").strip()).replace("\n", " ")


_WA_COLOR = "#25D366"  # verde do WhatsApp — sinaliza que o celular é clicável

# Ícone do WhatsApp (mesmo caminho SVG do link público, renderizado em PNG)
_WA_ICON_PATH = _os.path.normpath(_os.path.join(
    _os.path.dirname(_os.path.abspath(__file__)),
    "..", "static", "img", "whatsapp-ic.png"))


def _wa_anchor(phone: str) -> str:
    """Celular como âncora <a> do WhatsApp (hiperlink clicável no PDF),
    em verde, com o ícone do WhatsApp depois do número.

    Mesma regra de dígitos do link público (so_agenda._wa_link): 55 na
    frente quando ausente, somente dígitos."""
    from .so_agenda import _wa_link
    url = _wa_link(phone)
    if not url:
        return _clean(phone)
    icon = ""
    if _os.path.exists(_WA_ICON_PATH):
        icon = f'<img src="{_WA_ICON_PATH}" width="9" height="9" valign="middle"/>'
    return f'<a href="{url}" color="{_WA_COLOR}">{_clean(phone)} {icon}</a>'


class _Drawer:
    """Desenha o PDF no estilo do link da agenda (fundo escuro, dourado).

    Itens em 2 colunas; marca/cabeçalho apenas na primeira página."""

    def __init__(self, buf: io.BytesIO, lang: str):
        self.c = _canvas.Canvas(buf, pagesize=A4)
        self.W, self.H = A4
        self.M = 40
        self.t = _t(lang)
        self.y = self.H - self.M
        self._has_page = False
        self._first_page = True
        self.col_w = (self.W - 2 * self.M - _GUTTER) / 2
        self.st_val = ParagraphStyle(
            "val", fontName="Helvetica", fontSize=10, leading=13,
            textColor=WHITE, alignment=TA_LEFT,
        )
        self.st_note = ParagraphStyle(
            "note", fontName="Helvetica-Oblique", fontSize=9, leading=12,
            textColor=MUTED, alignment=TA_LEFT,
        )
        from reportlab.lib.enums import TA_CENTER
        self.st_tl_label = ParagraphStyle(
            "tllbl", fontName="Helvetica", fontSize=7, leading=8.5,
            textColor=MUTED, alignment=TA_CENTER,
        )

    # ── página ────────────────────────────────────────────────────────────
    def new_page(self):
        c = self.c
        if self._has_page:
            c.showPage()  # finaliza a página atual (evita sobreposição)
        self._has_page = True
        c.setFillColor(BG)
        c.rect(0, 0, self.W, self.H, stroke=0, fill=1)
        if self._first_page:
            self._first_page = False
            self._draw_brand()
            self.y = self.H - BRAND_H
        else:
            # páginas seguintes: sem marca — grid 2×3 ocupa a página inteira
            self.y = self.H - self.M

    def _draw_brand(self):
        """Marca compacta (bloco de BRAND_H pt) — libera espaço para o
        grid 2×3 caber também na primeira página."""
        c = self.c
        c.setFont("Helvetica-Bold", 20)
        parts = [("EXECUTIVE", WHITE), (" CAR ", GOLD_LIGHT), ("SP", WHITE)]
        total = sum(c.stringWidth(txt, "Helvetica-Bold", 20) for txt, _ in parts)
        x = (self.W - total) / 2
        for txt, color in parts:
            c.setFillColor(color)
            c.drawString(x, self.H - 44, txt)
            x += c.stringWidth(txt, "Helvetica-Bold", 20)
        c.setStrokeColor(GOLD)
        c.setLineWidth(2)
        c.line(self.W / 2 - 60, self.H - 52, self.W / 2 + 60, self.H - 52)
        c.setFillColor(WHITE)
        c.setFont("Helvetica", 8)
        c.drawCentredString(self.W / 2, self.H - 60, "S H U T T L E   S E R V I C E")
        c.setFont("Helvetica-Bold", 13)
        c.drawCentredString(self.W / 2, self.H - 78, self.t["title"])

    # ── medição / desenho do painel ───────────────────────────────────────
    _ROW_LABEL = "#d9ad56"    # dourado do rótulo (mesmo do link público)
    _NOTE_LABEL = "#c3c1bd"   # rótulo de notas em muted

    def _val_style(self, base: ParagraphStyle, indent: float) -> ParagraphStyle:
        """Estilo do valor com hanging indent: a 1ª linha (rótulo + valor)
        começa na margem e as linhas seguintes ficam recuadas, alinhadas ao
        valor — rótulo e valor na MESMA linha, como no link público."""
        return ParagraphStyle(base.name + "-ind", parent=base,
                              leftIndent=indent, firstLineIndent=-indent)

    def _row_para(self, kind, label, value, indent) -> Paragraph:
        """Parágrafo com rótulo (negrito, 8pt) + valor na MESMA linha.

        Rótulo e valor são fragmentos do mesmo parágrafo — o ReportLab
        alinha as baselines automaticamente. Valores contendo <a> são
        markup pré-construído (hiperlinks wa.me dos celulares) e não
        passam por escape."""
        if kind == "row":
            st = self._val_style(self.st_val, indent)
            color = self._ROW_LABEL
        else:
            st = self._val_style(self.st_note, indent)
            color = self._NOTE_LABEL
        value_txt = value if ("<a " in value or "<font " in value) else _clean(value)
        txt = (f'<font name="Helvetica-Bold" size="8" color="{color}">'
               f'{escape(label.upper())}</font>  {value_txt}')
        return Paragraph(txt, st)

    def _measure(self, rows, width) -> list:
        """Retorna tuplas medidas para a largura dada.

        "row"/"note": (kind, rótulo, valor, h_par, indent, h_total)
        "bullet":      (kind, texto, h_par, h_total)
        "title":       (kind, texto, h_total)
        "tl":          (kind, passos, rótulos, h_total) — linha do tempo

        Rótulo e valor ficam na MESMA linha; o indent é a largura do maior
        rótulo do painel + respiro, para as linhas quebradas do valor
        ficarem alinhadas em coluna."""
        value_w = width - 2 * _PAD
        bullet_w = width - 2 * _PAD - 10
        label_w = 0.0
        for r in rows:
            if r[0] in ("row", "note"):
                w = self.c.stringWidth(r[1].upper(), "Helvetica-Bold", 8)
                label_w = max(label_w, w)
        indent = label_w + 6 if label_w else 0.0
        measured = []
        for r in rows:
            kind = r[0]
            if kind == "title":
                measured.append((kind, r[1], 18))
            elif kind == "ctitle":
                measured.append((kind, r[1], 18))
            elif kind in ("row", "note"):
                para = self._row_para(kind, r[1], r[2], indent)
                _, h = para.wrap(value_w, self.H)
                measured.append((kind, r[1], r[2], h, indent, h + 4))
            elif kind == "bullet":
                _, h = Paragraph("• " + _clean(r[1]), self.st_val).wrap(bullet_w, self.H)
                measured.append((kind, r[1], h, h + 5))
            elif kind == "tl":
                measured.append((kind, r[1], r[2], 46))
        return measured

    def _draw(self, rows, x, top, width, height):
        c = self.c
        c.setFillColor(PANEL)
        c.setStrokeColor(BORDER)
        c.setLineWidth(1)
        c.roundRect(x, top - height, width, height, 10, stroke=1, fill=1)
        y = top - 10
        value_w = width - 2 * _PAD

        # Separa o bloco do STATUS (ctitle + linha do tempo) — ele é ancorado
        # na BASE do card, sempre na mesma posição, independente dos campos
        normal = []
        status = []
        in_status = False
        for m in rows:
            if m[0] == "ctitle":
                in_status = True
                status.append(m)
            elif in_status:
                status.append(m)
            else:
                normal.append(m)

        for m in normal:
            kind = m[0]
            if kind == "title":
                c.setFillColor(GOLD_LIGHT)
                c.setFont("Helvetica-Bold", 9)
                c.drawString(x + _PAD, y - 12, m[1].upper())
                y -= m[2]
            elif kind in ("row", "note"):
                label, value, h, indent, total = m[1], m[2], m[3], m[4], m[5]
                para = self._row_para(kind, label, value, indent)
                para.wrap(value_w, self.H)
                para.drawOn(c, x + _PAD, y - h)
                y -= total
            elif kind == "bullet":
                para = Paragraph("• " + _clean(m[1]), self.st_val)
                para.wrap(value_w - 10, self.H)
                para.drawOn(c, x + _PAD + 8, y - 8 - m[2])
                y -= m[3]

        # Bloco do status ancorado na base do card (posição padronizada)
        if status:
            status_h = sum(m[-1] for m in status)
            y = top - height + 14 + status_h
            for m in status:
                kind = m[0]
                if kind == "ctitle":
                    c.setFillColor(GOLD_LIGHT)
                    c.setFont("Helvetica-Bold", 9)
                    c.drawCentredString(x + width / 2, y - 12, m[1].upper())
                    y -= m[2]
                elif kind == "tl":
                    self._draw_timeline(c, m[1], m[2], x + _PAD, y, value_w)
                    y -= m[3]
                elif kind in ("row", "note"):
                    label, value, h, indent, total = m[1], m[2], m[3], m[4], m[5]
                    para = self._row_para(kind, label, value, indent)
                    para.wrap(value_w, self.H)
                    para.drawOn(c, x + _PAD, y - h)
                    y -= total
        return height

    def _draw_timeline(self, c, steps, labels, x0, y, value_w) -> None:
        """Desenha a linha do tempo: segmentos verdes/cinza, pontos
        verdes (feitos) e vermelhos (pendentes) com rótulos abaixo."""
        n = len(steps)
        step_w = value_w / n
        y_line = y - 13
        cx = x0 + step_w / 2
        # trilho cinza e segmentos percorridos em verde
        c.setLineWidth(2)
        c.setStrokeColor(HexColor("#453c31"))
        c.line(cx, y_line, cx + step_w * (n - 1), y_line)
        for i, st in enumerate(steps):
            if st["line_done"] and i + 1 < n:
                c.setStrokeColor(HexColor("#22c55e"))
                c.line(cx + step_w * i, y_line, cx + step_w * (i + 1), y_line)
        # pontos
        for i, st in enumerate(steps):
            px = cx + step_w * i
            if st["done"]:
                c.setFillColor(HexColor("#22c55e"))
                c.circle(px, y_line, 4.5, stroke=0, fill=1)
            else:
                c.setFillColor(BG)
                c.setStrokeColor(HexColor("#ef4444"))
                c.setLineWidth(1.5)
                c.circle(px, y_line, 4.5, stroke=1, fill=1)
            if st["cur"]:
                c.setStrokeColor(HexColor("#22c55e"))
                c.setLineWidth(1.5)
                c.circle(px, y_line, 7, stroke=1, fill=0)
        # rótulos (2 linhas máx na largura do passo)
        y_lbl = y_line - 13
        for i, st in enumerate(steps):
            lbl = labels.get(st["key"], st["key"])
            color = "#ffffff" if st["done"] else "#c3c1bd"
            para = Paragraph(f'<font color="{color}">{_clean(lbl)}</font>', self.st_tl_label)
            para.wrap(step_w - 4, self.H)
            para.drawOn(c, x0 + step_w * i + 2, y_lbl - para.height)

    # ── fluxo de itens em 2 colunas ───────────────────────────────────────
    def _ensure(self, need: float):
        if self.y - need - 34 < 70:  # 34pt reservam o rodapé
            self.new_page()

    def place(self, rows, full=False, height=None):
        """Posiciona um painel (coluna ou largura total) e avança o cursor.

        height: quando informado, o painel usa essa altura FIXA (cards
        padronizados no mesmo tamanho); None = altura do próprio conteúdo."""
        width = self.W - 2 * self.M if full else self.col_w
        measured = self._measure(rows, width)
        if height is None:
            height = sum(m[-1] for m in measured) + 2 * 10
        self._ensure(height)
        self._draw(measured, self.M, self.y, width, height)
        self.y -= height + ROW_GAP

    def place_pair(self, rows_a, rows_b, height=None):
        """Dois painéis lado a lado (mesma linha), ambos com a mesma altura
        (a do maior, ou a altura fixa informada)."""
        ha = sum(m[-1] for m in self._measure(rows_a, self.col_w)) + 2 * 10
        hb = sum(m[-1] for m in self._measure(rows_b, self.col_w)) + 2 * 10
        if height is None:
            height = max(ha, hb)
        self._ensure(height)
        self._draw(self._measure(rows_a, self.col_w), self.M, self.y, self.col_w, height)
        self._draw(self._measure(rows_b, self.col_w),
                   self.M + self.col_w + _GUTTER, self.y, self.col_w, height)
        self.y -= height + ROW_GAP


def _item_rows(ctx: dict, it: dict, t: dict, en: bool) -> list:
    """Linhas de um item da agenda (mesmo conteúdo do link público)."""
    rows = []
    if it.get("dt_pt"):
        rows.append(("row", t["dt"], it["dt_en"] if en else it["dt_pt"]))
    if it.get("service_pt"):
        rows.append(("row", t["svc"], it["service_en"] if en else it["service_pt"]))
    if it.get("model"):
        rows.append(("row", t["veh"], it["model"]))
    if it.get("plate") and not ctx.get("plate_inline"):
        rows.append(("row", t["plate"], it["plate"]))
    if it.get("driver"):
        rows.append(("row", t["driver"],
                     it["driver_en"] if en and it.get("driver_en") else it["driver"]))
        phone = it.get("driver_phone")
        rows.append(("row", t["mobile"], _wa_anchor(phone) if phone else "–"))
    if it.get("pickup"):
        rows.append(("row", t["pickup"], it["pickup"]))
    if it.get("dropoff"):
        rows.append(("row", t["dropoff"], it["dropoff"]))
    if it.get("pax_name"):
        pax = _clean(it["pax_name"])
        if it.get("pax_phone"):
            pax += f" · {_wa_anchor(it['pax_phone'])}"
        rows.append(("row", t["pax"], pax))
    if it.get("flight"):
        rows.append(("row", t["flight"], it["flight"]))
    if it.get("notes"):
        rows.append(("note", t["notes"], it["notes"]))
    if it.get("linked_status"):
        # Espelho SOMENTE LEITURA do status do atendimento da PO vinculada —
        # linha do tempo desenhada (pontos verdes/vermelhos), como no link.
        # Este bloco é ancorado na BASE do card (posição padronizada).
        from .checkin_service import CHECKIN_LABELS
        ls = it["linked_status"]
        rows.append(("ctitle", t["status"]))
        if ls.get("status") == "no_show":
            rows.append(("row", t["status"],
                         f'<font color="#dc2626">{CHECKIN_LABELS["en" if en else "pt"]["no_show"]}</font>'))
        else:
            labels = {s["key"]: CHECKIN_LABELS["en" if en else "pt"].get(s["key"], s["key"])
                      for s in ls["tl_steps"]}
            rows.append(("tl", ls["tl_steps"], labels))
    return rows


def generate_agenda_pdf(order, lang: str = "pt", only_item_ids=None) -> io.BytesIO:
    """Retorna BytesIO com o PDF da agenda do SO (sem preços).

    only_item_ids: quando informado, o PDF traz SOMENTE aqueles itens
    (mesma regra do link público — ?items=1,2,3)."""
    from .so_agenda import build_agenda_context
    ctx = build_agenda_context(order, only_item_ids=only_item_ids)

    buf = io.BytesIO()
    d = _Drawer(buf, lang)
    d.new_page()

    en = lang == "en"
    panels = []
    for idx, it in enumerate(ctx.get("items") or [], start=1):
        rows = [("title", f"ITEM {idx}")] + _item_rows(ctx, it, d.t, en)
        panels.append(rows)

    inclusions = ctx.get("inclusions") or []
    inc_rows = None
    if inclusions:
        inc_rows = [("title", d.t["included"])]
        for inc in inclusions:
            inc_rows.append(("bullet", inc.text_en if en and inc.text_en else inc.text_pt))

    # Altura padrão dos cards: a do MAIOR card — todos os cards saem com o
    # MESMO tamanho, independente da quantidade de campos de cada item.
    # Todos medidos na largura de COLUNA (o item ímpar final também usa a
    # largura padrão — nada de card em largura total).
    n = len(panels)
    card_h = 0
    for p in panels:
        h = sum(m[-1] for m in d._measure(p, d.col_w)) + 2 * 10
        card_h = max(card_h, h)

    # Grid padronizado: 2 colunas × N linhas por página (N = 3 quando a
    # altura dos cards cabe na página da marca compacta; senão 2, senão 1).
    # TODAS as páginas usam o mesmo número de linhas — 6 cards por página.
    first_y0 = d.H - BRAND_H
    rows = 3
    while rows > 1 and first_y0 - (rows * (card_h + ROW_GAP) - ROW_GAP) < 104:
        rows -= 1

    i = 0
    while i < n:
        placed = 0
        while placed < rows and i < n:
            if i + 1 < n:
                d.place_pair(panels[i], panels[i + 1], height=card_h)
                i += 2
            else:
                # item ímpar final: MESMA largura dos demais cards
                d.place(panels[i], height=card_h)
                i += 1
            placed += 1
        if i < n:
            d.new_page()  # fecha o grid da página: N linhas por página

    if inc_rows:
        d.place(inc_rows, full=True)

    # Rodapé — frase da marca logo após o último card: a reserva do _ensure
    # (34pt) já garante espaço na página atual; só abre página nova se o
    # cursor estiver quase no fim (caso extremo)
    if d.y < 34:
        d.new_page()
    d.c.setFillColor(GOLD_LIGHT)
    d.c.setFont("Helvetica", 9)
    d.c.drawCentredString(d.W / 2, d.y - 8, d.t["brand"])

    d.c.showPage()
    d.c.save()
    buf.seek(0)
    return buf
