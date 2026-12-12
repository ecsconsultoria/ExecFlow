"""agenda_pdf.py — PDF da agenda do SO (mesmo conteúdo do link público).

Sem preços, com os dados operacionais (op_*) por item — identidade
preto/dourado do link da agenda. Língua PT ou EN.
"""
from __future__ import annotations

import io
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

_LABEL_W = 88  # largura da coluna de rótulos (como no HTML)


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
        "brand":    "Excelência e Conforto em cada trajeto."
                    if lang != "en" else "Excellence and Comfort on every journey.",
    }


def _clean(v) -> str:
    """Normaliza valor para Paragraph (escapa XML e apara espaços)."""
    return escape(str(v or "").strip()).replace("\n", " ")


class _Drawer:
    """Desenha o PDF no estilo do link da agenda (fundo escuro, dourado)."""

    def __init__(self, buf: io.BytesIO, lang: str):
        self.c = _canvas.Canvas(buf, pagesize=A4)
        self.W, self.H = A4
        self.M = 40
        self.t = _t(lang)
        self.y = self.H - self.M
        self._has_page = False
        self.st_val = ParagraphStyle(
            "val", fontName="Helvetica", fontSize=10, leading=13,
            textColor=WHITE, alignment=TA_LEFT,
        )
        self.st_note = ParagraphStyle(
            "note", fontName="Helvetica-Oblique", fontSize=9, leading=12,
            textColor=MUTED, alignment=TA_LEFT,
        )
        self._val_w = self.W - 2 * self.M - 36 - _LABEL_W
        self._bullet_w = self.W - 2 * self.M - 56

    # ── página / cabeçalho ────────────────────────────────────────────────
    def new_page(self):
        c = self.c
        if self._has_page:
            # finaliza a página atual antes de começar a nova
            c.showPage()
        self._has_page = True
        c.setFillColor(BG)
        c.rect(0, 0, self.W, self.H, stroke=0, fill=1)
        # Marca central: EXECUTIVE (branco) CAR (dourado) SP (branco)
        c.setFont("Helvetica-Bold", 22)
        parts = [("EXECUTIVE", WHITE), (" CAR ", GOLD_LIGHT), ("SP", WHITE)]
        total = sum(c.stringWidth(txt, "Helvetica-Bold", 22) for txt, _ in parts)
        x = (self.W - total) / 2
        for txt, color in parts:
            c.setFillColor(color)
            c.drawString(x, self.H - 62, txt)
            x += c.stringWidth(txt, "Helvetica-Bold", 22)
        # Linha dourada + subtítulo
        c.setStrokeColor(GOLD)
        c.setLineWidth(2)
        c.line(self.W / 2 - 60, self.H - 72, self.W / 2 + 60, self.H - 72)
        c.setFillColor(WHITE)
        c.setFont("Helvetica", 8)
        c.drawCentredString(self.W / 2, self.H - 82, "S H U T T L E   S E R V I C E")
        # Título
        c.setFillColor(WHITE)
        c.setFont("Helvetica-Bold", 14)
        c.drawCentredString(self.W / 2, self.H - 104, self.t["title"])
        self.y = self.H - 126

    # ── painel (medido antes de desenhar — nunca quebra no meio) ──────────
    def draw_panel(self, rows):
        """rows: lista de tuplas (tipo, ...):
        ("title", texto) | ("row", label, value) | ("note", label, value) | ("bullet", texto)"""
        measured = []
        for r in rows:
            kind = r[0]
            if kind == "title":
                measured.append((kind, r[1], 20))
            elif kind in ("row", "note"):
                st = self.st_val if kind == "row" else self.st_note
                _, h = Paragraph(_clean(r[2]), st).wrap(self._val_w, self.H)
                measured.append((kind, r[1], r[2], h + 9))
            elif kind == "bullet":
                _, h = Paragraph("• " + _clean(r[1]), self.st_val).wrap(self._bullet_w, self.H)
                measured.append((kind, r[1], h + 6))

        height = sum(m[-1] for m in measured) + 18  # padding do painel
        # 34pt a mais reservam o rodapé (frase da marca) na mesma página
        if self.y - height - 34 < 70:               # não cabe: nova página
            self.new_page()

        top = self.y
        # fundo + borda do painel
        c = self.c
        c.setFillColor(PANEL)
        c.setStrokeColor(BORDER)
        c.setLineWidth(1)
        c.roundRect(self.M, top - height, self.W - 2 * self.M, height, 10, stroke=1, fill=1)

        y = top - 8
        for m in measured:
            kind = m[0]
            if kind == "title":
                c.setFillColor(GOLD_LIGHT)
                c.setFont("Helvetica-Bold", 9)
                c.drawString(self.M + 18, y - 14, m[1].upper())
                y -= m[2]
            elif kind in ("row", "note"):
                label, value, h = m[1], m[2], m[3]
                st = self.st_val if kind == "row" else self.st_note
                para = Paragraph(_clean(value), st)
                para.wrap(self._val_w, self.H)
                c.setFillColor(GOLD_LIGHT if kind == "row" else MUTED)
                c.setFont("Helvetica-Bold", 8)
                c.drawString(self.M + 18, y - 11, label.upper())
                para.drawOn(c, self.M + 18 + _LABEL_W, y - 9 - h)
                y -= m[3]
            elif kind == "bullet":
                para = Paragraph("• " + _clean(m[1]), self.st_val)
                para.wrap(self._bullet_w, self.H)
                para.drawOn(c, self.M + 28, y - 6 - m[2])
                y -= m[2]
        self.y = top - height - 14

    def gap(self, pts: float = 8):
        self.y -= pts


def generate_agenda_pdf(order, lang: str = "pt") -> io.BytesIO:
    """Retorna BytesIO com o PDF da agenda do SO (sem preços)."""
    from .so_agenda import build_agenda_context
    ctx = build_agenda_context(order)

    buf = io.BytesIO()
    d = _Drawer(buf, lang)
    d.new_page()

    en = lang == "en"
    items = ctx.get("items") or []
    for idx, it in enumerate(items, start=1):
        rows = [("title", f"ITEM {idx}")]
        if it.get("dt_pt"):
            rows.append(("row", d.t["dt"], it["dt_en"] if en else it["dt_pt"]))
        if it.get("service_pt"):
            rows.append(("row", d.t["svc"], it["service_en"] if en else it["service_pt"]))
        if it.get("model"):
            rows.append(("row", d.t["veh"], it["model"]))
        if it.get("plate") and not ctx.get("plate_inline"):
            rows.append(("row", d.t["plate"], it["plate"]))
        if it.get("driver"):
            rows.append(("row", d.t["driver"],
                         it["driver_en"] if en and it.get("driver_en") else it["driver"]))
            rows.append(("row", d.t["mobile"], it.get("driver_phone") or "–"))
        if it.get("pickup"):
            rows.append(("row", d.t["pickup"], it["pickup"]))
        if it.get("dropoff"):
            rows.append(("row", d.t["dropoff"], it["dropoff"]))
        if it.get("pax_name"):
            pax = it["pax_name"]
            if it.get("pax_phone"):
                pax += f" · {it['pax_phone']}"
            rows.append(("row", d.t["pax"], pax))
        if it.get("flight"):
            rows.append(("row", d.t["flight"], it["flight"]))
        if it.get("notes"):
            rows.append(("note", d.t["notes"], it["notes"]))
        d.draw_panel(rows)

    inclusions = ctx.get("inclusions") or []
    if inclusions:
        rows = [("title", d.t["included"])]
        for inc in inclusions:
            rows.append(("bullet", inc.text_en if en and inc.text_en else inc.text_pt))
        d.draw_panel(rows)

    # Rodapé — frase da marca (agenda do SO não mostra telefone/nº/CNPJ)
    if d.y - 30 < 70:
        d.new_page()
    d.c.setFillColor(GOLD_LIGHT)
    d.c.setFont("Helvetica", 9)
    d.c.drawCentredString(d.W / 2, d.y - 8, d.t["brand"])

    d.c.showPage()
    d.c.save()
    buf.seek(0)
    return buf
