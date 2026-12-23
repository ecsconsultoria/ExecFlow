"""PDF generator for Orders (Pedidos) — Portuguese and English versions."""
from __future__ import annotations

import io
import os

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Re-use brand constants from quote_pdf
from .quote_pdf import (
    BRAND_DARK,
    BRAND_GOLD,
    BRAND_LIGHT,
    SITE_URL,
    SITE_ICON,
    _register_web_font,
    _T as _QT,
    _billing_label,
    _fmt_brl,
    _fmt_phone_link,
    _fmt_time_12h,
    _fmt_usd_raw,
    _sanitize_phone,
    _total_cell_text,
    _total_cell_aligned,
    _PAYMENT_TERMS_EN,
    _translate_payment_terms,
    _translate_service,
    _translate_vehicle,
    _translate_driver,
    _get_vehicle_model,
)


def _register_brands_font():
    """Registra FontAwesome BRANDS (ícone do PayPal) — ausência não quebra o PDF."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "FontAwesomeBrands" in pdfmetrics.getRegisteredFontNames():
        return
    _path = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                         "static", "vendor", "webfonts", "fa-brands-400.ttf")
    try:
        pdfmetrics.registerFont(TTFont("FontAwesomeBrands", _path))
    except Exception:
        pass


class _NewWindowCanvas(Canvas):
    """Canvas cujos links externos (URI) abrem em NOVA ABA/janela.

    O ReportLab não expõe a flag NewWindow — escrevemos direto na ACTION do
    link (extensão Adobe; honrada pelo Acrobat/Adobe e pelo PDF.js do Firefox).
    Assim o clique no link do PayPal não substitui a aba do PDF."""
    def linkURL(self, url, rect, relative=0, thickness=0, color=None,
                dashArray=None, kind="URI", **kw):
        from reportlab.pdfbase.pdfdoc import PDFArray, PDFDictionary, PDFName, PDFString
        from reportlab.pdfgen.canvas import _annFormat
        ann = PDFDictionary(dict=kw)
        ann["Type"] = PDFName("Annot")
        ann["Subtype"] = PDFName("Link")
        ann["Rect"] = PDFArray(self._absRect(rect, relative))
        A = PDFDictionary()
        A["Type"] = PDFName("Action")
        uri = PDFString(url)
        A["S"] = PDFName(kind)
        if kind == "URI":
            A["URI"] = uri
            A["NewWindow"] = "true"  # extensão Adobe: abre em nova aba/janela
        elif kind == "GoToR":
            A["F"] = uri
            A["D"] = "[ 0 /XYZ null null null ]"
        else:
            raise ValueError("Unknown linkURI kind '%s'" % kind)
        ann["A"] = A
        _annFormat(ann, color, thickness, dashArray)
        self._addAnnotation(ann)

# Extra order-specific translations merged into a local dict
_T: dict[str, dict[str, str]] = {
    **_QT,
    "order_title":      {"pt": "PEDIDO DE VENDA",          "en": "SALES ORDER"},
    "order_no":         {"pt": "Nº Pedido",                "en": "Order No."},
    "emission":         {"pt": "DATA EMISSÃO",              "en": "ISSUE DATE"},
    "delivery":         {"pt": "DATA ENTREGA",              "en": "DELIVERY DATE"},
    "subtotal":         {"pt": "SUBTOTAL",                 "en": "SUBTOTAL"},
    "discount":         {"pt": "DESCONTO",                 "en": "DISCOUNT"},
    "final_price":      {"pt": "Preço Final",              "en": "Final Price"},
    "with_discount":    {"pt": "C/ Desconto",              "en": "With Discount"},
    "freight":          {"pt": "FRETE",                    "en": "FREIGHT"},
    "other_costs":      {"pt": "CUSTOS EXTRAS",            "en": "EXTRA COSTS"},
    "final_total":      {"pt": "TOTAL FINAL",              "en": "TOTAL AMOUNT"},
    "payment_hdr":      {"pt": "PAGAMENTO",                "en": "PAYMENT"},
    "installment_no":   {"pt": "PARCELA",                  "en": "INSTALLMENT"},
    "due_date":         {"pt": "VENCIMENTO",               "en": "DUE DATE"},
    "amount_col":       {"pt": "VALOR PARCELA",             "en": "AMOUNT"},
    "subtotal_col":     {"pt": "SUBTOTAL",                 "en": "SUBTOTAL"},
    # Sobrescreve os rotulos do quote_pdf para a tabela unica de pagamento
    "included_col":     {"pt": "FATURAMENTO",              "en": "INVOICE"},
    "prazo_col":        {"pt": "PRAZO PAGAMENTO",          "en": "PAYMENT TERMS"},
    "grand_total_lbl":  {"pt": "PREÇO TOTAL",              "en": "TOTAL PRICE"},
    "payment_status":   {"pt": "PAGAMENTO",               "en": "PAYMENT"},
    "status_paid":      {"pt": "Efetuado",                 "en": "PAID"},
    "status_open":      {"pt": "PENDENTE",                 "en": "PENDING"},
    "obs_hdr":          {"pt": "OBSERVAÇÕES",              "en": "NOTES"},
    "incluso_hdr":      {"pt": "Serviços Inclusos",        "en": "Included Services"},
    "cancel_policy":    {"pt": "POLÍTICA DE CANCELAMENTO", "en": "CANCELLATION POLICY"},
    "cancel_72":        {"pt": "72 horas antes do evento, será cobrada uma taxa de 10%.",
                         "en": "72 hours before the event, a fee of 10% will be charged."},
    "cancel_48":        {"pt": "48 horas antes do evento, será cobrada uma taxa de 50%.",
                         "en": "48 hours before the event, a fee of 50% will be charged."},
    "cancel_24":        {"pt": "24 horas antes do evento, será cobrada uma taxa de 100%.",
                         "en": "24 hours before the event, a fee of 100% will be charged."},
    "vendor_lbl":       {"pt": "VENDEDOR",                 "en": "SALES REP."},
    # Sobrescreve rotulos do quote_pdf p/ caberem em linha unica no PT
    "payment_col":      {"pt": "FORMA PAGAMENTO",          "en": "PAYMENT METHOD"},
    "contact_col":      {"pt": "NOME CONTATO",             "en": "CONTACT NAME"},
    "billing_lbl":      {"pt": "FATURAMENTO",              "en": "BILLING"},
    "prazo_lbl":        {"pt": "PRAZO",                    "en": "TERMS"},
    "page_lbl":         {"pt": "PÁGINA",                   "en": "PAGE"},
    "generated":        {"pt": "GERADO EM",                "en": "GENERATED ON"},
    # Operational data
    # Título da página de dados operacionais (aparece uma vez, no topo da página)
    "op_page_title":    {"pt": "DETALHES DA AGENDA",       "en": "SCHEDULE DETAILS"},
    "op_driver":        {"pt": "MOTORISTA",                "en": "DRIVER NAME"},
    "op_driver_phone":  {"pt": "FONE",                     "en": "MOBILE"},
    "op_modelo":        {"pt": "MODELO",                   "en": "VEHICLE MODEL"},
    "op_plate":         {"pt": "PLACA",                    "en": "LICENSE PLATE"},
    "op_pickup":        {"pt": "DATA / HORA PICKUP",        "en": "PICKUP DATE/TIME"},
    "op_pickup_date":   {"pt": "DATA EMBARQUE",             "en": "PICKUP DATE"},
    "op_pickup_time":   {"pt": "HORA EMBARQUE",             "en": "PICKUP TIME"},
    "op_from":          {"pt": "EMBARQUE",                  "en": "PICKUP LOCATION"},
    "op_to":            {"pt": "DESEMBARQUE",               "en": "DROP-OFF LOCATION"},
    "op_passenger":     {"pt": "PASSAGEIRO",               "en": "PASSENGER"},
    "op_pax_phone":     {"pt": "FONE PAX",                 "en": "PAX PHONE"},
    "op_flight":        {"pt": "Nº VOO",                  "en": "FLIGHT NO."},
    "op_obs":           {"pt": "OBSERVAÇÕES",              "en": "NOTES"},
}


def _t(key: str, lang: str) -> str:
    entry = _T.get(key, {})
    return entry.get(lang) or entry.get("pt") or key


def _price_brl_usd(brl: float, style, usd_rate):
    """Preço em R$ e, com cotação USD, o valor em USD ABAIXO, em fonte menor
    e sem barra."""
    base = _fmt_brl(brl)
    if usd_rate and usd_rate > 0:
        usd_val = brl / usd_rate
        return Paragraph(
            f"{base}<br/><font size='6' color='#888888'>USD {_fmt_usd_raw(usd_val)}</font>",
            style)
    return Paragraph(base, style)


def _fmt_date(d, lang: str = "pt") -> str:
    if d is None:
        return "–"
    try:
        fmt = "%m/%d/%Y" if lang == "en" else "%d/%m/%Y"
        return d.strftime(fmt)
    except Exception:
        return str(d)


def _fmt_datetime(dt, lang: str = "pt") -> str:
    if dt is None:
        return "–"
    try:
        fmt = "%m/%d/%Y %I:%M%p" if lang == "en" else "%d/%m/%Y %I:%M%p"
        return dt.strftime(fmt)
    except Exception:
        return str(dt)


# ---------------------------------------------------------------------------
# Main generator
# ---------------------------------------------------------------------------
def generate_order_pdf(order, lang: str = "pt") -> io.BytesIO:
    """Return a BytesIO containing the PDF for the given order."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=20 * mm,
        title=f"{_t('order_title', lang)} {order.number}",
    )

    W = A4[0] - 30 * mm

    # ── Styles ────────────────────────────────────────────────────────────
    title_st   = ParagraphStyle("ts", fontSize=13, fontName="Helvetica-Bold",
                                 textColor=BRAND_DARK, alignment=TA_CENTER, spaceAfter=1)
    sub_st     = ParagraphStyle("ss", fontSize=9, fontName="Helvetica-Bold",
                                 textColor=BRAND_GOLD, alignment=TA_CENTER, spaceAfter=6)
    normal     = ParagraphStyle("ns", fontSize=7, textColor=BRAND_DARK, leading=12)
    small      = ParagraphStyle("sm", fontSize=7, textColor=colors.HexColor("#666"), leading=11)
    sec_hdr    = ParagraphStyle("sh", fontSize=7, fontName="Helvetica-Bold",
                                 textColor=BRAND_DARK, leading=12, spaceBefore=3, spaceAfter=3)
    footer_st  = ParagraphStyle("fs", fontSize=7.5, textColor=colors.HexColor("#666"),
                                 alignment=TA_CENTER, leading=11)
    cell_hdr   = ParagraphStyle("ch", fontSize=7, fontName="Helvetica-Bold",
                                 textColor=colors.white, leading=10, alignment=TA_CENTER)
    cell_hdr_l = ParagraphStyle("chl", parent=cell_hdr, alignment=TA_LEFT)
    cell_body  = ParagraphStyle("cb", fontSize=7, textColor=BRAND_DARK, leading=11)
    cell_body_c = ParagraphStyle("cbc", parent=cell_body, alignment=TA_CENTER)
    cell_body_r = ParagraphStyle("cbr", parent=cell_body, alignment=TA_RIGHT)
    cell_bold_r = ParagraphStyle("cbr2", fontSize=7, fontName="Helvetica-Bold",
                                  textColor=BRAND_DARK, alignment=TA_RIGHT, leading=11)
    cell_bold_total = ParagraphStyle("cbt", fontSize=10, fontName="Helvetica-Bold",
                                      textColor=colors.HexColor("#0d9488"),
                                      alignment=TA_RIGHT, leading=12)

    story = []

    # ── Header: logo left + title/number right ──────────────────────────────
    company      = getattr(order, "company", None)
    company_name = (company.name if company else None) or "Executive Car SP"
    company_doc  = (company.document if company else None) or ""

    from ..utils import now_br
    vendor_name = ""
    if order.created_by:
        try:
            from ..models.user import User
            u = User.query.get(order.created_by)
            vendor_name = u.name if u else ""
        except Exception:
            pass

    # Load company logo
    logo_url = (company.logo_url if company else None)
    logo_img = None
    if logo_url:
        try:
            from reportlab.platypus import Image as RLImage
            from flask import current_app
            logo_path = logo_url
            if logo_url.startswith("/uploads/"):
                logo_path = os.path.join(
                    current_app.config["UPLOAD_FOLDER"],
                    logo_url[len("/uploads/"):].lstrip("/")
                )
            elif logo_url.startswith("/static/"):
                logo_path = os.path.join(
                    current_app.root_path, "static",
                    logo_url[len("/static/"):].lstrip("/")
                )
            if os.path.isfile(logo_path):
                logo_img = RLImage(logo_path, width=100 * mm, height=20 * mm, kind="proportional")
        except Exception:
            logo_img = None

    left_cell  = logo_img if logo_img else Paragraph(f"<b>{company_name.upper()}</b>",
                ParagraphStyle("hc", fontSize=12, fontName="Helvetica-Bold",
                               textColor=BRAND_DARK, alignment=TA_LEFT))
    right_cell = Paragraph(
        f"<b>{_t('order_title', lang)}</b><br/><font color='#b88b2d' size='9'><b>No. {order.number}</b></font>",
        ParagraphStyle("hr", fontSize=13, fontName="Helvetica-Bold",
                       textColor=BRAND_DARK, alignment=TA_RIGHT, leading=18))

    hdr_tbl = Table([[left_cell, right_cell]], colWidths=[W * 0.55, W * 0.45])
    hdr_tbl.setStyle(TableStyle([
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING",    (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING",   (0, 0), (-1, -1), 0),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 0),
    ]))
    story.append(hdr_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── Order data table (dark header + gold borders) ─────────────────────
    _STATUS_LABELS_ORD: dict[str, dict[str, str]] = {
        "novo":      {"pt": "Novo",        "en": "New"},
        "aberto":    {"pt": "Aberto",      "en": "Open"},
        "faturado":  {"pt": "Faturado",    "en": "Invoiced"},
        "concluido": {"pt": "Conclu\u00eddo",  "en": "Completed"},
        "fechado":   {"pt": "Conclu\u00eddo",  "en": "Completed"},
        "cancelado": {"pt": "Cancelado",   "en": "Cancelled"},
    }
    status_val = _STATUS_LABELS_ORD.get(order.status or "novo", {}).get(lang, order.status or "–")

    order_col_labels = [
        _t("emission",    lang),
        _t("delivery",    lang),
        _t("vendor_lbl",  lang),
        "STATUS",
    ]
    order_col_values = [
        _fmt_date(order.emission_date, lang),
        _fmt_date(order.delivery_datetime, lang),
        vendor_name or "–",
        status_val,
    ]
    order_meta_tbl = Table(
        [[Paragraph(h, cell_hdr) for h in order_col_labels],
         [Paragraph(order_col_values[0], cell_body_c),
          Paragraph(order_col_values[1], cell_body_c),
          Paragraph(vendor_name or "–", cell_body_c),
          Paragraph(status_val, cell_body_c)]],
        # STATUS = 16% (mesma largura da coluna PAGAMENTO da tabela de pagamento)
        colWidths=[W * 0.22, W * 0.28, W * 0.29, W * 0.21],
    )
    order_meta_tbl.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), BRAND_DARK),
        ("BACKGROUND",    (0, 1), (-1, 1), BRAND_LIGHT),
        ("BOX",           (0, 0), (-1, -1), 1.5, BRAND_GOLD),
        ("INNERGRID",     (0, 0), (-1, -1), 0.5, BRAND_GOLD),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
    ]))
    story.append(order_meta_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── Client table (dark header + gold borders, same as quote PDF) ──────
    client_tbl_data = [
        [Paragraph(_t("company_col", lang), cell_hdr),
         Paragraph(_t("contact_col", lang), cell_hdr),
         Paragraph(_t("email_col",   lang), cell_hdr),
         Paragraph(_t("mobile_col",  lang), cell_hdr)],
        [Paragraph((order.client.name if order.client and order.client.name else order.client_name) or "–", cell_body_c),
         Paragraph((order.client.contact if order.client and order.client.contact else order.contact_name) or "–", cell_body_c),
         Paragraph((order.client.email if order.client and order.client.email else order.email) or "–", cell_body_c),
         Paragraph(_sanitize_phone((order.client.whatsapp if order.client and order.client.whatsapp else (order.client.phone if order.client else None)) or getattr(order, "celular", None) or order.phone or "–"), cell_body_c)],
    ]
    client_tbl = Table(client_tbl_data,
                       colWidths=[W * 0.28, W * 0.24, W * 0.32, W * 0.16])  # CELULAR = PAGAMENTO (16%)
    client_tbl.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), BRAND_DARK),
        ("BACKGROUND",    (0, 1), (-1, 1), BRAND_LIGHT),
        ("BOX",           (0, 0), (-1, -1), 1.5, BRAND_GOLD),
        ("INNERGRID",     (0, 0), (-1, -1), 0.5, BRAND_GOLD),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 6),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
    ]))
    story.append(client_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── Compute adjustments (needed before building the items table) ─────────
    subtotal           = order.total_amount or 0
    discount_v         = order.discount_value or 0
    discount_type      = order.discount_type or "R$"
    other_costs        = order.other_costs_amount or 0
    other_costs_lbl_v  = getattr(order, "other_costs_label", "") or ""
    computed           = order.computed_total

    if discount_type == "%":
        disc_amt = subtotal * (discount_v / 100)
        disc_row_lbl = f"{_t('discount', lang)} ({discount_v:.2f}%)"
    else:
        disc_amt = discount_v
        disc_row_lbl = f"{_t('discount', lang)} ({_fmt_brl(discount_v)})" if discount_v else ""

    # ── Items table (same style as quote PDF) ─────────────────────────────
    i_col_w = [W * 0.05, W * 0.55, W * 0.07, W * 0.17, W * 0.16]  # SUBTOTAL = PAGAMENTO (16%)
    items_rows = [[
        Paragraph(_t("hash_col",    lang), cell_hdr),
        Paragraph(_t("service_col", lang), cell_hdr),
        Paragraph(_t("qty_col",     lang), cell_hdr),
        Paragraph(_t("unit_col",    lang), cell_hdr),
        Paragraph(_t("subtotal_col", lang), cell_hdr),
    ]]
    grand_total = 0.0
    usd_rate = getattr(order, 'usd_rate', None)
    for idx, item in enumerate(sorted(order.items, key=lambda x: x.sort_order or 0), 1):
        service_name_raw  = item.description or "–"
        driver_type_raw   = item.driver_name or ""
        vehicle_desc      = item.vehicle_description or ""
        ref_note_val      = item.ref_note or ""
        cat_name_raw      = (item.category.name if item.category else "") or ""

        service_name_disp = _translate_service(service_name_raw, lang, cat_name_raw)
        cat_name_disp     = _translate_vehicle(cat_name_raw, lang)
        driver_disp       = _translate_driver(driver_type_raw, lang)

        main_parts = []
        if ref_note_val:
            main_parts.append(ref_note_val)
        main_parts.append(service_name_disp)
        main_label = " – ".join(main_parts)

        sub_parts = []
        if driver_disp:
            sub_parts.append(driver_disp)
        if cat_name_disp:
            sub_parts.append(cat_name_disp)
        sub_label = " – ".join(sub_parts)

        # modelo: manual -> descricao cadastrada na categoria -> dicionario fixo;
        # quando preenchido, aparece SEMPRE (mesmo sem categoria/motorista)
        cat_desc = (item.category.description or "") if item.category else ""
        vehicle_model = vehicle_desc or cat_desc or _get_vehicle_model(cat_name_raw, lang)
        if vehicle_model and sub_label:
            sub_label = f'{sub_label} ({vehicle_model})'
        elif vehicle_model:
            sub_label = vehicle_model

        date_prefix = ''
        if item.service_date:
            if lang == 'en':
                date_prefix = item.service_date.strftime('%m/%d')
            else:
                date_prefix = item.service_date.strftime('%d/%m')
            if item.service_time:
                h = item.service_time.hour
                m = item.service_time.minute
                ampm = 'AM' if h < 12 else 'PM'
                h12 = h if 1 <= h <= 12 else (h - 12 if h > 12 else 12)
                date_prefix += f' {h12}:{m:02d}{ampm}'
        if date_prefix:
            main_label = f'{date_prefix} – {main_label}'

        svc_lines = [f"<b>{main_label}</b>"]
        if sub_label:
            svc_lines.append(f'<font color="#334155" size="7">{sub_label}</font>')
        svc_para = Paragraph("<br/>".join(svc_lines), cell_body)

        total = item.total_price or round((item.unit_price or 0) * (item.quantity or 1), 2)
        grand_total += total

        items_rows.append([
            Paragraph(str(idx),                       cell_body_c),
            svc_para,
            Paragraph(str(item.quantity or 1),        cell_body_c),
            _price_brl_usd(item.unit_price or 0, cell_body_r, usd_rate),
            _price_brl_usd(total,                cell_body_r, usd_rate),
        ])

    # Track where item rows end (before adjustment rows)
    item_data_end = len(items_rows)

    # Linha do total dos servicos: rotulo "PREÇO TOTAL" sob a coluna UNIT. e
    # o valor (soma dos servicos) sob a coluna SUBTOTAL
    items_rows.append([
        Paragraph("", cell_body),
        Paragraph("", cell_body),
        Paragraph("", cell_body),
        Paragraph(f"<b>{_t('grand_total_lbl', lang)}</b>", cell_bold_r),
        _price_brl_usd(grand_total, cell_bold_r, usd_rate),
    ])

    # Append discount row if applicable
    # As celulas vazias da linha do total nao devem existir: junta as 3 primeiras
    _adj_style_cmds: list = [("SPAN", (0, item_data_end), (2, item_data_end))]
    if disc_amt:
        # Discount row (valor em USD abaixo quando há cotação)
        disc_cell = f'<font color="#c62828">- {_fmt_brl(disc_amt)}</font>'
        if usd_rate and usd_rate > 0:
            disc_cell += (f'<br/><font size="6" color="#c62828">'
                          f'- USD {_fmt_usd_raw(round(disc_amt / usd_rate, 2))}</font>')
        r = len(items_rows)
        items_rows.append([
            Paragraph(f"<i>{disc_row_lbl}:</i>", cell_body_r),
            "", "", "",
            Paragraph(disc_cell, cell_body_r),
        ])
        _adj_style_cmds += [
            ("SPAN",          (0, r), (3, r)),
            ("BACKGROUND",    (0, r), (-1, r), colors.HexColor("#fff8e1")),
            ("ALIGN",         (0, r), (-1, r), "RIGHT"),
            ("TOPPADDING",    (0, r), (-1, r), 4),
            ("BOTTOMPADDING", (0, r), (-1, r), 4),
        ]
        # Preço Final (C/ Desconto) — logo após a linha do desconto
        r = len(items_rows)
        items_rows.append([
            Paragraph(f"<b>{_t('final_price', lang)}</b>"
                      f"<br/><font size=7>{_t('with_discount', lang)}</font>", cell_body_r),
            "", "", "",
            _price_brl_usd(round(grand_total - disc_amt, 2), cell_bold_r, usd_rate),
        ])
        _adj_style_cmds += [
            ("SPAN",          (0, r), (3, r)),
            ("BACKGROUND",    (0, r), (-1, r), colors.HexColor("#fdf3d8")),
            ("ALIGN",         (0, r), (-1, r), "RIGHT"),
            ("TOPPADDING",    (0, r), (-1, r), 4),
            ("BOTTOMPADDING", (0, r), (-1, r), 4),
        ]

    # Append outros custos row if applicable
    if other_costs:
        r = len(items_rows)
        cost_lbl = other_costs_lbl_v or _t("other_costs", lang)
        items_rows.append([
            Paragraph(f"<i>{cost_lbl}:</i>", cell_body_r),
            "", "", "",
            Paragraph(_fmt_brl(other_costs), cell_body_r),
        ])
        _adj_style_cmds += [
            ("SPAN",          (0, r), (3, r)),
            ("BACKGROUND",    (0, r), (-1, r), colors.HexColor("#fff8e1")),
            ("ALIGN",         (0, r), (-1, r), "RIGHT"),
            ("TOPPADDING",    (0, r), (-1, r), 4),
            ("BOTTOMPADDING", (0, r), (-1, r), 4),
        ]

    items_tbl = Table(items_rows, colWidths=i_col_w, repeatRows=1)
    items_style = TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0),  BRAND_DARK),
        ("BOX",           (0, 0), (-1, -1), 1.5, BRAND_GOLD),
        ("INNERGRID",     (0, 0), (-1, -1), 0.5, BRAND_GOLD),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 5),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",        (1, 1), (1, -1),  "TOP"),
        ("ALIGN",         (1, 0), (1, -1),  "LEFT"),
    ])
    # Alternating background for item rows only (not adjustment rows)
    for row_idx in range(1, item_data_end):
        bg = BRAND_LIGHT if row_idx % 2 == 1 else colors.white
        items_style.add("BACKGROUND", (0, row_idx), (-1, row_idx), bg)
    # Apply adjustment row styles
    for cmd in _adj_style_cmds:
        items_style.add(*cmd)
    items_tbl.setStyle(items_style)
    story.append(items_tbl)
    story.append(Spacer(1, 3 * mm))

    # ── Payment summary table (dark header + gold borders) ────────────────
    pay_method_raw = (order.payment_method or "").strip()
    pay_method_key = pay_method_raw.upper()
    pay_method_lbl = _t(f"pay_{pay_method_key}", lang)
    if pay_method_lbl == f"pay_{pay_method_key}":
        pay_method_lbl = pay_method_raw or "–"
    pay_terms_lbl = _translate_payment_terms((order.payment_terms or "–").strip(), lang)
    billing_lbl   = _billing_label(order.billing_type or "recibo", lang)

    # ── Tabela única de pagamento: Faturamento | Forma de Pagamento |
    #    Prazo Pagamento | Valor | Vencimento | Pagamento ──────────────────
    cell_total_gold = ParagraphStyle("ctg", fontSize=10, fontName="Helvetica-Bold",
                                      textColor=BRAND_GOLD, alignment=TA_CENTER, leading=12)
    # Cabecalho compacto: os 6 rotulos cabem numa linha unica
    cell_hdr_sm = ParagraphStyle("chs", parent=cell_hdr, fontSize=7, leading=10)
    # PT: "VALOR PARCELA" em fonte menor para caber em linha unica na coluna
    cell_hdr_amount_pt = ParagraphStyle("chsx", parent=cell_hdr, fontSize=5.5, leading=9)
    amount_hdr_st = cell_hdr_amount_pt if lang == "pt" else cell_hdr_sm
    pay_rows = [[
        Paragraph(_t("included_col",    lang), cell_hdr_sm),
        Paragraph(_t("payment_col",     lang), cell_hdr_sm),
        Paragraph(_t("prazo_col",       lang), cell_hdr_sm),
        Paragraph(_t("amount_col",      lang), amount_hdr_st),
        Paragraph(_t("due_date",        lang), cell_hdr_sm),
        Paragraph("STATUS <font size='5'>(Pagamento)</font>" if lang == "pt"
                  else "STATUS <font size='5'>(Payment)</font>", cell_hdr_sm),
    ]]
    sorted_pmts = sorted(order.payments, key=lambda p: p.installment_no) if order.payments else []
    total_pmts = len(sorted_pmts)

    # URLs públicas p/ links de pagamento (portal com o token curto do SO)
    from flask import current_app as _ca, has_request_context as _hrc, request as _req
    from ..utils import make_doc_short_token as _mdst
    _portal = (_ca.config.get("PORTAL_BASE_URL") or "").strip().rstrip("/")
    if not _portal and _hrc():
        _portal = _req.host_url.rstrip("/")
    _short = _mdst("so", order.id, _ca.config["SECRET_KEY"]) if _portal else ""

    def _pmt_cells(pmt):
        is_paid      = pmt.is_paid
        status_label = _t("status_paid", lang) if is_paid else _t("status_open", lang)
        # mesmo tamanho de fonte das demais celulas (8pt), texto BRANCO
        # (igual ao PO) sobre o sombreado do status
        st_p = ParagraphStyle("sp", fontSize=7, fontName="Helvetica-Bold",
                               textColor=colors.white, alignment=TA_CENTER, leading=10)
        return [
            _price_brl_usd(pmt.amount or 0, cell_body_r, usd_rate),
            Paragraph(_fmt_date(pmt.due_date, lang),        cell_body_c),
            Paragraph(status_label, st_p),
        ]

    def _pmt_method_cell(pmt):
        # Forma escolhida no Gerar Contas para ESTA parcela; fallback na do SO.
        # Cartão de crédito ABERTO vira link "Pay w/ Paypal" (pagamento via
        # PayPal) no lugar do rótulo CREDIT CARD / CARTÃO DE CRÉDITO.
        raw = (getattr(pmt, "payment_method", "") or order.payment_method or "").strip()
        key = raw.upper()
        if "CART" in key and not pmt.is_paid and _short:
            _register_brands_font()
            _url = f"{_portal}/so/pay/{order.number}/{_short}/{pmt.id}"
            return Paragraph(
                f'<a href="{_url}" color="#003087">'
                f'<font name="FontAwesomeBrands" color="#003087">&#xf1ed;</font> '
                f"<b>Pay w/ Paypal</b></a>", cell_body_c)
        lbl = _t(f"pay_{key}", lang)
        if lbl == f"pay_{key}":
            lbl = raw or "–"
        return Paragraph(lbl, cell_body_c)

    def _pmt_terms_lbl(pmt):
        # Com mais de uma parcela, a coluna PRAZO PAGAMENTO identifica a
        # parcela (Parcela 1/2, Parcela 2/2...) em vez do rótulo do prazo
        if len(sorted_pmts) > 1:
            lbl = "Parcela" if lang == "pt" else "Installment"
            return f"{lbl} {pmt.installment_no}/{total_pmts}"
        # Parcelamento escolhido no Gerar Contas para ESTA parcela; fallback no do SO
        raw = (getattr(pmt, "payment_terms", "") or order.payment_terms or "").strip()
        if not raw:
            return "–"
        return _translate_payment_terms(raw, lang) or raw

    # primeira linha de dados: faturamento/forma/prazo + a PRIMEIRA parcela
    primeira = _pmt_cells(sorted_pmts[0]) if sorted_pmts else [Paragraph("", cell_body_c)] * 3
    pay_rows.append([
        Paragraph(billing_lbl,            cell_body_c),
        _pmt_method_cell(sorted_pmts[0]) if sorted_pmts else Paragraph("–", cell_body_c),
        Paragraph(_pmt_terms_lbl(sorted_pmts[0]) if sorted_pmts else "–", cell_body_c),
        *primeira,
    ])
    for pmt in sorted_pmts[1:]:
        pay_rows.append([
            Paragraph("", cell_body_c),
            _pmt_method_cell(pmt),
            Paragraph(_pmt_terms_lbl(pmt), cell_body_c),
            *_pmt_cells(pmt),
        ])

    pay_tbl = Table(pay_rows, colWidths=[W * 0.13, W * 0.17, W * 0.22,
                                         W * 0.16, W * 0.14, W * 0.18],
                    repeatRows=1)
    pay_style = TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0), BRAND_DARK),
        ("BACKGROUND",    (0, 1), (-1, 1), BRAND_LIGHT),
        ("BOX",           (0, 0), (-1, -1), 1.5, BRAND_GOLD),
        ("INNERGRID",     (0, 0), (-1, -1), 0.5, BRAND_GOLD),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 4),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
        ("ALIGN",         (3, 0), (3, -1), "RIGHT"),
    ])
    for idx, pmt in enumerate(sorted_pmts):
        row_idx = idx + 1   # a primeira parcela esta na linha 1
        if row_idx >= 2:
            row_bg = BRAND_LIGHT if row_idx % 2 == 0 else colors.white
            pay_style.add("BACKGROUND", (0, row_idx), (2, row_idx), row_bg)
        # sombreados um pouco mais claros para todos os status
        st_bg = colors.HexColor("#388E3C") if pmt.is_paid else colors.HexColor("#F57C00")
        pay_style.add("BACKGROUND", (5, row_idx), (5, row_idx), st_bg)
    # Com mais de uma parcela, o Faturamento faz merge vertical entre as
    # linhas; Forma de Pagamento e Prazo são POR PARCELA (escolhidos no
    # Gerar Contas de cada uma)
    if len(sorted_pmts) > 1:
        last_row = len(pay_rows) - 1
        pay_style.add("SPAN", (0, 1), (0, last_row))
        pay_style.add("VALIGN", (0, 1), (0, last_row), "MIDDLE")
    pay_tbl.setStyle(pay_style)
    story.append(pay_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── Observations ──────────────────────────────────────────────────────
    obs_hdr_label = "OBSERVAÇÕES" if lang == "pt" else "NOTES"
    story.append(Paragraph(obs_hdr_label, sec_hdr))
    story.append(HRFlowable(width=W, thickness=1, color=BRAND_GOLD, spaceAfter=3))
    bullet_st = ParagraphStyle("obs_bullet", parent=normal, leftIndent=12, firstLineIndent=-8)
    # Frase de overtime removida definitivamente do PDF de SO (todos os idiomas).
    if order.obs:
        from ..utils.translate import translate_obs
        obs_text = translate_obs(order.obs, lang) if lang != "pt" else order.obs
        for line in obs_text.splitlines():
            safe = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            if not safe.strip():
                story.append(Spacer(1, 3))
            elif safe.lstrip().startswith("- ") or safe.lstrip().startswith("* "):
                text = safe.lstrip()[2:]
                story.append(Paragraph(f"\u2022 {text}", bullet_st))
            else:
                story.append(Paragraph(safe, normal))
    story.append(Spacer(1, 4 * mm))

    # ── Formas de pagamento (12/2026): abaixo de Observações, o PDF lista as
    #    formas de pagamento das parcelas ABERTAS em COLUNAS lado a lado: QR
    #    Code PIX estático com o valor da parcela e dados bancários (PT ≠ EN).
    #    O cartão de crédito NÃO entra aqui — na tabela de parcelas a coluna
    #    FORMA PAGAMENTO mostra o link "Pay w/ Paypal". ─────────────────────
    _open_pmts = [p for p in sorted_pmts if not p.is_paid]

    def _pmt_m(p):
        return (getattr(p, "payment_method", "") or order.payment_method or "").strip().upper()

    _pix_open  = [p for p in _open_pmts if "PIX" in _pmt_m(p)]
    _has_wire  = any("TRANSFER" in _pmt_m(p) for p in _open_pmts)
    if _open_pmts and (_pix_open or _has_wire):
        import base64 as _b64
        from reportlab.platypus import Image as _RLImage

        story.append(Spacer(1, 2 * mm))
        _pay_title = ("Selecione sua forma de pagamento" if lang == "pt" else "Payment Method")
        story.append(Paragraph(_pay_title, sec_hdr))
        story.append(HRFlowable(width=W, thickness=1, color=BRAND_GOLD, spaceAfter=4))

        _col_hdr = ParagraphStyle("paych", parent=cell_hdr, fontSize=7.5, leading=10)
        _lbl_c   = ParagraphStyle("paylblc", parent=small, alignment=TA_CENTER, leading=11)
        _code_st = ParagraphStyle("paycode", parent=small, fontSize=5.5, leading=8,
                                  textColor=colors.HexColor("#555555"),
                                  splitLongWords=1, alignment=TA_CENTER)
        _bank_st = ParagraphStyle("paybank", parent=small, leading=11)

        def _p_lbl(p):
            if total_pmts > 1:
                base = (f"Parcela {p.installment_no}/{total_pmts}" if lang == "pt"
                        else f"Installment {p.installment_no}/{total_pmts}")
            else:
                base = ("Pagamento único" if lang == "pt" else "Single payment")
            return base + f" · {_fmt_brl(p.balance)}"

        _cols = []  # [(título da coluna, [flowables])]

        if _pix_open:
            from ..services.static_pix_service import build_static_pix as _build_pix
            _cells = []
            for _i, _p in enumerate(_pix_open):
                _code = ""
                try:
                    _pix = _build_pix(_p.balance)
                    _qr = _RLImage(io.BytesIO(_b64.b64decode(_pix["qrcode_base64"])),
                                   width=22 * mm, height=22 * mm)
                    _qr.hAlign = "CENTER"
                    _code = _pix.get("pix_codigo", "")
                except Exception:
                    _qr = Paragraph("PIX indisponível", _lbl_c)
                if _i:
                    _cells.append(Spacer(1, 3 * mm))
                _cells += [_qr,
                           Paragraph(f"<b>{_p_lbl(_p)}</b>", _lbl_c),
                           Paragraph(_code, _code_st)]
            _cols.append(("PIX", _cells))

        if _has_wire:
            if lang == "pt":
                _cells = [Paragraph(
                    "<b>BANCO INTER</b><br/>"
                    "CÓD. 077 | AG 0001-9 | CC 18091700-5<br/>"
                    "FAVORECIDO: EXECUTIVE COMÉRCIO E SERVICOS", _bank_st)]
            else:
                _cells = [Paragraph(
                    "<b>Payment in Dollar - USD</b><br/>"
                    "<b>Beneficiary (Field 59):</b> EXECUTIVE COMERCIO E SERVICOS LTDA<br/>"
                    "IBAN / Account: BR4100416968000010180917005C1<br/>"
                    "<b>Intermediary bank (Field 56):</b> JP Morgan Chase N.A.<br/>"
                    "SWIFT: CHASUS33 · ABA: 021000021<br/>"
                    "<b>Destination bank (Field 57):</b> SWIFT: ITEMBRSP — Banco Inter S.A.",
                    _bank_st),
                    Paragraph(
                    "<b>Payment in Euro - EUR</b><br/>"
                    "<b>Beneficiary (Field 59):</b> EXECUTIVE COMERCIO E SERVICOS LTDA<br/>"
                    "IBAN / Account: BR4100416968000010180917005C1<br/>"
                    "<b>Intermediary bank (Field 56):</b> JP Morgan AG · SWIFT: CHASDEFX<br/>"
                    "<b>Destination bank (Field 57):</b> SWIFT: ITEMBRSP — Banco Inter S.A.",
                    _bank_st)]
            _cols.append(("TRANSFERÊNCIA BANCÁRIA" if lang == "pt" else "WIRE TRANSFER", _cells))

        _n = len(_cols)
        _pay_tbl = Table(
            [[Paragraph(h, _col_hdr) for h, _ in _cols],
             [_cells for _, _cells in _cols]],
            colWidths=[W / _n] * _n)
        _pay_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, 0), BRAND_DARK),
            ("BOX",           (0, 0), (-1, -1), 1.5, BRAND_GOLD),
            ("INNERGRID",     (0, 0), (-1, -1), 0.5, BRAND_GOLD),
            ("VALIGN",        (0, 0), (-1, -1), "TOP"),
            ("VALIGN",        (0, 0), (-1, 0), "MIDDLE"),
            ("ALIGN",         (0, 0), (-1, 0), "CENTER"),
            ("TOPPADDING",    (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING",   (0, 0), (-1, -1), 8),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
        ]))
        story.append(_pay_tbl)
        story.append(Spacer(1, 2 * mm))

    # ── Serviços Inclusos (selecionados na tela do SO) ────────────────────────
    _inc_raw = getattr(order, "inclusions_json", None)
    _inclusoes = None
    if _inc_raw:
        import json as _json
        try:
            _inclusoes = _json.loads(_inc_raw)
        except (TypeError, ValueError):
            _inclusoes = None
    if _inclusoes is None:
        # sem registro salvo: padrão histórico (os 4 inclusos, como a RFQ)
        from ..models.quote import DEFAULT_INCLUSIONS as _DI
        _inclusoes = [{"text_pt": d["text_pt"], "text_en": d["text_en"]}
                      for d in _DI if d.get("group") == "incluso"]
    if _inclusoes:
        story.append(Paragraph(f"<b>{_t('incluso_hdr', lang)}</b>", sec_hdr))
        for _inc in _inclusoes:
            if not isinstance(_inc, dict):
                continue
            _txt = _inc.get("text_en") if lang == "en" and _inc.get("text_en") else _inc.get("text_pt", "")
            if _txt:
                story.append(Paragraph(f"• {_txt}", bullet_st))
        story.append(Spacer(1, 4 * mm))

    # ── Política de Cancelamento (opção da tela do SO) ────────────────────────
    if getattr(order, "include_cancel_policy", None) is not False:
        story.append(Spacer(1, 3 * mm))
        story.append(HRFlowable(width=W, thickness=0.5,
                                 color=colors.HexColor("#cccccc"), spaceAfter=3 * mm))
        story.append(Paragraph(f"<b>{_t('cancel_policy', lang)}</b>", sec_hdr))
        for k in ("cancel_72", "cancel_48", "cancel_24"):
            story.append(Paragraph(f"  • {_t(k, lang)}", bullet_st))
        story.append(Spacer(1, 4 * mm))

    # ── Página 2 (DETALHES DA AGENDA) removida em 11/2026 ────────────────
    # A agenda operacional é acompanhada no Controle de Despacho — o PDF
    # termina após Observações/Inclusos/Política de Cancelamento.


    # ── Footer as page callback (like quote PDF) ───────────────────────────
    cnpj_lbl_footer = "CNPJ" if lang == "pt" else "TAX ID"
    tax_part     = (f"{company_name} \u2022 {cnpj_lbl_footer} {company_doc}" if company_doc else company_name)
    now_str      = now_br().strftime("%m/%d/%Y %I:%M%p" if lang == "en" else "%d/%m/%Y %I:%M%p")
    _footer_line = f"{_t('generated', lang)} {now_str}   \u2022   {tax_part}"
    _lm, _rm, _pw = 15 * mm, A4[0] - 15 * mm, A4[0]

    def _draw_footer(canvas, _doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#cccccc"))
        canvas.setLineWidth(0.5)
        canvas.line(_lm, 14 * mm, _rm, 14 * mm)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawCentredString(_pw / 2, 9 * mm, _footer_line)
        # Site com ícone + hiperlink, centralizado, abaixo do "Gerado"
        from reportlab.pdfbase.pdfmetrics import stringWidth
        _register_web_font()
        try:
            icon_w = stringWidth(SITE_ICON, "FontAwesome", 7.5)
        except Exception:
            icon_w = 0.0
        url_w = stringWidth(SITE_URL, "Helvetica", 7.5)
        gap = 2
        x0 = (_pw - (icon_w + gap + url_w)) / 2
        y_site = 4.5 * mm
        if icon_w:
            canvas.setFont("FontAwesome", 7.5)
            canvas.setFillColor(colors.HexColor("#1565c0"))
            canvas.drawString(x0, y_site, SITE_ICON)
        x_url = x0 + icon_w + gap
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#1565c0"))
        canvas.drawString(x_url, y_site, SITE_URL)
        canvas.linkURL(SITE_URL, (x_url, y_site - 1, x_url + url_w, y_site + 3),
                       relative=1)
        canvas.restoreState()

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer,
              canvasmaker=_NewWindowCanvas)
    buffer.seek(0)
    return buffer
