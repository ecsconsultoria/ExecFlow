"""blueprints/orders/routes.py — Rotas do módulo Pedidos (Orders)."""
from datetime import datetime

from flask import current_app, make_response, render_template, request, redirect, url_for, flash, abort, send_file, jsonify
from flask_login import login_required, current_user
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload, joinedload, selectinload

from . import orders_bp
from ...models.order          import Order, OrderItem, OrderPayment, ORDER_STATUSES
from ...models.quote          import Quote
from ...models.service_order  import ServiceOrder
from ...models.purchase_order import PurchaseOrder
from ...models.service        import Service
from ...models.vehicle        import VehicleCategory
from ...models.company        import Company
from ...extensions            import db, csrf
from ...services              import order_service
from ...services              import service_order_service as sos
from ...services              import purchase_order_service as pos
from ...utils                 import now_br
from ...utils.export          import csv_response
from ...utils.helpers         import parse_brl
from ...utils.audit           import log_activity
from ...utils.decorators      import require_permission


def _void_order_financial_records(order):
    """Soft-delete todos os FinancialRecords vinculados às parcelas do SO."""
    from ...services.financial_service import void_payment_financial_records
    void_payment_financial_records(order.payments, "order_payment")


def _void_linked_po_financial_records(order):
    """Soft-delete FinancialRecords das parcelas de todas as POs vinculadas ao SO."""
    from ...services.financial_service import void_payment_financial_records
    for po in order.purchase_orders:
        void_payment_financial_records(po.payments, "po_payment")


# ─────────────────────────────────────────────────────────────────────────────
# Lista
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/")
@login_required
@require_permission("so.view")
def index():
    status = request.args.get("status", "")
    q      = request.args.get("q", "")
    # Order declares 6 users (creator/opener/invoicer/closer/canceller/reopener)
    # plus quote as lazy="joined". Cascaded with Quote's joineds this generates
    # 10+ JOINs per row. Neutralize defaults and eager-load only `quote` (used
    # in template), with its own joineds disabled.
    query  = (Order.query
              .options(
                  lazyload('*'),
                  joinedload(Order.quote).lazyload('*'),
                  selectinload(Order.payments),
              )
              .filter_by(company_id=current_user.company_id, deleted_at=None))
    if status:
        if "," in status:
            query = query.filter(Order.status.in_([s.strip() for s in status.split(",") if s.strip()]))
        elif status == "aberto_faturado":
            query = query.filter(Order.status.in_(["aberto", "faturado"]))
        else:
            query = query.filter_by(status=status)
    else:
        query = query.filter(Order.status != "excluido")
    if q:
        query = query.filter(
            Order.client_name.ilike(f"%{q}%") | Order.number.ilike(f"%{q}%")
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
        query = query.filter(Order.created_at >= d_from)
    if d_to:
        query = query.filter(Order.created_at < d_to + _td(days=1))

    # Lista completa, sem paginação — todos os pedidos aparecem
    all_filtered = query.order_by(Order.created_at.desc()).all()
    orders = all_filtered
    # Mapa de POs vinculadas por pedido (coluna Nº PO da listagem)
    from ...models.purchase_order import PurchaseOrder as _PO
    from ...models.supplier import Supplier as _Sup
    po_map = {}
    if all_filtered:
        _oids = [o.id for o in all_filtered]
        _po_rows = (db.session.query(_PO.id, _PO.order_id, _PO.number, _Sup.name)
                    .outerjoin(_Sup, _PO.supplier_id == _Sup.id)
                    .filter(_PO.order_id.in_(_oids),
                            _PO.deleted_at.is_(None),
                            _PO.status != "excluido")
                    .order_by(_PO.id).all())
        for _pid, _oid, _num, _sname in _po_rows:
            po_map.setdefault(_oid, []).append((_pid, _num, _sname or ""))
    total_filtered         = sum(o.computed_total or 0 for o in all_filtered)
    total_paid_filtered    = sum(o.total_paid() or 0 for o in all_filtered)
    total_pending_filtered = sum(o.total_pending() or 0 for o in all_filtered)

    resp = make_response(render_template(
        "orders/index.html", orders=orders,
        status=status, q=q, date_from=date_from, date_to=date_to, po_map=po_map,
        ORDER_STATUSES=ORDER_STATUSES,
        total_filtered=total_filtered,
        total_paid_filtered=total_paid_filtered,
        total_pending_filtered=total_pending_filtered,
    ))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@orders_bp.route("/bulk-faturar", methods=["POST"])
@login_required
def bulk_faturar():
    try:
        if not current_user.has_permission("so.invoice"):
            return jsonify({"ok": False, "error": "Permissão negada"}), 403
        data = request.get_json(force=True, silent=True) or {}
        ids = data.get("ids", [])
        if not ids:
            return jsonify({"ok": False, "error": "Nenhum pedido selecionado"}), 400
        results = {"ok": True, "faturados": 0, "falhas": 0, "erros": []}
        for oid in ids:
            try:
                order = Order.query.filter_by(id=int(oid), company_id=current_user.company_id, deleted_at=None).first()
                if not order:
                    results["falhas"] += 1
                    results["erros"].append(f"Pedido {oid} não encontrado")
                    continue
                if order.status != "aberto":
                    results["falhas"] += 1
                    results["erros"].append(f"{order.number} não está aberto (status: {order.status_label})")
                    continue
                if not order.emission_date:
                    order.emission_date = now_br().date()
                if not list(order.payments):
                    results["falhas"] += 1
                    results["erros"].append(f"{order.number} sem parcelas geradas")
                    continue
                order_service.faturar(order, {}, current_user.id)
                log_activity("order", order.id, order.company_id, "Faturado (bulk)", current_user.id)
                results["faturados"] += 1
            except Exception as e:
                results["falhas"] += 1
                results["erros"].append(f"Erro no pedido {oid}: {str(e)}")
        db.session.commit()
        return jsonify(results)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


csrf.exempt(bulk_faturar)


@orders_bp.route("/bulk-concluir", methods=["POST"])
@login_required
def bulk_concluir():
    """Conclui vários pedidos faturados simultaneamente.

    Dá baixa nas parcelas pendentes assumindo a data do dia como data de
    pagamento e conclui o pedido (faturado → concluído).
    """
    try:
        if not current_user.has_permission("financial.manage"):
            return jsonify({"ok": False, "error": "Permissão negada"}), 403
        data = request.get_json(force=True, silent=True) or {}
        ids = data.get("ids", [])
        if not ids:
            return jsonify({"ok": False, "error": "Nenhum pedido selecionado"}), 400
        today = now_br().date()
        results = {"ok": True, "concluidos": 0, "falhas": 0, "erros": []}
        for oid in ids:
            try:
                order = Order.query.filter_by(id=int(oid), company_id=current_user.company_id, deleted_at=None).first()
                if not order:
                    results["falhas"] += 1
                    results["erros"].append(f"Pedido {oid} não encontrado")
                    continue
                if order.status != "faturado":
                    results["falhas"] += 1
                    results["erros"].append(f"{order.number} não está faturado (status: {order.status_label})")
                    continue
                payments = list(order.payments)
                if not payments:
                    results["falhas"] += 1
                    results["erros"].append(f"{order.number} sem parcelas geradas")
                    continue
                # Baixa das parcelas pendentes com a data do dia
                for pmt in payments:
                    if not pmt.is_paid:
                        order_service.baixa(pmt, pmt.balance, current_user.id, paid_date=today)
                # A baixa auto-conclui quando tudo está pago; senão fecha explicitamente
                if order.status == "faturado":
                    order_service.fechar(order, current_user.id)
                elif order.closed_by is None:
                    order.closed_by = current_user.id
                log_activity("order", order.id, order.company_id, "Concluído (bulk)", current_user.id)
                results["concluidos"] += 1
            except Exception as e:
                results["falhas"] += 1
                results["erros"].append(f"Erro no pedido {oid}: {str(e)}")
        db.session.commit()
        return jsonify(results)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


csrf.exempt(bulk_concluir)


@orders_bp.route("/export")
@login_required
@require_permission("so.view")
def export_csv():
    """Exporta lista de Sales Orders como CSV (Excel)."""
    status = request.args.get("status", "")
    q      = request.args.get("q", "")
    query  = (Order.query
              .options(
                  lazyload('*'),
                  joinedload(Order.quote).lazyload('*'),
              )
              .filter_by(company_id=current_user.company_id, deleted_at=None))
    if status:
        if "," in status:
            query = query.filter(Order.status.in_([s.strip() for s in status.split(",") if s.strip()]))
        elif status == "aberto_faturado":
            query = query.filter(Order.status.in_(["aberto", "faturado"]))
        else:
            query = query.filter_by(status=status)
    else:
        query = query.filter(Order.status != "excluido")
    if q:
        query = query.filter(
            Order.client_name.ilike(f"%{q}%") | Order.number.ilike(f"%{q}%")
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
        query = query.filter(Order.created_at >= d_from)
    if d_to:
        query = query.filter(Order.created_at < d_to + _td(days=1))
    orders = query.order_by(Order.created_at.desc()).all()

    from datetime import date as _date
    headers = ["Nº SO", "Nº RFQ", "Cliente", "Data", "Total", "Status"]
    rows = []
    for o in orders:
        total = o.computed_total if o.computed_total else 0
        rows.append([
            o.number,
            o.quote.number if o.quote else "–",
            o.client_name or "–",
            o.created_at.strftime("%d/%m/%Y") if o.created_at else "–",
            f"R$ {total:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            o.status_label,
        ])
    filename = f"sales_orders_{_date.today().isoformat()}.csv"
    return csv_response(filename, headers, rows)


# ─────────────────────────────────────────────────────────────────────────────
# Criação Manual (sem orçamento)
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/new", methods=["GET"])
@login_required
@require_permission("so.create")
def new():
    """Cria um Pedido em branco e redireciona para o detalhe para preenchimento."""
    order = order_service.create_manual(current_user.company_id, current_user.id)
    log_activity("order", order.id, order.company_id, "Criado manualmente", current_user.id)
    db.session.commit()
    flash(f"Pedido {order.number} criado. Preencha os dados abaixo.", "info")
    return redirect(url_for("orders.detail", oid=order.id))


# ─────────────────────────────────────────────────────────────────────────────
# Criação a partir de Orçamento
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/create/<int:qid>", methods=["POST"])
@login_required
@require_permission("so.create")
def create(qid):
    """Cria Pedido a partir de um Orçamento aprovado."""
    quote = Quote.query.filter_by(
        id=qid, company_id=current_user.company_id, deleted_at=None
    ).first_or_404()

    if quote.status not in ("aprovado", "pago"):
        flash("Orçamento precisa estar aprovado para criar Pedido.", "warning")
        return redirect(url_for("quotes.detail", qid=qid))

    # Evita duplicatas (ignora SOs cancelados ou excluídos)
    existing = Order.query.filter_by(quote_id=qid).filter(
        Order.status.notin_(["cancelado", "excluido"])
    ).first()
    if existing:
        flash(f"Pedido {existing.number} já existe para este orçamento.", "info")
        return redirect(url_for("orders.detail", oid=existing.id))

    order = order_service.create_from_quote(quote, current_user.id)
    log_activity("order", order.id, order.company_id, f"Criado a partir do Orçamento {quote.number}", current_user.id)
    db.session.commit()
    flash(f"Pedido {order.number} criado com sucesso.", "success")
    return redirect(url_for("orders.detail", oid=order.id))


# ─────────────────────────────────────────────────────────────────────────────
# Detalhe
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>")
@login_required
@require_permission("so.view")
def detail(oid):
    # Neutraliza os varios lazy="joined" do Order (6 users + quote cascateado).
    # Sem isso, um unico SELECT vira 15+ JOINs e estoura memoria no Render 512MB.
    order = (Order.query
             .options(lazyload('*'), joinedload(Order.quote).lazyload('*'))
             .filter_by(id=oid, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())

    # OS vinculadas via quote_id (dispatch center)
    linked_os = []
    if order.quote_id:
        linked_os = (
            ServiceOrder.query
            .options(lazyload('*'))
            .filter_by(quote_id=order.quote_id)
            .filter(ServiceOrder.deleted_at.is_(None))
            .order_by(ServiceOrder.id.desc())
            .all()
        )

    # POs vinculadas via order_id
    linked_po = (
        PurchaseOrder.query
        .options(lazyload('*'))
        .filter_by(order_id=order.id)
        .filter(PurchaseOrder.deleted_at.is_(None))
        .order_by(PurchaseOrder.id.desc())
        .all()
    )

    # Nome do vendedor (criador do pedido)
    seller_name = "–"
    if order.created_by:
        try:
            from ...models.user import User
            u = User.query.get(order.created_by)
            seller_name = u.name if u else "–"
        except Exception:
            pass

    from sqlalchemy import or_
    from ...models.audit import AuditLog
    from ...models.client import Client
    services   = Service.query.filter(
        or_(Service.company_id == current_user.company_id, Service.company_id.is_(None))
    ).filter_by(is_active=True).order_by(Service.name).all()
    categories = VehicleCategory.query.filter_by(is_active=True).order_by(VehicleCategory.name).all()
    company    = Company.query.get(order.company_id)
    audit_logs = AuditLog.query.filter_by(entity="order", entity_id=order.id).order_by(AuditLog.created_at.asc()).all()

    # Etapa 11B: timeline de baixas SOMENTE LEITURA (audit_logs) para exibição
    from ...services.payment_history_service import build_baixa_history
    payments_by_no = {p.installment_no: p for p in order.payments}
    baixa_history = build_baixa_history(audit_logs, payments_by_no)
    clients    = Client.query.filter_by(company_id=current_user.company_id, deleted_at=None).order_by(Client.name).all()

    # Motoristas do cadastro p/ preenchimento rápido nos dados operacionais
    from ...models.driver import Driver
    drivers = (Driver.query
               .filter_by(company_id=current_user.company_id, is_active=True, deleted_at=None)
               .order_by(Driver.name).all())
    import json as _json_drv
    drivers_json = _json_drv.dumps([[d.name, d.phone or ""] for d in drivers])
    # Veículos do cadastro p/ preenchimento rápido (nome + placa)
    from ...models.vehicle import Vehicle
    vehicles = (Vehicle.query
                .filter_by(company_id=current_user.company_id, is_active=True, deleted_at=None)
                .order_by(Vehicle.name).all())
    vehicles_json = _json_drv.dumps([[(v.name or v.model or v.plate or ""), v.plate or ""] for v in vehicles])

    # Serviços inclusos (PDF) — opções da tela com estado atual do pedido
    import json as _json
    from ...models.quote import DEFAULT_INCLUSIONS
    _inc_raw = order.inclusions_json
    _inc_sel = []
    if _inc_raw:
        try:
            _inc_sel = _json.loads(_inc_raw)
        except (TypeError, ValueError):
            _inc_sel = []
    _sel_pt = {i.get("text_pt") for i in _inc_sel if isinstance(i, dict)}
    inclusion_options = [
        {"text_pt": d["text_pt"], "text_en": d["text_en"],
         "checked": (d["text_pt"] in _sel_pt) or (not _inc_raw and d.get("group") == "incluso")}
        for d in DEFAULT_INCLUSIONS if d.get("group") == "incluso"
    ]
    include_cancel_policy = (order.include_cancel_policy
                             if order.include_cancel_policy is not None else True)

    # Links públicos: agenda do SO (sem preços, com dados operacionais) e,
    # quando o SO tem RFQ, o link do orçamento já existente
    from ...services.so_agenda import so_token
    from ...utils import make_portal_token
    agenda_url = (request.host_url.rstrip("/")
                  + url_for("public_so.agenda", order_id=order.id, token=so_token(order.id)))
    # Link curto (base36 minúscula do id) no domínio do check-in — copiado pelo botão "Copiar agenda"
    from ...services.short_link import encode_lower as _short_encode
    _short_base = current_app.config.get("SHORT_BASE_URL",
                                         "https://checkin.executivecarsp.com").rstrip("/")
    agenda_short_url = f"{_short_base}/l/s/{_short_encode(order.id)}"
    # Links bonitos do portal (token curto): PDF e agenda do SO.
    # Vazio = host da requisição (dev/local); produção usa PORTAL_BASE_URL.
    _portal = (current_app.config.get("PORTAL_BASE_URL", "") or "").strip().rstrip("/")
    if not _portal:
        _portal = request.host_url.rstrip("/")
    from ...utils import make_doc_short_token
    _short_so = make_doc_short_token("so", order.id, current_app.config["SECRET_KEY"])
    agenda_public_url = f"{_portal}/so/schedule/{order.number}/{_short_so}"
    # Base curta legada (base36) — links antigos continuam funcionando
    agenda_short_public = f"{_portal}/l/s/{_short_encode(order.id)}"
    pdf_public_base = f"{_portal}/so/{order.number}/{_short_so}"
    # POs vinculadas abertas — para o botão "Adicionar item à PO" (por item)
    from ...models.purchase_order import PurchaseOrder as _PO
    linked_pos = (_PO.query
                  .filter_by(order_id=order.id, deleted_at=None)
                  .filter(_PO.status.in_(("rascunho", "aberto")))
                  .order_by(_PO.id.desc()).all())

    resp = make_response(render_template(
        "orders/detail.html",
        order=order,
        linked_os=linked_os,
        linked_po=linked_po,
        seller_name=seller_name,
        ORDER_STATUSES=ORDER_STATUSES,
        services=services,
        categories=categories,
        company=company,
        audit_logs=audit_logs,
        baixa_history=baixa_history,
        clients=clients,
        inclusion_options=inclusion_options,
        drivers=drivers,
        drivers_json=drivers_json,
        vehicles=vehicles,
        vehicles_json=vehicles_json,
        include_cancel_policy=include_cancel_policy,
        agenda_url=agenda_url,
        agenda_short_url=agenda_short_url,
        agenda_public_url=agenda_public_url,
        agenda_short_public=agenda_short_public,
        pdf_public_base=pdf_public_base,
        linked_pos=linked_pos,
    ))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ─────────────────────────────────────────────────────────────────────────────
# Transições de status
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/duplicate", methods=["POST"])
@login_required
@require_permission("so.create")
def duplicate(oid):
    order = _get_order(oid)
    new_order = order_service.duplicate_order(order, current_user.id)
    log_activity("order", new_order.id, new_order.company_id,
                 f"Duplicado a partir de {order.number}", current_user.id)
    flash(f"SO duplicado: {new_order.number}", "success")
    return redirect(url_for("orders.detail", oid=new_order.id))


@orders_bp.route("/<int:oid>/open", methods=["POST"])
@login_required
@require_permission("so.edit")
def open_order(oid):
    order = _get_order(oid)
    bt = request.form.get("billing_type", "").strip()
    if bt and bt in ("recibo", "nf", "cartao", "nf_cartao"):
        order.billing_type = bt
    cid = request.form.get("client_id", type=int)
    if cid:
        from ...models.client import Client
        c = Client.query.filter_by(id=cid, company_id=current_user.company_id, deleted_at=None).first()
        if c:
            order.client_id    = c.id
            order.client_name  = c.name
            order.contact_name = c.contact or ""
            order.email        = c.email or ""
            order.phone        = c.phone or ""
            order.celular      = c.whatsapp or c.phone or ""
    try:
        order_service.open_order(order, current_user.id)
        log_activity("order", order.id, order.company_id, "Aberto", current_user.id)
        db.session.commit()
        flash("Pedido aberto.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/faturar", methods=["POST"])
@login_required
@require_permission("so.invoice")
def faturar(oid):
    order = _get_order(oid)
    try:
        order_service.faturar(order, request.form.to_dict(), current_user.id)
        log_activity("order", order.id, order.company_id, "Faturado", current_user.id)
        db.session.commit()
        flash("Pedido faturado.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/fechar", methods=["POST"])
@login_required
@require_permission("so.close")
def fechar(oid):
    order = _get_order(oid)
    try:
        order_service.fechar(order, current_user.id)
        log_activity("order", order.id, order.company_id, "Conclu\u00eddo", current_user.id)
        db.session.commit()
        flash("Pedido conclu\u00eddo.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/cancel", methods=["POST"])
@login_required
@require_permission("so.cancel")
def cancel(oid):
    order = _get_order(oid)
    reason = request.form.get("reason", "")
    try:
        order_service.cancel(order, reason, current_user.id)
        _void_order_financial_records(order)
        # Void FRs das POs cascade-canceladas (o service só marca status, não soft-deleta)
        _void_linked_po_financial_records(order)
        log_activity("order", order.id, order.company_id, "Cancelado", current_user.id)
        db.session.commit()
        flash("Pedido cancelado.", "info")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/reabrir", methods=["POST"])
@login_required
@require_permission("so.reopen")
def reabrir(oid):
    order = _get_order(oid)
    try:
        order_service.reabrir(order, current_user.id)
        log_activity("order", order.id, order.company_id, "Reaberto", current_user.id)
        db.session.commit()
        flash("Pedido reaberto para edição.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=oid))


# ─────────────────────────────────────────────────────────────────────────────
# Pagamentos / Parcelas
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/generate-payments", methods=["POST"])
@login_required
@require_permission("so.edit")
def generate_payments(oid):
    order = _get_order(oid)
    if order.status in ("concluido", "cancelado"):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'ok': False, 'error': 'Pedido bloqueado'}), 403
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    # Atualiza forma/prazo antes de gerar parcelas
    pm = request.form.get("payment_method", "").strip()
    pt = request.form.get("payment_terms", "").strip()
    if pm:
        order.payment_method = pm
    if pt:
        order.payment_terms = pt
    # Preserva campos de data/hora do cabeçalho enviados junto ao form de pagamentos
    header_fields = ("emission_date", "delivery_date", "delivery_time")
    if any(request.form.get(f) for f in header_fields):
        hdata = request.form.to_dict()
        d_date = hdata.pop("delivery_date", "").strip()
        d_time = hdata.pop("delivery_time", "").strip()
        if d_date:
            hdata["delivery_datetime"] = f"{d_date}T{d_time or '00:00'}"
        else:
            hdata.pop("delivery_datetime", None)
        order_service.update_header(order, hdata)
    # Custom total override (campo VALOR)
    custom_total = None
    raw_custom = request.form.get("custom_amount", "").strip()
    if raw_custom:
        custom_total = parse_brl(raw_custom)
    try:
        pmts = order_service.generate_payments(order, custom_total=custom_total)
    except ValueError as e:
        db.session.rollback()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'ok': False, 'error': str(e)}), 400
        flash(str(e), "warning")
        return redirect(url_for("orders.detail", oid=oid))
    log_activity("order", order.id, order.company_id, "Parcelas geradas", current_user.id)
    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        total_scheduled = sum(p.amount or 0 for p in order.payments)
        paid_total = order.total_paid()
        a_pagar = max(float(order.total_pending()), 0.0) if paid_total > 0 else max(order.computed_total - total_scheduled, 0)
        return jsonify({
            'ok': True,
            'installments': [{
                'id':       p.id,
                'no':       p.installment_no,
                'due_date': p.due_date.isoformat() if p.due_date else '',
                'amount':   float(p.amount or 0),
                'notes':    p.notes or '',
            } for p in pmts],
            'a_pagar':     a_pagar,
            'total_count': len(order.payments),
        })
    flash(f"{len(pmts)} parcela(s) gerada(s).", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/recalculate-payments", methods=["POST"])
@login_required
@require_permission("so.edit")
def recalculate_payments(oid):
    """Apaga parcelas não-pagas e regera com base no total atual.

    Regra 11/2026: se um novo valor for informado (campo Valor), as parcelas
    não-pagas são apagadas e recriadas com ESSE valor (uma parcela).
    """
    order = _get_order(oid)
    if order.status in ("concluido", "cancelado"):
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    raw_custom = request.form.get("custom_amount", "").strip()
    custom_total = parse_brl(raw_custom) if raw_custom else None
    try:
        if custom_total is not None:
            # novo valor informado: remove as não-pagas e cria uma parcela com ele
            unpaid = [p for p in order.payments if not p.is_paid]
            for p in unpaid:
                db.session.delete(p)
            db.session.flush()
            pmts = order_service.generate_payments(order, custom_total=custom_total)
        else:
            pmts = order_service.generate_payments(order)  # REGENERATE MODE
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "warning")
        return redirect(url_for("orders.detail", oid=oid))
    log_activity("order", order.id, order.company_id, "Parcelas recalculadas", current_user.id)
    db.session.commit()
    flash(f"Parcelas recalculadas — {len(pmts)} parcela(s) gerada(s).", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/payments/add", methods=["POST"])
@login_required
@require_permission("so.edit")
def add_payment(oid):
    order = _get_order(oid)
    try:
        order_service.add_payment(order, request.form.to_dict())
        log_activity("order", order.id, order.company_id, "Parcela adicionada", current_user.id)
        db.session.commit()
        flash("Parcela adicionada.", "success")
    except Exception as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/items/<int:iid>/duplicate", methods=["POST"])
@login_required
@require_permission("so.edit")
def duplicate_item(iid):
    item = OrderItem.query.get_or_404(iid)
    order = item.order
    _check_company(order)
    if order.status in ("cancelado", "excluido"):
        return jsonify({"ok": False, "error": "Pedido bloqueado"}), 403
    new_item = order_service.duplicate_item(item)
    return jsonify({
        "ok": True,
        "item": {
            "id": new_item.id,
            "sort_order": new_item.sort_order,
            "description": new_item.description or (new_item.service.name if new_item.service else "–"),
            "quantity": new_item.quantity,
            "unit_price": float(new_item.unit_price or 0),
            "total_price": float(new_item.total_price or 0),
        }
    })


@orders_bp.route("/<int:oid>/items/reorder", methods=["POST"])
@login_required
@require_permission("so.edit")
def reorder_order_items(oid):
    order = _get_order(oid)
    if order.status in ("cancelado", "excluido"):
        return jsonify({"ok": False, "error": "Pedido bloqueado"}), 403
    data = request.get_json()
    item_ids = data.get("items", [])
    if not item_ids:
        return jsonify({"ok": False, "error": "Nenhum item enviado"}), 400
    order_service.reorder_items(order, item_ids)
    return jsonify({"ok": True})


@orders_bp.route("/payments/<int:pid>/delete", methods=["POST"])
@login_required
@require_permission("so.edit")
def delete_payment(pid):
    pmt   = OrderPayment.query.get_or_404(pid)
    order = pmt.order
    _check_company(order)
    if order.status in ("concluido", "faturado", "cancelado"):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'ok': False, 'error': 'Pedido bloqueado'}), 403
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    try:
        order_service.delete_payment(pmt)
    except ValueError as e:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'ok': False, 'error': str(e)}), 400
        flash(str(e), "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    log_activity("order", order.id, order.company_id, "Parcela removida", current_user.id)
    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        total_scheduled = sum(p.amount or 0 for p in order.payments)
        paid_total = order.total_paid()
        a_pagar = max(float(order.total_pending()), 0.0) if paid_total > 0 else max(order.computed_total - total_scheduled, 0)
        return jsonify({'ok': True, 'a_pagar': a_pagar, 'total_count': len(order.payments)})
    flash("Parcela removida.", "info")
    return redirect(url_for("orders.detail", oid=order.id))


@orders_bp.route("/payments/<int:pid>/baixa", methods=["POST"])
@login_required
@require_permission("financial.manage")
def baixa(pid):
    pmt   = OrderPayment.query.get_or_404(pid)
    order = pmt.order
    _check_company(order)
    if order.status == "cancelado":
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    try:
        raw         = request.form.get("paid_amount", "")
        # Etapa 10D: sem valor informado, recebe o SALDO restante (nunca o total);
        # valor informado é SOMADO ao já recebido (baixa incremental no service).
        paid_amount = float(str(raw).replace(",", ".")) if raw else pmt.balance
        paid_date_str = request.form.get("paid_date", "")
        from datetime import date as _date_type
        paid_date = _date_type.fromisoformat(paid_date_str) if paid_date_str else None
        order_service.baixa(pmt, paid_amount, current_user.id, paid_date=paid_date)
        log_activity("order", order.id, order.company_id,
                     f"Parcela {pmt.installment_no} baixada R$ {paid_amount:.2f}", current_user.id)
        db.session.commit()

        # Regra 10/2026: baixa NÃO conclui — a conclusão (se couber) já foi
        # decidida em order_service.baixa via _should_complete
        if order.status == "concluido" and order.closed_at:
            log_activity("order", order.id, order.company_id,
                         "SO concluído (regra: datas/agenda)", current_user.id)

        flash("Pagamento registrado.", "success")
    except Exception as e:
        flash(str(e), "warning")
    return redirect(url_for("orders.detail", oid=order.id))


@orders_bp.route("/payments/<int:pid>/estornar", methods=["POST"])
@login_required
@require_permission("so.edit")
def estornar(pid):
    """Estorna um pagamento já registrado, voltando a parcela para pendente."""
    pmt = OrderPayment.query.get_or_404(pid)
    order = pmt.order
    if order.company_id != current_user.company_id:
        flash("Não autorizado.", "warning")
        return redirect(url_for("orders.index"))
    if not pmt.is_paid:
        flash("Esta parcela não possui pagamento para estornar.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    try:
        pmt.paid_amount = 0
        pmt.paid_at = None
        pmt.paid_by = None
        # Reverte status concluido → faturado se necessário
        if order.status == "concluido":
            order.status = "faturado"
            order.closed_at = None
            order.closed_by = None
        # Reverte FinancialRecord vinculado
        from ...models.financial import FinancialRecord
        ref = f"order_payment:{pmt.id}"
        fr = FinancialRecord.query.filter_by(company_id=order.company_id, reference=ref).filter(
            FinancialRecord.deleted_at.is_(None)
        ).first()
        if fr and fr.status == "pago":
            fr.status = "pendente"
            fr.paid_date = None
        log_activity("order", order.id, order.company_id,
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
    return redirect(url_for("orders.detail", oid=order.id))


# ─────────────────────────────────────────────────────────────────────────────
# Atualização de campos (cabeçalho / ajustes / parcela inline)
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/update-header", methods=["POST"])
@login_required
@require_permission("so.edit")
def update_header(oid):
    order = _get_order(oid)
    data = request.form.to_dict()
    # Combine delivery_date + delivery_time into delivery_datetime
    d_date = data.pop("delivery_date", "").strip()
    d_time = data.pop("delivery_time", "").strip()
    if d_date:
        data["delivery_datetime"] = f"{d_date}T{d_time or '00:00'}"
    order_service.update_header(order, data)
    # Descontos por item (inputs inline da tabela)
    order_service.update_item_discounts(order, data)
    log_activity("order", order.id, order.company_id, "Cabeçalho atualizado", current_user.id)
    db.session.commit()
    flash("Cabeçalho atualizado.", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/update-adjustments", methods=["POST"])
@login_required
@require_permission("so.edit")
def update_adjustments(oid):
    order = _get_order(oid)
    order_service.update_adjustments(order, request.form.to_dict())
    log_activity("order", order.id, order.company_id, "Ajustes financeiros atualizados", current_user.id)
    db.session.commit()
    flash("Ajustes financeiros salvos.", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/<int:oid>/save-all", methods=["POST"])
@login_required
@require_permission("so.edit")
def save_all(oid):
    """Salva cabeçalho + ajustes. Se action='faturar', também fatura o pedido."""
    order  = _get_order(oid)
    if order.status in ("concluido", "faturado", "cancelado"):
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    data   = request.form.to_dict()
    # checkboxes de serviços inclusos (múltiplos valores — getlist antes do to_dict os perder)
    data["_inclusions"] = request.form.getlist("inclusions")
    # checkbox desmarcado não vem no POST — chave sempre presente p/ salvar False
    data["include_cancel_policy"] = request.form.get("include_cancel_policy", "")
    # Combine delivery_date + delivery_time
    d_date = data.pop("delivery_date", "").strip()
    d_time = data.pop("delivery_time", "").strip()
    if d_date:
        data["delivery_datetime"] = f"{d_date}T{d_time or '00:00'}"
    else:
        data.pop("delivery_datetime", None)
    order_service.update_header(order, data)
    # Descontos por item (inputs inline da tabela)
    order_service.update_item_discounts(order, data)
    # client_id (seleção de cliente cadastrado)
    cid_str = data.get("client_id", "").strip()
    if cid_str:
        try:
            from ...models.client import Client
            c = Client.query.filter_by(id=int(cid_str), company_id=current_user.company_id, deleted_at=None).first()
            if c:
                order.client_id    = c.id
                order.client_name  = c.name
                order.contact_name = c.contact or ""
                order.email        = c.email or ""
                order.phone        = c.phone or ""
                order.celular      = c.whatsapp or c.phone or ""
        except (ValueError, TypeError):
            pass
    # Contact fields (manual override via form)
    for field in ("client_name", "email", "phone", "celular"):
        if field in data and data[field]:
            setattr(order, field, data[field])
    db.session.commit()
    # Adjustments
    order_service.update_adjustments(order, data)
    # Action
    action = data.get("action", "save")
    if action == "faturar":
        if not order.emission_date:
            flash("Preencha a Data de Emissão antes de faturar.", "warning")
            return redirect(url_for("orders.detail", oid=oid))
        if not list(order.payments):
            flash("Gere as contas a receber antes de faturar.", "warning")
            return redirect(url_for("orders.detail", oid=oid))
        try:
            order_service.faturar(order, data, current_user.id)
            log_activity("order", order.id, order.company_id, "Faturado", current_user.id)
            db.session.commit()
            flash("Pedido salvo e faturado com sucesso.", "success")
        except ValueError as e:
            flash(str(e), "warning")
    else:
        log_activity("order", order.id, order.company_id, "Dados salvos", current_user.id)
        db.session.commit()
        flash("Pedido salvo.", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/payments/<int:pid>/update", methods=["POST"])
@login_required
@require_permission("so.edit")
def update_payment(pid):
    pmt   = OrderPayment.query.get_or_404(pid)
    order = pmt.order
    _check_company(order)
    if order.status == "cancelado":
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'ok': False, 'error': 'Pedido bloqueado'}), 403
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    order_service.update_payment_inline(pmt, request.form.to_dict())
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'ok': True})
    flash("Parcela atualizada.", "success")
    return redirect(url_for("orders.detail", oid=order.id))


# ─────────────────────────────────────────────────────────────────────────────
# PDF
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/pdf/<lang>")
@login_required
@require_permission("so.view")
def pdf(oid, lang):
    import gc
    from ...services.order_pdf import generate_order_pdf
    order = (Order.query
             .options(
                 lazyload('*'),
                 selectinload(Order.items),
                 selectinload(Order.payments),
             )
             .populate_existing()
             .filter_by(id=oid, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    lang  = lang if lang in ("pt", "en") else "pt"
    # selectinload já garante dados frescos; refresh() quebraria o eager load
    import logging
    logger = logging.getLogger("execflow")
    logger.warning(f"PDF {lang}: order={order.id}, items={len(order.items)}, payments={len(order.payments)}")
    for p in order.payments:
        logger.warning(f"  payment {p.installment_no}: amount={p.amount}, paid={p.paid_amount}, is_paid={p.is_paid}")
    buf   = generate_order_pdf(order, lang=lang)
    gc.collect()
    filename = f"{order.number}.pdf"
    resp = make_response(send_file(buf, mimetype="application/pdf",
                           as_attachment=False, download_name=filename,
                           conditional=False))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["ETag"] = ""
    resp.headers["Last-Modified"] = ""
    return resp


@orders_bp.route("/<int:oid>/agenda-pdf/<lang>")
@login_required
@require_permission("so.view")
def agenda_pdf(oid, lang):
    """PDF da agenda do SO — mesmo conteúdo do link público (sem preços).

    Seleção de itens com ?items=1,2,3 (mesma regra do link da agenda):
    mostra somente aqueles itens; ids inválidos são ignorados."""
    order = (Order.query
             .populate_existing()
             .filter_by(id=oid, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    lang = lang if lang in ("pt", "en") else "pt"
    only_item_ids = None
    raw = [str(x) for x in request.args.getlist("items") if str(x).strip()]
    if raw:
        ids = set()
        for part in raw:
            for tok in part.split(","):
                if tok.strip().isdigit():
                    ids.add(int(tok.strip()))
        ids &= {it.id for it in order.items}
        if ids:
            only_item_ids = sorted(ids)
    from ...services.agenda_pdf import generate_agenda_pdf
    buf = generate_agenda_pdf(order, lang=lang, only_item_ids=only_item_ids)
    resp = make_response(send_file(buf, mimetype="application/pdf",
                           as_attachment=True,
                           download_name=f"agenda_{order.number}_{lang}.pdf",
                           conditional=False))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["ETag"] = ""
    resp.headers["Last-Modified"] = ""
    return resp


@orders_bp.route("/<int:oid>/signed-agenda-link", methods=["POST"])
@login_required
@require_permission("so.view")
def signed_agenda_link(oid):
    """Gera o link bonito da agenda com SELEÇÃO ASSINADA (à prova de
    adulteração). Body: item_ids=1,2,3 — devolve {url}."""
    order = (Order.query
             .filter_by(id=oid, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    raw = (request.form.get("item_ids") or "").strip()
    ids = []
    for tok in raw.split(","):
        if tok.strip().isdigit():
            iid = int(tok.strip())
            if iid in {it.id for it in order.items} and iid not in ids:
                ids.append(iid)
    if not ids:
        return jsonify({"ok": False, "error": "Nenhum item válido"}), 400
    from ...utils import signed_items_token
    token = signed_items_token("so", order.id, ids, current_app.config["SECRET_KEY"])
    portal = current_app.config.get("PORTAL_BASE_URL", "").strip().rstrip("/")
    if not portal:
        portal = request.host_url.rstrip("/")
    return jsonify({"ok": True,
                    "url": f"{portal}/so/schedule/{order.number}/{token}"})


@orders_bp.route("/<int:oid>/items/<int:iid>/add-to-po", methods=["POST"])
@login_required
@require_permission("po.edit")
def add_item_to_po(oid, iid):
    """Adiciona UM item do SO a uma PO vinculada (escolhida no formulário).

    Não-destrutivo: só inclui itens ainda não vinculados (so_item_id) com
    os dados operacionais e o custo copiados. A PO precisa estar vinculada
    a este SO e aberta (rascunho/aberto)."""
    from ...models.purchase_order import PurchaseOrder
    from ...services import purchase_order_service as pos

    order = (Order.query
             .filter_by(id=oid, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    item = next((it for it in order.items if it.id == iid), None)
    if item is None:
        abort(404)
    po_id = request.form.get("po_id", type=int)
    po = (PurchaseOrder.query
          .filter_by(id=po_id, company_id=current_user.company_id, deleted_at=None)
          .first_or_404())
    if po.status not in ("rascunho", "aberto"):
        flash("Essa PO não permite inclusão de itens.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    if po.order_id != order.id:
        flash("A PO escolhida não pertence a este pedido.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    created = pos.add_items_from_so(po, order, [iid])
    if created:
        log_activity("po", po.id, po.company_id,
                     f"Item #{iid} adicionado do SO {order.number}", current_user.id)
        from ...services import margin_service
        margin_service.recalculate_order(order)
        db.session.commit()
        flash(f"Item adicionado à PO {po.number}.", "success")
    else:
        flash("Esse item já está vinculado à PO escolhida.", "info")
    return redirect(url_for("orders.detail", oid=oid))


# ─────────────────────────────────────────────────────────────────────────────
# Payment Receipt (Recibo de Pagamento) — somente leitura/documentação
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/receipt/<int:pid>/<lang>")
@login_required
@require_permission("so.view")
def payment_receipt(oid, pid, lang):
    from ...models.payment_receipt import PaymentReceipt
    from ...services.numbering_service import next_receipt
    from ...services.receipt_pdf import generate_receipt_pdf

    order = (Order.query
             .options(
                 lazyload('*'),
                 selectinload(Order.items),
                 selectinload(Order.payments),
             )
             .populate_existing()
             .filter_by(id=oid, company_id=current_user.company_id, deleted_at=None)
             .first_or_404())
    lang = lang if lang in ("pt", "en") else "pt"

    # Regra: recibo só é gerado para SO concluído, com a parcela paga.
    # Geração é read-only em relação às finanças — não cria lançamentos.
    if order.status != "concluido":
        abort(403)
    payment = next((p for p in order.payments if p.id == pid), None)
    if payment is None:
        abort(404)
    if not payment.is_paid:
        abort(400)

    # 1 parcela → 1 recibo oficial. Regeneração reutiliza o mesmo número.
    receipt = (PaymentReceipt.query
               .filter_by(company_id=order.company_id, payment_id=payment.id)
               .first())
    if receipt is None:
        try:
            receipt = PaymentReceipt(
                company_id=order.company_id,
                order_id=order.id,
                payment_id=payment.id,
                receipt_number=next_receipt(order.company_id),
                issued_by=current_user.id,
            )
            db.session.add(receipt)
            db.session.flush()  # next_receipt depende do registro anterior visível
            log_activity("order", order.id, order.company_id,
                         f"Recibo {receipt.receipt_number} emitido (parcela {payment.installment_no})",
                         current_user.id)
            db.session.commit()
        except IntegrityError:
            # Corrida de geração simultânea: outro request emitiu primeiro
            db.session.rollback()
            receipt = (PaymentReceipt.query
                       .filter_by(company_id=order.company_id, payment_id=payment.id)
                       .first())
            if receipt is None:
                raise

    buf = generate_receipt_pdf(order, payment, receipt.receipt_number, lang=lang)
    resp = make_response(send_file(buf, mimetype="application/pdf",
                           as_attachment=False, download_name=f"{receipt.receipt_number}.pdf",
                           conditional=False))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["ETag"] = ""
    resp.headers["Last-Modified"] = ""
    return resp


# ─────────────────────────────────────────────────────────────────────────────
# Itens do pedido
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/items/add", methods=["POST"])
@login_required
@require_permission("so.edit")
def add_item(oid):
    order = _get_order(oid)
    _check_company(order)
    if order.status in ("concluido", "faturado", "cancelado"):
        flash("Não é possível adicionar itens neste status.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    order_service.add_item(order, request.form.to_dict())
    log_activity("order", order.id, order.company_id, "Item adicionado", current_user.id)
    db.session.commit()
    flash("Item adicionado.", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/items/<int:iid>/delete", methods=["POST"])
@login_required
@require_permission("so.edit")
def delete_item(iid):
    item = OrderItem.query.get_or_404(iid)
    order = item.order
    _check_company(order)
    if order.status in ("concluido", "faturado", "cancelado"):
        flash("Não é possível remover itens neste status.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    oid = order.id
    order_service.delete_item(item)
    log_activity("order", oid, order.company_id, "Item removido", current_user.id)
    db.session.commit()
    flash("Item removido.", "success")
    return redirect(url_for("orders.detail", oid=oid))


@orders_bp.route("/items/<int:iid>/update", methods=["POST"])
@login_required
@require_permission("so.edit")
def update_item(iid):
    item  = OrderItem.query.get_or_404(iid)
    order = item.order
    _check_company(order)
    if order.status in ("concluido", "faturado", "cancelado"):
        flash("Não é possível editar itens neste status.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))
    order_service.update_item(item, request.form.to_dict())
    log_activity("order", order.id, order.company_id, "Item atualizado", current_user.id)
    db.session.commit()
    flash("Item atualizado.", "success")
    return redirect(url_for("orders.detail", oid=order.id))


@orders_bp.route("/items/<int:iid>/update-operational", methods=["POST"])
@login_required
@require_permission("so.edit")
def update_item_operational(iid):
    item  = OrderItem.query.get_or_404(iid)
    order = item.order
    _check_company(order)
    if order.status in ("cancelado", "excluido"):
        flash("Não é possível editar itens neste status.", "warning")
        return redirect(url_for("orders.detail", oid=order.id))

    apply_to_all = (request.form.get("apply_to_all", "") or "").lower() in ("1", "true", "on", "yes")
    order_service.update_item_operational(item, request.form.to_dict(), apply_to_all=apply_to_all)
    if apply_to_all:
        log_activity("order", order.id, order.company_id, "Dados operacionais aplicados a todos os itens", current_user.id)
        flash("Dados operacionais aplicados em todos os itens.", "success")
    else:
        log_activity("order", order.id, order.company_id, "Dados operacionais de item atualizados", current_user.id)
        flash("Dados operacionais do item salvos.", "success")
    db.session.commit()
    return redirect(url_for("orders.detail", oid=order.id))


@orders_bp.route("/<int:oid>/update-obs", methods=["POST"])
@login_required
@require_permission("so.edit")
def update_obs(oid):
    order = _get_order(oid)
    _check_company(order)
    if order.status in ("cancelado", "excluido"):
        flash("Pedido não pode ser editado no status atual.", "warning")
        return redirect(url_for("orders.detail", oid=oid))
    order.obs = request.form.get("obs", "") or ""
    log_activity("order", order.id, order.company_id, "Observação atualizada", current_user.id)
    db.session.commit()
    flash("Observação salva.", "success")
    return redirect(url_for("orders.detail", oid=oid))


# ─────────────────────────────────────────────────────────────────────────────
# Deletar Sales Order
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/delete", methods=["POST"])
@login_required
@require_permission("so.delete")
def delete(oid):
    order = Order.query.filter_by(id=oid, company_id=current_user.company_id).filter(
        Order.status != "excluido"
    ).first_or_404()
    order.status = "excluido"
    # Reverte o orçamento vinculado para "aprovado" para permitir criar novo SO
    if order.quote_id:
        quote = Quote.query.get(order.quote_id)
        if quote and quote.status == "reserva_confirmada":
            quote.status = "aprovado"
    _void_order_financial_records(order)
    # Exclui POs vinculadas e seus lançamentos financeiros
    for po in order.purchase_orders:
        if po.status not in ("excluido", "cancelado"):
            po.status = "excluido"
    _void_linked_po_financial_records(order)
    log_activity("order", order.id, order.company_id, "Excluído", current_user.id)
    db.session.commit()
    flash(f"Pedido {order.number} excluído.", "info")
    return redirect(url_for("orders.index"))


# ─────────────────────────────────────────────────────────────────────────────
# Criar PO a partir do Sales Order
# ─────────────────────────────────────────────────────────────────────────────

@orders_bp.route("/<int:oid>/create-po", methods=["POST"])
@login_required
@require_permission("po.create")
def create_po(oid):
    order = _get_order(oid)
    if order.status not in ("aberto", "faturado"):
        flash("Sales Order precisa estar aberta ou faturada para criar PO.", "warning")
        return redirect(url_for("orders.detail", oid=oid))

    data = request.form.to_dict()
    data["order_id"] = order.id
    if order.quote_id:
        data["quote_id"] = order.quote_id
    # Pré-preenche cliente como passageiro se não informado
    if not data.get("passenger_name") and order.client:
        data["passenger_name"] = order.client.name
    if not data.get("passenger_phone") and order.phone:
        data["passenger_phone"] = order.phone

    po = pos.create(order.company_id, data, current_user.id)
    log_activity("order", order.id, order.company_id, f"PC/PO {po.number} criada", current_user.id)
    db.session.commit()
    flash(f"PO {po.number} criada vinculada ao Sales Order {order.number}.", "success")
    return redirect(url_for("purchase_orders.detail", po_id=po.id))


# ─────────────────────────────────────────────────────────────────────────────
# Criar OS a partir do Pedido (mantido para uso interno do dispatch)

@orders_bp.route("/<int:oid>/create-os", methods=["POST"])
@login_required
@require_permission("dispatch.edit")
def create_os(oid):
    order = _get_order(oid)
    if order.status not in ("aberto", "faturado"):
        flash("Pedido precisa estar aberto ou faturado para criar OS.", "warning")
        return redirect(url_for("orders.detail", oid=oid))

    # Verifica se já existe OS para este pedido (via quote_id)
    if order.quote_id:
        existing_os = (
            ServiceOrder.query
            .filter_by(quote_id=order.quote_id)
            .filter(ServiceOrder.deleted_at.is_(None))
            .first()
        )
        if existing_os:
            flash(f"OS {existing_os.code} já existe para este pedido.", "info")
            return redirect(url_for("orders.detail", oid=oid))

    f         = request.form
    pickup_dt = None
    date_str  = f.get("pickup_date", "").strip()
    time_str  = f.get("pickup_time", "").strip()
    if date_str and time_str:
        try:
            pickup_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
        except ValueError:
            pass
    elif date_str:
        try:
            pickup_dt = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            pass

    # Usa o orçamento associado ao pedido como fonte para a OS
    quote = order.quote
    if not quote:
        flash("Pedido sem orçamento associado — crie a OS manualmente.", "warning")
        return redirect(url_for("orders.detail", oid=oid))

    os_obj = sos.create_from_quote(quote, current_user.id, {
        "pickup_datetime":  pickup_dt,
        "pickup_location":  f.get("pickup_location",  "").strip() or None,
        "dropoff_location": f.get("dropoff_location", "").strip() or None,
        "passenger_name":   f.get("passenger_name",   "").strip() or None,
        "passenger_phone":  f.get("passenger_phone",  "").strip() or None,
        "pax_count":        int(f.get("pax_count", 1) or 1),
        "flight_number":    f.get("flight_number",    "").strip() or None,
        "notes":            f.get("notes",            "").strip() or None,
    })
    log_activity("order", order.id, order.company_id, f"OS {os_obj.code} criada", current_user.id)
    db.session.commit()
    flash(f"OS {os_obj.code} criada com sucesso.", "success")
    return redirect(url_for("orders.detail", oid=oid))


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_order(oid: int) -> Order:
    return Order.query.filter_by(
        id=oid, company_id=current_user.company_id, deleted_at=None
    ).first_or_404()


def _check_company(order: Order) -> None:
    if order.company_id != current_user.company_id:
        abort(403)
