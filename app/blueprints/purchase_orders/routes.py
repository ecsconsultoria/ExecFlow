"""Purchase Orders blueprint routes."""
import json
from flask import current_app, make_response, render_template, request, redirect, url_for, flash, send_file, jsonify
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload, selectinload, lazyload
from . import purchase_orders_bp
from ...models.purchase_order import PurchaseOrder, POPayment, POItem, PO_STATUSES
from ...models.supplier import Supplier
from ...models.service import Service, ServicePricing
from ...models.vehicle import VehicleCategory
from ...models.service_order import ServiceOrder
from ...models.order import Order, OrderItem
from ...extensions import db, csrf
from ...services import purchase_order_service as pos
from ...services import margin_service
from ...utils.audit import log_activity
from ...utils.decorators import require_permission
from ...utils import now_br
from ...utils.export  import csv_response
from ...utils.helpers import parse_brl


def _void_po_financial_records(po):
    """Soft-delete todos os FinancialRecords vinculados às parcelas da PO."""
    from ...services.financial_service import void_payment_financial_records
    void_payment_financial_records(po.payments, "po_payment")


def _normalize_lang(value: str) -> str:
    """Normaliza o idioma do PDF ('pt'/'en').

    Aceita valores malformados vindos de links antigos (ex.: 'pt?ts=123',
    'en?_cb=456') cortando no primeiro '?'. Qualquer outro valor vira 'pt'.
    """
    lang = (value or "pt").split("?")[0]
    return lang if lang in ("pt", "en") else "pt"



@purchase_orders_bp.route("/")
@login_required
@require_permission("po.view")
def index():
    cid    = current_user.company_id
    status = request.args.get("status", "")
    q      = request.args.get("q", "")
    # IMPORTANT: PurchaseOrder model declares many relationships as lazy="joined"
    # (creator, supplier, service, service_order, order, vehicle_category). When
    # cascaded through Order/ServiceOrder (which also have many lazy="joined"
    # users), a plain .all() generates a 15+ JOIN query that is catastrophically
    # slow on SQLite+OneDrive. We neutralize those defaults with lazyload('*')
    # and only eager-load what the template actually uses.
    query  = (PurchaseOrder.query
              .options(
                  lazyload('*'),
                  joinedload(PurchaseOrder.supplier).lazyload('*'),
                  joinedload(PurchaseOrder.order).lazyload('*'),
                  selectinload(PurchaseOrder.items),
                  # payments é lazy="dynamic" — não suporta eager load
              )
              .filter_by(company_id=cid)
              .filter(PurchaseOrder.deleted_at.is_(None)))
    if status:
        if "," in status:
            query = query.filter(PurchaseOrder.status.in_([s.strip() for s in status.split(",") if s.strip()]))
        elif status == "aberto_faturado":
            query = query.filter(PurchaseOrder.status.in_(["aberto", "faturado"]))
        else:
            query = query.filter_by(status=status)
    else:
        # Exclui rascunhos não salvos e POs excluídas da listagem padrão
        query = query.filter(PurchaseOrder.status.notin_(["excluido"]))  # 10/2026: rascunhos aparecem na lista
    if q:
        from ...models.supplier import Supplier
        query = query.outerjoin(Supplier, PurchaseOrder.supplier_id == Supplier.id).filter(
            PurchaseOrder.number.ilike(f"%{q}%") |
            Supplier.name.ilike(f"%{q}%")
        )
    # Filtro por periodo (data de criacao): De/Até inclusivos
    from datetime import date as _date, timedelta as _td
    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")
    try:
        d_from = _date.fromisoformat(date_from) if date_from else None
    except ValueError:
        d_from = None
    try:
        d_to = _date.fromisoformat(date_to) if date_to else None
    except ValueError:
        d_to = None
    if d_from:
        query = query.filter(PurchaseOrder.created_at >= d_from)
    if d_to:
        query = query.filter(PurchaseOrder.created_at < d_to + _td(days=1))

    # Lista completa, sem paginação — todos os pedidos aparecem
    all_filtered = query.order_by(
        PurchaseOrder.pickup_datetime.asc().nullsfirst(),
        PurchaseOrder.id.desc()
    ).all()
    po_list = all_filtered
    total_filtered         = sum(p.computed_total or 0 for p in all_filtered)
    total_paid_filtered    = sum(p.total_paid() or 0 for p in all_filtered)
    total_pending_filtered = sum(p.total_pending() or 0 for p in all_filtered)

    resp = make_response(render_template(
        "purchase_orders/index.html",
        po_list=po_list,
        status=status, q=q, date_from=date_from, date_to=date_to,
        PO_STATUSES=PO_STATUSES,
        total_filtered=total_filtered,
        total_paid_filtered=total_paid_filtered,
        total_pending_filtered=total_pending_filtered,
    ))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@purchase_orders_bp.route("/bulk-faturar", methods=["POST"])
@login_required
def bulk_faturar():
    try:
        if not current_user.has_permission("financial.manage"):
            return jsonify({"ok": False, "error": "Permissão negada"}), 403
        data = request.get_json(force=True, silent=True) or {}
        ids = data.get("ids", [])
        if not ids:
            return jsonify({"ok": False, "error": "Nenhuma PO selecionada"}), 400
        results = {"ok": True, "faturados": 0, "falhas": 0, "erros": []}
        for pid in ids:
            try:
                po = PurchaseOrder.query.filter_by(id=int(pid), company_id=current_user.company_id).filter(
                    PurchaseOrder.deleted_at.is_(None)
                ).first()
                if not po:
                    results["falhas"] += 1
                    results["erros"].append(f"PO {pid} não encontrada")
                    continue
                if po.status not in ("aberto", "aprovado", "em_execucao"):
                    results["falhas"] += 1
                    results["erros"].append(f"{po.number} não pode ser faturada (status: {po.status_label})")
                    continue
                if not po.supplier_id:
                    results["falhas"] += 1
                    results["erros"].append(f"{po.number} sem fornecedor selecionado")
                    continue
                pos.faturar(po, current_user.id)
                log_activity("po", po.id, po.company_id, "Faturada (bulk)", current_user.id)
                results["faturados"] += 1
            except Exception as e:
                results["falhas"] += 1
                results["erros"].append(f"Erro na PO {pid}: {str(e)}")
        db.session.commit()
        return jsonify(results)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


csrf.exempt(bulk_faturar)


@purchase_orders_bp.route("/bulk-concluir", methods=["POST"])
@login_required
def bulk_concluir():
    """Conclui várias POs faturadas simultaneamente.

    Dá baixa nas parcelas pendentes assumindo a data do dia como data de
    pagamento e conclui a PO (faturado → pago, rótulo "Concluído").
    """
    try:
        if not current_user.has_permission("financial.manage"):
            return jsonify({"ok": False, "error": "Permissão negada"}), 403
        data = request.get_json(force=True, silent=True) or {}
        ids = data.get("ids", [])
        if not ids:
            return jsonify({"ok": False, "error": "Nenhuma PO selecionada"}), 400
        today = now_br().date()
        results = {"ok": True, "concluidos": 0, "falhas": 0, "erros": []}
        for pid in ids:
            try:
                po = PurchaseOrder.query.filter_by(id=int(pid), company_id=current_user.company_id).filter(
                    PurchaseOrder.deleted_at.is_(None)
                ).first()
                if not po:
                    results["falhas"] += 1
                    results["erros"].append(f"PO {pid} não encontrada")
                    continue
                if po.status != "faturado":
                    results["falhas"] += 1
                    results["erros"].append(f"{po.number} não está faturada (status: {po.status_label})")
                    continue
                payments = list(po.payments)
                if not payments:
                    results["falhas"] += 1
                    results["erros"].append(f"{po.number} sem parcelas geradas")
                    continue
                # Baixa das parcelas pendentes com a data do dia
                for pmt in payments:
                    if not pmt.is_paid:
                        pos.baixa(pmt, pmt.balance, current_user.id, paid_date=today)
                # A baixa avança para 'pago' quando tudo está quitado; senão força
                if po.status == "faturado":
                    po.status = "pago"
                    po.paid_at = now_br()
                log_activity("po", po.id, po.company_id, "Concluída (bulk)", current_user.id)
                results["concluidos"] += 1
            except Exception as e:
                results["falhas"] += 1
                results["erros"].append(f"Erro na PO {pid}: {str(e)}")
        db.session.commit()
        return jsonify(results)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


csrf.exempt(bulk_concluir)


@purchase_orders_bp.route("/export")
@login_required
@require_permission("po.view")
def export_csv():
    """Exporta lista de Purchase Orders como CSV (Excel)."""
    cid    = current_user.company_id
    status = request.args.get("status", "")
    q      = request.args.get("q", "")
    query  = (PurchaseOrder.query
              .options(
                  lazyload('*'),
                  joinedload(PurchaseOrder.supplier).lazyload('*'),
                  joinedload(PurchaseOrder.order).lazyload('*'),
                  selectinload(PurchaseOrder.items),
              )
              .filter_by(company_id=cid)
              .filter(PurchaseOrder.deleted_at.is_(None)))
    if status:
        if "," in status:
            query = query.filter(PurchaseOrder.status.in_([s.strip() for s in status.split(",") if s.strip()]))
        elif status == "aberto_faturado":
            query = query.filter(PurchaseOrder.status.in_(["aberto", "faturado"]))
        else:
            query = query.filter_by(status=status)
    else:
        query = query.filter(PurchaseOrder.status.notin_(["excluido"]))  # 10/2026: rascunhos aparecem na lista
    if q:
        from ...models.supplier import Supplier
        query = query.outerjoin(Supplier, PurchaseOrder.supplier_id == Supplier.id).filter(
            PurchaseOrder.number.ilike(f"%{q}%") |
            Supplier.name.ilike(f"%{q}%")
        )
    from datetime import date as _date, timedelta as _td
    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")
    try:
        d_from = _date.fromisoformat(date_from) if date_from else None
    except ValueError:
        d_from = None
    try:
        d_to = _date.fromisoformat(date_to) if date_to else None
    except ValueError:
        d_to = None
    if d_from:
        query = query.filter(PurchaseOrder.created_at >= d_from)
    if d_to:
        query = query.filter(PurchaseOrder.created_at < d_to + _td(days=1))
    po_list = query.order_by(
        PurchaseOrder.pickup_datetime.asc().nullsfirst(),
        PurchaseOrder.id.desc()
    ).all()

    from datetime import date as _date
    headers = ["Nº PO", "Nº SO", "Fornecedor", "Passageiro", "Data", "Valor", "Status"]
    rows = []
    for po in po_list:
        total = po.computed_total if po.computed_total else 0
        rows.append([
            po.number,
            po.order.number if po.order else "–",
            po.supplier.name if po.supplier else "–",
            po.passenger_name or "–",
            po.created_at.strftime("%d/%m/%Y") if po.created_at else "–",
            f"R$ {total:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            po.status_label,
        ])
    filename = f"purchase_orders_{_date.today().isoformat()}.csv"
    return csv_response(filename, headers, rows)


# ─── Context helper ─────────────────────────────────────────────────────────

def _build_context(cid):
    """Returns (suppliers, services, categories, suppliers_json, services_json, drivers)."""
    suppliers  = Supplier.query.filter_by(company_id=cid, deleted_at=None, is_active=True).order_by(Supplier.name).all()
    services   = Service.query.filter_by(is_active=True).order_by(Service.name).all()
    categories = VehicleCategory.query.filter_by(is_active=True).order_by(VehicleCategory.sort_order).all()
    from ...models.driver import Driver
    drivers = (Driver.query
               .filter_by(company_id=cid, is_active=True, deleted_at=None)
               .order_by(Driver.name).all())
    drivers_json = json.dumps([[d.name, d.phone or ""] for d in drivers])
    from ...models.vehicle import Vehicle
    vehicles = (Vehicle.query
                .filter_by(company_id=cid, is_active=True, deleted_at=None)
                .order_by(Vehicle.name).all())
    vehicles_json = json.dumps([[(v.name or v.model or v.plate or ""), v.plate or ""] for v in vehicles])
    suppliers_json = json.dumps({str(s.id): {
        'contact': s.contact or '', 'email': s.email or '',
        'phone': s.phone or '', 'document': s.document or '',
    } for s in suppliers})
    services_json = json.dumps({str(sv.id): {
        'requires_vehicle': getattr(sv, 'requires_vehicle', False),
        'requires_route':   getattr(sv, 'requires_route',   False),
        'requires_passenger': getattr(sv, 'requires_passenger', False),
    } for sv in services})
    return suppliers, services, categories, suppliers_json, services_json, drivers, drivers_json, vehicles, vehicles_json


# ─── New — exibe formulário de criação de PO ────────────────────────────────

@purchase_orders_bp.route("/new", methods=["GET", "POST"])
@login_required
@require_permission("po.create")
def new():
    cid = current_user.company_id

    if request.method == "POST":
        # Criação a partir de SO com itens selecionados (modal de seleção da tela do SO)
        order_id = request.form.get("order_id", type=int)
        if order_id:
            linked_order = Order.query.filter_by(id=order_id, company_id=cid).first_or_404()
            item_ids = request.form.getlist("item_ids", type=int)
            if not item_ids:
                flash("Selecione ao menos um item para abrir a PO.", "warning")
                return redirect(url_for("orders.detail", oid=linked_order.id))
            po = pos.create_from_order(linked_order, current_user.id, item_ids=item_ids)
            log_activity("po", po.id, po.company_id,
                         f"Criada a partir de SO com {len(item_ids)} item(ns)", current_user.id)
            margin_service.recalculate_order(linked_order)
            db.session.commit()
            flash(f"PO {po.number} criada a partir do pedido {linked_order.number} "
                  f"({len(item_ids)} item(ns)).", "success")
            return redirect(url_for("purchase_orders.detail", po_id=po.id))

        data = request.form.to_dict()

        # Parse pickup_datetime from separate date+time fields
        pd = data.pop("pickup_date", "")
        pt = data.pop("pickup_time", "")
        if pd:
            data["pickup_datetime"] = f"{pd}T{pt}" if pt else f"{pd}T00:00"

        # Numeric conversions
        if data.get("amount"):
            data["amount"] = parse_brl(data["amount"])
        if data.get("pax_count"):
            try:
                data["pax_count"] = int(data["pax_count"])
            except ValueError:
                data["pax_count"] = 1

        po = pos.create(cid, data, current_user.id)
        log_activity("po", po.id, po.company_id, "Criada", current_user.id)
        if po.order_id and po.order:
            margin_service.recalculate_order(po.order)
        db.session.commit()
        flash(f"PO {po.number} criada com sucesso.", "success")
        return redirect(url_for("purchase_orders.detail", po_id=po.id))

    # GET — se order_id, auto-cria PO vinculada ao SO e redireciona para detail
    order_id = request.args.get("order_id", type=int)
    if order_id:
        linked_order = Order.query.filter_by(id=order_id, company_id=cid).first_or_404()
        po = pos.create_from_order(linked_order, current_user.id)
        log_activity("po", po.id, po.company_id, "Criada a partir de SO", current_user.id)
        margin_service.recalculate_order(linked_order)
        db.session.commit()
        flash(f"PO {po.number} criada a partir do pedido {linked_order.number}.", "success")
        return redirect(url_for("purchase_orders.detail", po_id=po.id))
    linked_order = None
    suppliers, services, categories, suppliers_json, services_json, drivers, drivers_json, vehicles, vehicles_json = _build_context(cid)
    resp = make_response(render_template("purchase_orders/detail.html",
                           po=None,
                           linked_order=linked_order,
                           suppliers=suppliers, services=services, categories=categories,
                           suppliers_json=suppliers_json, services_json=services_json,
                           drivers=drivers, drivers_json=drivers_json,
                           vehicles=vehicles, vehicles_json=vehicles_json,
                           PO_STATUSES=PO_STATUSES,
                           audit_logs=[],
                           open_orders=[]))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ─── PDF ─────────────────────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/pdf")
@login_required
@require_permission("po.view")
def pdf(po_id):
    import gc
    from ...services.purchase_order_pdf import generate_po_pdf
    # Neutraliza lazy="joined" em cascata (6 relacionamentos) que estouram memoria.
    # NOTE: PurchaseOrder.payments e lazy="dynamic" — nao pode usar selectinload nele.
    po   = (PurchaseOrder.query
            .options(
                lazyload('*'),
                joinedload(PurchaseOrder.company).lazyload('*'),
                joinedload(PurchaseOrder.supplier).lazyload('*'),
                joinedload(PurchaseOrder.order).lazyload('*'),
                joinedload(PurchaseOrder.service_order).lazyload('*'),
                selectinload(PurchaseOrder.items),
            )
            .populate_existing()
            .filter_by(id=po_id, company_id=current_user.company_id)
            .first_or_404())
    lang = _normalize_lang(request.args.get("lang", "pt"))
    buf  = generate_po_pdf(po, lang=lang)
    buf.seek(0)
    gc.collect()
    resp = make_response(send_file(buf, mimetype="application/pdf",
                           download_name=f"{po.number}.pdf",
                           as_attachment=False, conditional=False))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ─── Detail ──────────────────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/signed-agenda-link", methods=["POST"])
@login_required
@require_permission("po.view")
def signed_agenda_link(po_id):
    """Gera o link bonito da agenda com SELEÇÃO ASSINADA (à prova de
    adulteração). Body: item_ids=1,2,3 — devolve {url}."""
    po = (PurchaseOrder.query
          .filter_by(id=po_id, company_id=current_user.company_id, deleted_at=None)
          .first_or_404())
    raw = (request.form.get("item_ids") or "").strip()
    ids = []
    for tok in raw.split(","):
        if tok.strip().isdigit():
            iid = int(tok.strip())
            if iid in {it.id for it in po.items} and iid not in ids:
                ids.append(iid)
    if not ids:
        return jsonify({"ok": False, "error": "Nenhum item válido"}), 400
    from ...utils import signed_items_token
    token = signed_items_token("po", po.id, ids, current_app.config["SECRET_KEY"])
    portal = current_app.config.get("PORTAL_BASE_URL", "").strip().rstrip("/")
    if not portal:
        portal = request.host_url.rstrip("/")
    return jsonify({"ok": True,
                    "url": f"{portal}/po/schedule/{po.number}/{token}"})


@purchase_orders_bp.route("/<int:po_id>")
@login_required
@require_permission("po.view")
def detail(po_id):
    from ...models.audit import AuditLog
    # Neutraliza varios lazy="joined" do PurchaseOrder (6 relacionamentos)
    # que cascateiam Order/ServiceOrder/users — estoura memoria no Render 512MB.
    po  = (PurchaseOrder.query
           .options(
               lazyload('*'),
               joinedload(PurchaseOrder.supplier).lazyload('*'),
               joinedload(PurchaseOrder.order).lazyload('*'),
               selectinload(PurchaseOrder.items),
           )
           .filter_by(id=po_id, company_id=current_user.company_id)
           .first_or_404())
    cid = current_user.company_id
    suppliers, services, categories, suppliers_json, services_json, drivers, drivers_json, vehicles, vehicles_json = _build_context(cid)
    audit_logs = AuditLog.query.filter_by(entity="po", entity_id=po.id).order_by(AuditLog.created_at.asc()).all()

    # Link público da agenda do fornecedor (endereço do próprio ExecFlow + token)
    from ...services.po_agenda import po_token
    from ...utils import make_portal_token
    agenda_url = (request.host_url.rstrip("/")
                  + url_for("public_po.agenda", po_id=po.id, token=po_token(po.id)))
    # Link curto (base36 minúscula do id) — copiado pelo botão "Copiar agenda"
    from ...services.short_link import encode_lower as _short_encode
    _short_base = current_app.config.get("SHORT_BASE_URL",
                                         "https://checkin.executivecarsp.com").rstrip("/")
    agenda_short_url = f"{_short_base}/l/p/{_short_encode(po.id)}"
    # SOs abertos — para o modal "Adicionar do SO" (default: SO vinculado)
    open_orders = (Order.query
                   .filter_by(company_id=cid, deleted_at=None)
                   .filter(Order.status.notin_(("cancelado", "excluido", "concluido")))
                   .order_by(Order.id.desc()).all())
    # Links bonitos do portal (token curto): PDF e agenda da PO.
    # Vazio = host da requisição (dev/local); produção usa PORTAL_BASE_URL.
    _portal = (current_app.config.get("PORTAL_BASE_URL", "") or "").strip().rstrip("/")
    if not _portal:
        _portal = request.host_url.rstrip("/")
    from ...utils import make_doc_short_token
    _short_po = make_doc_short_token("po", po.id, current_app.config["SECRET_KEY"])
    agenda_public_url = f"{_portal}/po/schedule/{po.number}/{_short_po}"
    # Base curta legada (base36) — links antigos continuam funcionando
    agenda_short_public = f"{_portal}/l/p/{_short_encode(po.id)}"
    pdf_public_base = f"{_portal}/po/{po.number}/{_short_po}"

    # Etapa 11B: timeline de baixas SOMENTE LEITURA (audit_logs) para exibição
    from ...services.payment_history_service import build_baixa_history
    payments_by_no = {p.installment_no: p for p in po.payments}
    baixa_history = build_baixa_history(audit_logs, payments_by_no)

    resp = make_response(render_template("purchase_orders/detail.html",
                           po=po,
                           suppliers=suppliers, services=services, categories=categories,
                           suppliers_json=suppliers_json, services_json=services_json,
                           drivers=drivers, drivers_json=drivers_json,
                           vehicles=vehicles, vehicles_json=vehicles_json,
                           linked_order=po.order,
                           PO_STATUSES=PO_STATUSES,
                           audit_logs=audit_logs,
                           baixa_history=baixa_history,
                           agenda_url=agenda_url,
                           agenda_short_url=agenda_short_url,
                           agenda_public_url=agenda_public_url,
                           agenda_short_public=agenda_short_public,
                           pdf_public_base=pdf_public_base,
                           open_orders=open_orders))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ─── Save All ────────────────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/save", methods=["POST"])
@login_required
@require_permission("po.edit")
def save_all(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    if po.status in ("concluido", "cancelado"):
        flash("PO não pode ser editada no status atual.", "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po_id))
    try:
        data = request.form.to_dict()
        data.pop("order_id", None)   # never change linked order via save
        # PO-level notes are handled by update_obs (separate form).
        # Payment rows also have name="notes" which would overwrite po.notes.
        data.pop("notes", None)
        data.pop("internal_notes", None)
        pd = data.pop("pickup_date", "")
        pt = data.pop("pickup_time", "")
        if pd:
            data["pickup_datetime"] = f"{pd}T{pt}" if pt else f"{pd}T00:00"

        # Normalize numeric fields coming from the form (empty -> 0.0 / 1)
        for f in ("amount", "discount_value", "freight_amount", "other_costs_amount"):
            raw = data.get(f, None)
            if raw in (None, ""):
                data[f] = 0.0
                continue
            if isinstance(raw, (int, float)):
                data[f] = float(raw)
                continue
            try:
                data[f] = parse_brl(raw)
            except (ValueError, TypeError):
                data[f] = 0.0

        raw_pax = data.get("pax_count", None)
        if raw_pax in (None, ""):
            data["pax_count"] = 1
        else:
            try:
                data["pax_count"] = int(raw_pax)
            except ValueError:
                data["pax_count"] = 1

        data["discount_type"] = (data.get("discount_type") or "R$")

        # Emissão editável → atualiza created_at
        emission_raw = data.pop("emission_date", "")
        if emission_raw:
            from datetime import datetime
            try:
                dt = datetime.strptime(str(emission_raw).strip(), "%Y-%m-%d")
                po.created_at = dt.replace(
                    hour=po.created_at.hour if po.created_at else 0,
                    minute=po.created_at.minute if po.created_at else 0,
                )
            except ValueError:
                pass

        pos._apply_data(po, data)
        # Ao salvar um rascunho, promove para "aberto" (visível na listagem)
        if po.status == "rascunho":
            po.status = "aberto"
            po.opened_at = now_br()
        log_activity("po", po.id, po.company_id, "Dados salvos", current_user.id)
        if po.order_id and po.order:
            margin_service.recalculate_order(po.order)
        db.session.commit()
        flash("PO salva.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Erro ao salvar PO: {e}", "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


# ─── Ajustes financeiros ─────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/update-adjustments", methods=["POST"])
@login_required
@require_permission("po.edit")
def update_adjustments(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    d = request.form.to_dict()

    def _pf(v):
        try:
            return float(str(v or 0).replace(",", "."))
        except (TypeError, ValueError):
            return 0.0

    po.discount_type      = d.get("discount_type", "R$") or "R$"
    po.discount_value     = _pf(d.get("discount_value"))
    rate = _pf(d.get("usd_rate"))
    po.usd_rate           = rate if rate > 0 else None
    po.freight_amount     = _pf(d.get("freight_amount"))
    po.other_costs_amount = _pf(d.get("other_costs_amount"))
    po.other_costs_label  = d.get("other_costs_label", "") or ""
    log_activity("po", po.id, po.company_id, "Ajustes financeiros atualizados", current_user.id)
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    db.session.commit()
    flash("Ajustes financeiros salvos.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


# ─── Edit (redirect to unified detail page) ─────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/edit", methods=["GET", "POST"])
@login_required
@require_permission("po.edit")
def edit(po_id):
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


# ─── Transições de status ────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/open", methods=["POST"])
@login_required
@require_permission("po.edit")
def open_po(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    # Salva supplier_id se o usuário selecionou no form antes de clicar Abrir
    sid = request.form.get("supplier_id", type=int)
    if sid:
        po.supplier_id = sid
    try:
        pos.open_po(po, current_user.id)
        log_activity("po", po.id, po.company_id, "PO aberta", current_user.id)
        db.session.commit()
        flash(f"PO {po.number} aberta com sucesso.", "success")
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/send", methods=["POST"])
@login_required
@require_permission("po.edit")
def send(po_id):
    """Compat backward para links/ações antigas."""
    return open_po(po_id)


@purchase_orders_bp.route("/<int:po_id>/approve", methods=["POST"])
@login_required
@require_permission("po.edit")
def approve(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    try:
        pos.approve(po, current_user.id)
        log_activity("po", po.id, po.company_id, "Aprovada", current_user.id)
        db.session.commit()
        flash(f"PO {po.number} aprovada.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/start", methods=["POST"])
@login_required
@require_permission("po.edit")
def start_execution(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    try:
        pos.start_execution(po, current_user.id)
        log_activity("po", po.id, po.company_id, "Em execução", current_user.id)
        db.session.commit()
        flash(f"PO {po.number} em execução.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/conclude", methods=["POST"])
@login_required
@require_permission("po.close")
def conclude(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    try:
        pos.conclude(po, current_user.id)
        log_activity("po", po.id, po.company_id, "Concluída", current_user.id)
        db.session.commit()
        flash(f"PO {po.number} concluída.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/faturar", methods=["POST"])
@login_required
@require_permission("financial.manage")
def faturar(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    # Salva supplier_id se enviado pelo form (usuário selecionou mas não salvou antes)
    sid = request.form.get("supplier_id", type=int)
    if sid and not po.supplier_id:
        po.supplier_id = sid
    try:
        pos.faturar(po, current_user.id)
        log_activity("po", po.id, po.company_id, "Faturada", current_user.id)
        db.session.commit()
        flash(f"PO {po.number} faturada com sucesso.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/reopen", methods=["POST"])
@login_required
@require_permission("po.edit")
def reopen(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    try:
        pos.reabrir(po, current_user.id)
        log_activity("po", po.id, po.company_id, "PO reaberta", current_user.id)
        flash("PO reaberta com sucesso.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/cancel", methods=["POST"])
@login_required
@require_permission("po.cancel")
def cancel(po_id):
    po     = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    reason = request.form.get("reason", "")
    try:
        pos.cancel(po, current_user.id, reason)
        _void_po_financial_records(po)
        log_activity("po", po.id, po.company_id, "Cancelada", current_user.id)
        db.session.commit()
        flash(f"PO {po.number} cancelada.", "info")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


# ─── Pagamentos / Parcelas ────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/generate-payments", methods=["POST"])
@login_required
@require_permission("po.edit")
def generate_payments(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    pm = request.form.get("payment_method", "").strip()
    pt = request.form.get("payment_terms", "").strip()
    if pm:
        po.payment_method = pm
    if pt:
        po.payment_terms = pt
    supplier_id = request.form.get("supplier_id", type=int)
    if supplier_id:
        po.supplier_id = supplier_id
    db.session.flush()
    custom_total = None
    raw_custom = request.form.get("custom_amount", "").strip()
    if raw_custom:
        custom_total = parse_brl(raw_custom)
    try:
        pmts = pos.generate_payments(po, custom_total=custom_total)
    except ValueError as e:
        db.session.rollback()
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "error": str(e)}), 400
        flash(str(e), "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po_id))
    log_activity("po", po.id, po.company_id, "Parcelas geradas", current_user.id)
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        total_scheduled = sum(p.amount or 0 for p in po.payments)
        a_pagar = max(po.computed_total - total_scheduled, 0)
        return jsonify({
            "ok": True,
            "installments": [{
                "id":       p.id,
                "no":       p.installment_no,
                "due_date": p.due_date.isoformat() if p.due_date else "",
                "amount":   float(p.amount or 0),
                "notes":    p.notes or "",
            } for p in pmts],
            "a_pagar":     a_pagar,
            "total_count": len(list(po.payments)),
        })
    flash(f"{len(pmts)} parcela(s) gerada(s).", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/<int:po_id>/recalculate-payments", methods=["POST"])
@login_required
@require_permission("po.edit")
def recalculate_payments(po_id):
    """Apaga parcelas não-pagas e regera com base no total atual."""
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    if po.status in ("concluido", "cancelado"):
        flash("PO não pode ser editada no status atual.", "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po_id))
    try:
        pmts = pos.generate_payments(po)  # REGENERATE MODE
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po_id))
    log_activity("po", po.id, po.company_id, "Parcelas recalculadas", current_user.id)
    db.session.commit()
    flash(f"Parcelas recalculadas — {len(pmts)} parcela(s) gerada(s).", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/payments/<int:pid>/update", methods=["POST"])
@login_required
@require_permission("po.edit")
def update_payment(pid):
    pmt = POPayment.query.get_or_404(pid)
    po  = pmt.purchase_order
    if po.company_id != current_user.company_id:
        return jsonify({"ok": False, "error": "Não autorizado"}), 403
    pos.update_payment_inline(pmt, request.form.to_dict())
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True})
    flash("Parcela atualizada.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


@purchase_orders_bp.route("/payments/<int:pid>/delete", methods=["POST"])
@login_required
@require_permission("po.edit")
def delete_payment(pid):
    pmt = POPayment.query.get_or_404(pid)
    po  = pmt.purchase_order
    if po.company_id != current_user.company_id:
        return jsonify({"ok": False, "error": "Não autorizado"}), 403
    try:
        pos.delete_payment(pmt)
    except ValueError as e:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "error": str(e)}), 400
        flash(str(e), "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po.id))
    log_activity("po", po.id, po.company_id, "Parcela removida", current_user.id)
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        total_scheduled = sum(p.amount or 0 for p in po.payments)
        a_pagar = max(po.computed_total - total_scheduled, 0)
        return jsonify({"ok": True, "a_pagar": a_pagar, "total_count": len(list(po.payments))})
    flash("Parcela removida.", "info")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


@purchase_orders_bp.route("/payments/<int:pid>/baixa", methods=["POST"])
@login_required
@require_permission("financial.manage")
def baixa(pid):
    pmt = POPayment.query.get_or_404(pid)
    po  = pmt.purchase_order
    if po.company_id != current_user.company_id:
        flash("Não autorizado.", "warning")
        return redirect(url_for("purchase_orders.index"))
    try:
        raw         = request.form.get("paid_amount", "")
        paid_amount = float(str(raw).replace(",", ".")) if raw else (pmt.amount or 0)
        paid_date_str = request.form.get("paid_date", "")
        from datetime import date as _date_type
        paid_date = _date_type.fromisoformat(paid_date_str) if paid_date_str else None
        pos.baixa(pmt, paid_amount, current_user.id, paid_date=paid_date)
        log_activity("po", po.id, po.company_id, f"Parcela {pmt.installment_no} baixada", current_user.id)
        db.session.commit()

        # Se saldo total está zerado e PO está em status permitido, concluir
        if po.total_pending() <= 0 and po.status in ('rascunho', 'aberto', 'faturado'):
            po.status = 'concluido'
            log_activity("po", po.id, po.company_id, "PO concluída automaticamente (todas as parcelas pagas)", current_user.id)
            db.session.commit()

        flash("Pagamento registrado.", "success")
    except Exception as e:
        flash(str(e), "warning")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


@purchase_orders_bp.route("/payments/<int:pid>/estornar", methods=["POST"])
@login_required
@require_permission("po.edit")
def estornar(pid):
    """Estorna um pagamento já registrado, voltando a parcela para pendente."""
    pmt = POPayment.query.get_or_404(pid)
    po = pmt.purchase_order
    if po.company_id != current_user.company_id:
        flash("Não autorizado.", "warning")
        return redirect(url_for("purchase_orders.index"))
    if not pmt.is_paid:
        flash("Esta parcela não possui pagamento para estornar.", "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po.id))
    try:
        pmt.paid_amount = 0
        pmt.paid_at = None
        pmt.paid_by = None
        # Reverte status pago → faturado se necessário
        if po.status == "pago":
            po.status = "faturado"
            po.paid_at = None
        # Reverte FinancialRecord vinculado
        from ...models.financial import FinancialRecord
        ref = f"po_payment:{pmt.id}"
        fr = FinancialRecord.query.filter_by(company_id=po.company_id, reference=ref).filter(
            FinancialRecord.deleted_at.is_(None)
        ).first()
        if fr and fr.status == "pago":
            fr.status = "pendente"
            fr.paid_date = None
        log_activity("po", po.id, po.company_id,
                     f"Pagamento parcela {pmt.installment_no} estornado", current_user.id)
        db.session.commit()
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": True})
        flash("Pagamento estornado com sucesso.", "success")
    except Exception as e:
        db.session.rollback()
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "error": str(e)}), 500
        flash(f"Erro ao estornar: {e}", "danger")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


# ─── Items da PO ─────────────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/items/add-from-so", methods=["POST"])
@login_required
@require_permission("po.edit")
def add_items_from_so(po_id):
    """Adiciona itens de um SO aberto à PO existente (não-destrutivo).

    Só inclui itens ainda não vinculados; copia dados operacionais e
    custo como na criação da PO. Devolve 302 com flash."""
    po = (PurchaseOrder.query
          .filter_by(id=po_id, company_id=current_user.company_id, deleted_at=None)
          .first_or_404())
    if po.status not in ("rascunho", "aberto"):
        flash("Essa PO não permite inclusão de itens.", "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po.id))
    order_id = request.form.get("order_id", type=int)
    order = (Order.query
             .filter_by(id=order_id, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    if order.status in ("cancelado", "excluido", "concluido"):
        flash(f"O pedido {order.number} não está aberto para fornecer itens.", "warning")
        return redirect(url_for("purchase_orders.detail", po_id=po.id))
    item_ids = request.form.getlist("item_ids", type=int)
    created = pos.add_items_from_so(po, order, item_ids)
    if created:
        log_activity("po", po.id, po.company_id,
                     f"{len(created)} item(ns) adicionado(s) do SO {order.number}",
                     current_user.id)
        if po.order_id and po.order:
            margin_service.recalculate_order(po.order)
        db.session.commit()
        flash(f"{len(created)} item(ns) do pedido {order.number} adicionado(s) à PO.", "success")
    else:
        flash("Nenhum item novo para adicionar (já vinculados ou não selecionados).", "info")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


@purchase_orders_bp.route("/<int:po_id>/so-items/<int:order_id>")
@login_required
@require_permission("po.view")
def so_items_available(po_id, order_id):
    """Itens do SO ainda NÃO vinculados à PO — JSON p/ o modal Adicionar do SO."""
    po = (PurchaseOrder.query
          .filter_by(id=po_id, company_id=current_user.company_id, deleted_at=None)
          .first_or_404())
    order = (Order.query
             .filter_by(id=order_id, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    existing = {it.so_item_id for it in po.items if it.so_item_id}
    items = []
    for idx, it in enumerate(sorted(order.items, key=lambda x: x.sort_order or 0), start=1):
        if it.id in existing:
            continue
        items.append({
            "id": it.id,
            "no": idx,
            "description": it.op_service or it.description or "–",
            "date": it.service_date.strftime("%d/%m/%Y") if it.service_date else "",
            "time": it.service_time.strftime("%H:%M") if it.service_time else "",
            "category": it.category.name if it.category else "",
        })
    return jsonify({"ok": True, "items": items})


@purchase_orders_bp.route("/<int:po_id>/items/add", methods=["POST"])
@login_required
@require_permission("po.edit")
def add_item(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    pos.add_item(po, request.form.to_dict())
    log_activity("po", po.id, po.company_id, "Item adicionado", current_user.id)
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        items_data = [{
            "id":          i.id,
            "description": i.description or "",
            "quantity":    i.quantity,
            "unit_cost":   i.unit_cost,
            "total_cost":  i.total_cost,
            "sort_order":  i.sort_order,
        } for i in po.items]
        return jsonify({"ok": True, "items": items_data, "computed_total": po.computed_total})
    flash("Item adicionado.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))


@purchase_orders_bp.route("/items/<int:item_id>/duplicate", methods=["POST"])
@login_required
@require_permission("po.edit")
def duplicate_item(item_id):
    item = POItem.query.get_or_404(item_id)
    po = item.purchase_order
    if po.company_id != current_user.company_id:
        return jsonify({"ok": False, "error": "Não autorizado"}), 403
    if po.status in ("cancelado", "excluido"):
        return jsonify({"ok": False, "error": "PO bloqueada"}), 403
    new_item = pos.duplicate_item(item)
    return jsonify({
        "ok": True,
        "item": {
            "id": new_item.id,
            "sort_order": new_item.sort_order,
            "description": new_item.description or (new_item.service.name if new_item.service else "–"),
            "quantity": new_item.quantity,
            "unit_cost": float(new_item.unit_cost or 0),
            "total_cost": float(new_item.total_cost or 0),
        }
    })


@purchase_orders_bp.route("/<int:po_id>/items/reorder", methods=["POST"])
@login_required
@require_permission("po.edit")
def reorder_items(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    if po.status in ("cancelado", "excluido"):
        return jsonify({"ok": False, "error": "PO bloqueada"}), 403
    data = request.get_json()
    item_ids = data.get("items", [])
    if not item_ids:
        return jsonify({"ok": False, "error": "Nenhum item enviado"}), 400
    pos.reorder_items(po, item_ids)
    return jsonify({"ok": True})


@purchase_orders_bp.route("/items/<int:item_id>/update", methods=["POST"])
@login_required
@require_permission("po.edit")
def update_item(item_id):
    item = POItem.query.get_or_404(item_id)
    po   = item.purchase_order
    if po.company_id != current_user.company_id:
        return jsonify({"ok": False, "error": "Não autorizado"}), 403
    pos.update_item(item, request.form.to_dict())
    log_activity("po", po.id, po.company_id, "Item atualizado", current_user.id)
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True, "total_cost": item.total_cost, "computed_total": po.computed_total})
    flash("Item atualizado.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


@purchase_orders_bp.route("/items/<int:item_id>/update-operational", methods=["POST"])
@login_required
@require_permission("po.edit")
def update_item_operational(item_id):
    item = POItem.query.get_or_404(item_id)
    po   = item.purchase_order
    if po.company_id != current_user.company_id:
        return jsonify({"ok": False, "error": "Não autorizado"}), 403
    apply_all = request.form.get("apply_to_all") in ("1", "true", "on")
    data = request.form.to_dict()

    # Upload da imagem da placa
    _img_file = request.files.get("placa_imagem_file")
    if _img_file and _img_file.filename:
        import uuid, os as _os
        from flask import current_app
        ext = _os.path.splitext(_img_file.filename)[1].lower()
        if ext in ('.png', '.jpg', '.jpeg'):
            fname = f"placa_{uuid.uuid4().hex[:8]}{ext}"
            up_dir = current_app.config["UPLOAD_FOLDER"]
            _os.makedirs(up_dir, exist_ok=True)
            dest = _os.path.join(up_dir, fname)
            _img_file.save(dest)
            data["placa_imagem"] = f"/uploads/{fname}"

    pos.update_item_operational(item, data, apply_to_all=apply_all)
    log_activity(
        "po", po.id, po.company_id,
        "Dados operacionais do item atualizados (todos)" if apply_all
        else f"Dados operacionais do item #{item.sort_order + 1 if item.sort_order is not None else item.id} atualizados",
        current_user.id,
    )
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True})
    flash("Dados operacionais salvos.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


@purchase_orders_bp.route("/items/<int:item_id>/delete", methods=["POST"])
@login_required
@require_permission("po.edit")
def delete_item(item_id):
    item = POItem.query.get_or_404(item_id)
    po   = item.purchase_order
    if po.company_id != current_user.company_id:
        return jsonify({"ok": False, "error": "Não autorizado"}), 403
    pos.delete_item(item)
    log_activity("po", po.id, po.company_id, "Item removido", current_user.id)
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True, "computed_total": po.computed_total})
    flash("Item removido.", "info")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


# ─── Deletar PO ─────────────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/delete", methods=["POST"])
@login_required
@require_permission("po.delete")
def delete(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).filter(
        PurchaseOrder.status != "excluido"
    ).first_or_404()
    po.status = "excluido"
    _void_po_financial_records(po)
    # Recalcula margem do SO vinculado, se houver
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    log_activity("po", po.id, po.company_id, "Excluída", current_user.id)
    db.session.commit()
    flash(f"PO {po.number} excluída.", "info")
    return redirect(url_for("purchase_orders.index"))


# ─── Observações ─────────────────────────────────────────────────────────────

@purchase_orders_bp.route("/<int:po_id>/update-obs", methods=["POST"])
@login_required
@require_permission("po.edit")
def update_obs(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id, company_id=current_user.company_id).first_or_404()
    po.notes = request.form.get("notes", "").strip()
    log_activity("po", po.id, po.company_id, "Observações atualizadas", current_user.id)
    db.session.commit()
    flash("Observações salvas.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po_id))
