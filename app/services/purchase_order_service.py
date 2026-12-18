"""purchase_order_service.py — Lógica de negócio para Purchase Orders (PO).

PO = despesa / contas a pagar (contraparte de custo do Pedido SO).
Fluxo: rascunho → aberto → aprovado → em_execucao → concluido
"""
from datetime import datetime, timedelta, date
from ..extensions import db
from ..models.purchase_order import PurchaseOrder, POPayment, POItem, PO_STATUSES
from ..utils import now_br
from ..utils.helpers import parse_brl
from . import numbering_service
from . import margin_service


# ─────────────────────────────────────────────────────────────────────────────
# Criação
# ─────────────────────────────────────────────────────────────────────────────

def create(company_id: int, data: dict, user_id: int) -> PurchaseOrder:
    """Cria uma PO manualmente a partir de um dict de formulário."""
    po = PurchaseOrder(
        number     = numbering_service.next_po(company_id),
        company_id = company_id,
        created_by = user_id,
        status     = "rascunho",
    )
    _apply_data(po, data)
    db.session.add(po)
    db.session.flush()
    return po


def create_from_order(order, user_id: int, item_ids: list[int] | None = None) -> PurchaseOrder:
    """Cria PO a partir de uma Order (SO), copiando itens e ajustes financeiros.

    Se já existir uma PO em rascunho para esta Order, retorna a existente
    em vez de criar duplicata. Rascunhos só aparecem na listagem após salvar.

    item_ids: quando informado, copia somente os itens selecionados do SO
    (na ordem atual do SO); None copia todos (fluxo antigo).
    """
    from ..models.order import Order
    existing = PurchaseOrder.query.filter_by(
        order_id=order.id, status="rascunho",
    ).filter(PurchaseOrder.deleted_at.is_(None)).first()
    if existing:
        # Recria itens do rascunho com base no SO atual
        for old in list(existing.items):
            db.session.delete(old)
        db.session.flush()
        _add_items_from_so(existing, order, item_ids=item_ids)
        return existing
    po = PurchaseOrder(
        number             = numbering_service.next_po(order.company_id),
        company_id         = order.company_id,
        created_by         = user_id,
        order_id           = order.id,
        status             = "rascunho",
        discount_type      = order.discount_type or "R$",
        discount_value     = order.discount_value or 0,
        freight_amount     = order.freight_amount or 0,
        other_costs_amount = order.other_costs_amount or 0,
        other_costs_label  = order.other_costs_label or "",
    )
    db.session.add(po)
    db.session.flush()

    _add_items_from_so(po, order, item_ids=item_ids)
    return po


def _new_po_item_from_so_item(po: PurchaseOrder, item, sort_order: int) -> POItem:
    """Cria (sem adicionar à sessão) um POItem copiado de um item do SO.

    Mesmas regras da criação da PO: serviço operacional (op_service) na
    description, dados operacionais (op_*) e custo via ServicePricing."""
    from ..models.service import ServicePricing
    cost_price = item.unit_price or 0
    if item.service_id and item.category_id:
        driver_type = item.driver_name or ""
        pricing = ServicePricing.query.filter_by(
            service_id=item.service_id,
            category_id=item.category_id,
            driver_type=driver_type,
        ).first()
        if pricing and pricing.price_cost:
            cost_price = pricing.price_cost
    qty = item.quantity or 1
    poi = POItem(
        po_id       = po.id,
        so_item_id  = item.id,
        service_id  = item.service_id,
        category_id = item.category_id,
        # A PO não tem coluna op_service: o campo "Serviço" dos dados
        # operacionais da PO é a description — copia o serviço OPERACIONAL
        # do SO quando preenchido (mesma regra da agenda pública do SO)
        description         = item.op_service or item.description or "",
        vehicle_description = item.vehicle_description or "",
        quantity    = qty,
        unit_cost   = cost_price,
        total_cost  = round(cost_price * qty, 2),
        sort_order  = sort_order,
        driver_type         = item.driver_name or "",
        op_driver_name      = item.op_driver_name or "",
        op_driver_phone     = item.op_driver_phone or "",
        op_vehicle_model    = item.op_vehicle_model or "",
        op_vehicle_plate    = item.op_vehicle_plate or "",
        op_pickup_datetime  = item.op_pickup_datetime,
        op_pickup_location  = item.op_pickup_location or "",
        op_dropoff_location = item.op_dropoff_location or "",
        op_passenger_name   = item.op_passenger_name or "",
        op_passenger_phone  = item.op_passenger_phone or "",
        op_flight_number    = item.op_flight_number or "",
        op_pax_count        = getattr(item, 'op_pax_count', None),
        op_notes            = item.op_notes or "",
        service_date        = item.service_date,
        service_time        = item.service_time,
    )
    # Auto-preencher op_pickup_datetime se service_date/service_time vierem do SO
    if item.service_date:
        from datetime import datetime as _dt, time as _tm
        t = item.service_time if item.service_time else _tm(0, 0)
        poi.op_pickup_datetime = _dt.combine(item.service_date, t)
    return poi


def _add_items_from_so(po, order, item_ids: list[int] | None = None):
    """Adiciona itens ao PO copiados do SO (com dados operacionais).

    item_ids: quando informado, copia somente os itens selecionados,
    mantendo a ordem do SO (sort_order)."""
    items = list(order.items)
    if item_ids is not None:
        ids = {int(i) for i in item_ids}
        items = [i for i in items if i.id in ids]
    for idx, item in enumerate(items):
        poi = _new_po_item_from_so_item(po, item, idx)
        db.session.add(poi)


def add_items_from_so(po: PurchaseOrder, order, item_ids: list[int] | None = None) -> list[POItem]:
    """Adiciona itens do SO a uma PO JÁ EXISTENTE (não-destrutivo).

    Só inclui itens ainda não vinculados à PO (so_item_id — nada duplica);
    os novos itens entram no FINAL da PO (sort_order sequencial) com os
    mesmos dados operacionais e regras de custo da criação. Devolve os
    POItems criados (sem commit — o controller commita)."""
    existing = {it.so_item_id for it in po.items if it.so_item_id}
    items = sorted(order.items, key=lambda x: x.sort_order or 0)
    if item_ids is not None:
        ids = {int(i) for i in item_ids}
        items = [i for i in items if i.id in ids]
    items = [i for i in items if i.id not in existing]
    next_pos = max((it.sort_order or 0) for it in po.items) + 1 if po.items else 0
    created = []
    for item in items:
        poi = _new_po_item_from_so_item(po, item, next_pos)
        db.session.add(poi)
        created.append(poi)
        next_pos += 1
    return created


def create_from_service_order(service_order, user_id: int) -> PurchaseOrder:
    """Cria PO automaticamente a partir de uma OS do Centro de Despacho."""
    po = PurchaseOrder(
        number           = numbering_service.next_po(service_order.company_id),
        company_id       = service_order.company_id,
        created_by       = user_id,
        service_order_id = service_order.id,
        supplier_id      = service_order.supplier_id,
        service_id       = service_order.service_id,
        passenger_name   = service_order.passenger_name,
        passenger_phone  = service_order.passenger_phone,
        pax_count        = service_order.pax_count or 1,
        pickup_datetime  = service_order.pickup_datetime,
        pickup_location  = service_order.pickup_location,
        dropoff_location = service_order.dropoff_location,
        flight_number    = service_order.flight_number,
        amount           = service_order.supplier_amount or 0.0,
        notes            = service_order.notes,
        status           = "rascunho",
    )
    db.session.add(po)
    db.session.flush()
    return po


# ─────────────────────────────────────────────────────────────────────────────
# Transições de status
# ─────────────────────────────────────────────────────────────────────────────

def open_po(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Abre a PO para processamento."""
    _assert_status(po, ["rascunho"])
    po.status  = "aberto"
    po.sent_at = now_br()
    return po


def send(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Compat backward — mantém chamadas antigas para abrir a PO."""
    return open_po(po, user_id)


def approve(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Fornecedor confirmou a PO."""
    _assert_status(po, ["aberto", "enviado"])
    po.status      = "aprovado"
    po.approved_at = now_br()
    return po


def start_execution(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Inicia execução do serviço."""
    _assert_status(po, ["aprovado"])
    po.status = "em_execucao"
    return po


def conclude(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Conclui a PO — serviço executado."""
    _assert_status(po, ["em_execucao", "aprovado"])
    po.status       = "concluido"
    po.concluded_at = now_br()
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    return po


def reabrir(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Reabre uma PO faturada, desde que sem impacto financeiro.

    Bloqueia a reabertura se houver:
    - Parcelas já pagas (exige estorno primeiro)
    - Lançamentos financeiros vinculados (exige cancelamento primeiro)
    """
    if po.status not in ("faturado", "concluido"):
        raise ValueError(f"Somente POs faturadas ou concluídas podem ser reabertas (status atual: '{po.status}')")
    # Validação financeira
    payments_list = list(po.payments)
    if payments_list:
        paid = [p for p in payments_list if p.is_paid]
        if paid:
            raise ValueError(
                f"Existe(m) {len(paid)} parcela(s) já paga(s). "
                "Estorne os pagamentos antes de reabrir a PO."
            )
    # Verifica lançamentos financeiros vinculados (apenas os pagos bloqueiam)
    from ..models.financial import FinancialRecord
    refs = [f"po_payment:{p.id}" for p in payments_list]
    if refs:
        fr_count = FinancialRecord.query.filter(
            FinancialRecord.reference.in_(refs),
            FinancialRecord.status == "pago",
            FinancialRecord.deleted_at.is_(None),
        ).count()
        if fr_count > 0:
            raise ValueError(
                f"Existe(m) {fr_count} lançamento(s) financeiro(s) pago(s) vinculado(s). "
                "Estorne os pagamentos antes de reabrir a PO."
            )
    po.status       = "aberto"
    po.reopened_at  = now_br()
    po.reopened_by  = user_id
    po.invoiced_at  = None
    po.invoiced_by  = None
    db.session.commit()
    return po


def faturar(po: PurchaseOrder, user_id: int) -> PurchaseOrder:
    """Fatura a PO — nota fiscal do fornecedor recebida."""
    if po.status in ("faturado", "cancelado", "excluido"):
        raise ValueError(f"Não é possível faturar PO com status '{po.status}'")
    if not po.supplier_id:
        raise ValueError("Selecione o Fornecedor antes de faturar.")
    if not list(po.payments):
        raise ValueError("Gere as contas a pagar antes de faturar.")
    po.status      = "faturado"
    po.invoiced_at = now_br()
    po.invoiced_by = user_id
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)
    _sync_po_pending_financials(po)
    return po


def cancel(po: PurchaseOrder, user_id: int, reason: str = "") -> PurchaseOrder:
    """Cancela a PO."""
    if not (reason or "").strip():
        raise ValueError("Informe o motivo do cancelamento")
    _assert_status(po, ["rascunho", "aberto", "enviado", "aprovado"])
    po.status       = "cancelado"
    po.cancelled_at = now_br()
    po.internal_notes = (po.internal_notes or "") + (
        f"\n[Cancelado em {now_br().strftime('%d/%m/%Y %H:%M')} por user_id={user_id}] {reason.strip()}"
    )

    # Cancela FinancialRecords vinculados aos pagamentos desta PO
    from ..models.financial import FinancialRecord
    payment_refs = [f"po_payment:{p.id}" for p in po.payments.all()]
    if payment_refs:
        frs = FinancialRecord.query.filter(
            FinancialRecord.company_id == po.company_id,
            FinancialRecord.deleted_at.is_(None),
            FinancialRecord.status.notin_(("cancelado", "pago")),
            FinancialRecord.reference.in_(payment_refs),
        ).all()
        for fr in frs:
            fr.status = "cancelado"

    # Recalcula margem do SO vinculado, se houver
    if po.order_id and po.order:
        margin_service.recalculate_order(po.order)

    return po


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _apply_data(po: PurchaseOrder, data: dict):
    """Aplica dict de formulário ao objeto PO, ignorando campos inexistentes."""
    from datetime import datetime, date as date_type
    safe = {k: v for k, v in data.items() if hasattr(PurchaseOrder, k)}

    def _to_float(v, default=0.0):
        if v in (None, ""):
            return default
        try:
            return parse_brl(v)
        except (ValueError, TypeError):
            return default

    for f in ("amount", "discount_value", "freight_amount", "other_costs_amount"):
        if f in safe:
            safe[f] = _to_float(safe[f], 0.0)

    # Cotação USD: vazio → None (coluna nullable); valor inválido/<= 0 → None.
    # Postgres rejeita '' em coluna double precision.
    if "usd_rate" in safe:
        raw = safe["usd_rate"]
        if raw in (None, ""):
            safe["usd_rate"] = None
        else:
            rate = _to_float(raw, None)
            safe["usd_rate"] = rate if rate and rate > 0 else None

    if "pax_count" in safe:
        try:
            safe["pax_count"] = int(safe["pax_count"]) if safe["pax_count"] not in (None, "") else 1
        except (ValueError, TypeError):
            safe["pax_count"] = 1

    if "discount_type" in safe:
        safe["discount_type"] = safe["discount_type"] or "R$"

    # Parse de tipos especiais
    if "pickup_datetime" in safe and safe["pickup_datetime"]:
        if isinstance(safe["pickup_datetime"], str):
            try:
                safe["pickup_datetime"] = datetime.strptime(safe["pickup_datetime"], "%Y-%m-%dT%H:%M")
            except ValueError:
                safe.pop("pickup_datetime", None)

    if "payment_due_date" in safe:
        val = safe["payment_due_date"]
        if val and isinstance(val, str):
            try:
                safe["payment_due_date"] = datetime.strptime(val, "%Y-%m-%d").date()
            except ValueError:
                safe["payment_due_date"] = None
        elif not val:
            safe["payment_due_date"] = None

    if "delivery_date" in safe:
        val = safe["delivery_date"]
        if val and isinstance(val, str):
            try:
                safe["delivery_date"] = datetime.strptime(val, "%Y-%m-%d").date()
            except ValueError:
                safe["delivery_date"] = None
        elif not val:
            safe["delivery_date"] = None

    # Campos nullable FK: converter string vazia para None
    for fk_field in ("supplier_id", "service_id", "service_order_id", "order_id",
                     "quote_id", "vehicle_category_id"):
        if fk_field in safe and safe[fk_field] in ("", None):
            safe[fk_field] = None
        elif fk_field in safe:
            try:
                safe[fk_field] = int(safe[fk_field])
            except (ValueError, TypeError):
                safe[fk_field] = None

    for k, v in safe.items():
        setattr(po, k, v)


def _assert_status(po: PurchaseOrder, allowed: list):
    if po.status not in allowed:
        raise ValueError(
            f"Operação inválida: PO {po.number} está '{po.status}', "
            f"esperado: {allowed}"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Pagamentos / Parcelas (Contas a Pagar)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_float(val) -> float:
    try:
        return parse_brl(val)
    except (ValueError, TypeError):
        return 0.0


def generate_payments(po: PurchaseOrder, custom_total: float = None) -> list:
    """Gera parcelas de custo baseado em payment_terms.

    Modo ADD (custom_total fornecido): acrescenta UMA parcela do valor informado.
    Modo REGENERAR (sem custom_total): apaga não-pagas e recria pelo prazo.
    """
    from datetime import date as date_type
    today = now_br().date()

    # Regra 10/2026: não gera contas sem forma de pagamento e parcelamento
    if not (po.payment_method or "").strip():
        raise ValueError("Selecione a forma de pagamento antes de gerar as contas.")
    if not (po.payment_terms or "").strip():
        raise ValueError("Selecione o parcelamento antes de gerar as contas.")

    if custom_total is not None:
        existing      = list(po.payments)
        already_alloc = sum(p.amount or 0 for p in existing)
        unscheduled   = round(po.computed_total - already_alloc, 2)
        first_amt     = min(round(custom_total, 2), max(unscheduled, 0))
        if first_amt < 0.01:
            return []
        next_no = max((p.installment_no for p in existing), default=0) + 1
        pmt = POPayment(
            po_id          = po.id,
            installment_no = next_no,
            due_date       = today,
            amount         = first_amt,
            paid_amount    = 0,
        )
        db.session.add(pmt)
        db.session.commit()
        return [pmt]

    # REGENERATE MODE
    paid_pmts = [p for p in po.payments if p.is_paid]
    unpaid    = [p for p in po.payments if not p.is_paid]
    # Causa raiz (10/2026): descarta os espelhos financeiros PENDENTES das
    # parcelas que serão removidas — evita lançamentos órfãos duplicados
    if unpaid:
        from .financial_service import void_payment_financial_records
        void_payment_financial_records(unpaid, "po_payment")
    for p in unpaid:
        db.session.delete(p)
    db.session.flush()

    already_paid = sum(p.paid_amount or 0 for p in paid_pmts)
    remaining    = round(po.computed_total - already_paid, 2)
    terms_upper  = (po.payment_terms or "").upper().strip()
    next_no      = max((p.installment_no for p in paid_pmts), default=0) + 1

    if "DIAS" in terms_upper:
        try:
            defer_days = int(terms_upper.replace("DIAS", "").strip())
        except ValueError:
            defer_days = 30
    else:
        defer_days = 30

    installments: list[tuple] = []
    if terms_upper == "À VISTA + 1 PARCELA":
        half = round(remaining / 2, 2)
        installments = [
            (next_no,     today,                          half),
            (next_no + 1, today + timedelta(days=30),     remaining - half),
        ]
    elif "DIAS" in terms_upper:
        installments = [(next_no, today + timedelta(days=defer_days), remaining)]
    else:
        installments = [(next_no, today, remaining)]

    created = []
    for no, due, amount in installments:
        pmt = POPayment(
            po_id          = po.id,
            installment_no = no,
            due_date       = due,
            amount         = amount,
            paid_amount    = 0,
        )
        db.session.add(pmt)
        created.append(pmt)

    db.session.commit()
    return created


def update_payment_inline(payment: POPayment, data: dict) -> None:
    from datetime import date as date_type
    if data.get("due_date"):
        try:
            payment.due_date = date_type.fromisoformat(str(data["due_date"]))
        except (ValueError, TypeError):
            pass
    if "notes" in data:
        payment.notes = data["notes"] or ""
    if data.get("amount"):
        payment.amount = _parse_float(data["amount"])
    db.session.flush()
    # Sincroniza o espelho financeiro pendente (valor/vencimento alterados)
    if not payment.is_paid:
        _sync_po_pending_financials(payment.purchase_order)
    db.session.commit()


def delete_payment(payment: POPayment) -> None:
    if payment.is_paid:
        raise ValueError("Não é possível excluir parcela já paga")
    # Anula o espelho financeiro PENDENTE antes de excluir — evita lançamento órfão
    from .financial_service import void_payment_financial_records
    void_payment_financial_records([payment], "po_payment")
    db.session.delete(payment)
    db.session.commit()


def baixa(payment: POPayment, paid_amount: float, user_id: int, paid_date: date | None = None) -> None:
    """Liquida uma parcela de PurchaseOrder.

    Toda a operação é atômica: o pagamento, o espelho financeiro,
    e o sync de parcelas pendentes são commitados juntos.
    Se qualquer etapa falhar, nada persiste.
    """
    _paid_date = paid_date if paid_date else now_br().date()
    _now = now_br()
    _paid_at = _now.replace(year=_paid_date.year, month=_paid_date.month, day=_paid_date.day)
    payment.paid_amount = paid_amount
    payment.paid_at     = _paid_at
    payment.paid_by     = user_id

    po = payment.purchase_order

    # Auto-avança PO para 'pago' quando todas as parcelas forem quitadas
    if po.status == "faturado":
        all_pmts     = list(po.payments)
        total_amount = sum(p.amount or 0 for p in all_pmts)
        total_paid   = sum(
            paid_amount if p.id == payment.id else (p.paid_amount or 0)
            for p in all_pmts
        )
        if total_amount > 0 and total_paid >= total_amount:
            po.status   = "pago"
            po.paid_at  = now_br()

    # Espelho financeiro — criado ANTES do commit para atomicidade
    _sync_po_payment_financial_record(payment, po, _paid_date, paid_amount)
    _sync_po_pending_financials(po)

    db.session.commit()


def _sync_po_payment_financial_record(payment: POPayment, po, paid_date, paid_amount) -> None:
    """Cria/atualiza o FinancialRecord de uma parcela paga (custo).

    Chamado ANTES do commit principal para garantir atomicidade.
    """
    from ..models.financial import FinancialRecord
    _ref = f"po_payment:{payment.id}"
    fr = FinancialRecord.query.filter_by(
        company_id=po.company_id, reference=_ref
    ).filter(FinancialRecord.deleted_at.is_(None)).first()
    if fr:
        fr.amount        = paid_amount
        fr.paid_date     = paid_date
        fr.emission_date = po.created_at.date() if po.created_at else None
        fr.status        = "pago"
    else:
        total_inst    = len(list(po.payments))
        supplier_name = (po.supplier.name if po.supplier else "") or ""
        desc = f"{po.number}"
        if supplier_name:
            desc += f" — {supplier_name}"
        desc += f" — parcela {payment.installment_no}/{total_inst}"
        db.session.add(FinancialRecord(
            company_id     = po.company_id,
            type           = "cost",
            category       = "custo_fornecedor",
            description    = desc,
            amount         = paid_amount,
            status         = "pago",
            payment_method = getattr(po, "payment_method", "") or "",
            emission_date  = po.created_at.date() if po.created_at else None,
            paid_date      = paid_date,
            reference      = _ref,
        ))


def _sync_po_pending_financials(po: PurchaseOrder) -> None:
    """Cria/atualiza lançamentos pendentes de custo para parcelas em aberto da PO.

    Não faz rollback — o caller gerencia a transação.
    """
    from ..models.financial import FinancialRecord
    total_inst    = len(list(po.payments))
    supplier_name = (po.supplier.name if po.supplier else "") or ""
    for p in po.payments:
        if p.is_paid:
            continue
        _ref = f"po_payment:{p.id}"
        desc = f"{po.number}"
        if supplier_name:
            desc += f" — {supplier_name}"
        desc += f" — parcela {p.installment_no}/{total_inst}"
        fr = FinancialRecord.query.filter_by(
            company_id=po.company_id, reference=_ref
        ).filter(FinancialRecord.deleted_at.is_(None)).first()
        if fr and fr.status != "pago":
            fr.type           = "cost"
            fr.category       = "custo_fornecedor"
            fr.description    = desc
            fr.amount         = p.amount or 0
            fr.status         = "pendente"
            fr.payment_method = getattr(po, "payment_method", "") or ""
            fr.emission_date  = po.created_at.date() if po.created_at else None
            fr.due_date       = p.due_date
            fr.paid_date      = None
        elif not fr:
            db.session.add(FinancialRecord(
                company_id     = po.company_id,
                type           = "cost",
                category       = "custo_fornecedor",
                description    = desc,
                amount         = p.amount or 0,
                status         = "pendente",
                payment_method = getattr(po, "payment_method", "") or "",
                emission_date  = po.created_at.date() if po.created_at else None,
                due_date       = p.due_date,
                reference      = _ref,
            ))


# ─────────────────────────────────────────────────────────────────────────────
# Itens da PO
# ─────────────────────────────────────────────────────────────────────────────

def _parse_cost(val) -> float:
    try:
        return parse_brl(val)
    except (ValueError, TypeError):
        return 0.0


def add_item(po: PurchaseOrder, data: dict) -> POItem:
    """Adiciona um POItem à PO e atualiza o total.

    Se service_id + category_id forem informados, busca o price_cost
    da tabela ServicePricing (respeitando driver_type se informado).
    Caso contrário, usa o unit_cost do formulário.
    """
    service_id  = int(data["service_id"])  if data.get("service_id")  else None
    category_id = int(data["category_id"]) if data.get("category_id") else None
    driver_type = (data.get("driver_type") or "").strip()
    qty         = max(int(data.get("quantity") or 1), 1)
    unit_cost   = _parse_cost(data.get("unit_cost", 0))

    # Se não foi informado custo manual, busca o price_cost da tabela
    if unit_cost == 0 and service_id and category_id:
        from ..models.service import ServicePricing
        q_pricing = ServicePricing.query.filter_by(
            service_id=service_id, category_id=category_id, is_active=True,
        )
        if driver_type:
            pricing = q_pricing.filter_by(driver_type=driver_type).first()
        else:
            pricing = q_pricing.first()
        if pricing and pricing.price_cost:
            unit_cost = pricing.price_cost
    total_cost = round(unit_cost * qty, 2)

    # Default description = nome do serviço se não informado
    description = (data.get("description") or "").strip()
    if not description and service_id:
        from ..models.service import Service
        svc = Service.query.get(service_id)
        if svc:
            description = svc.name

    # Parse service_date / service_time vindos do formulário
    from datetime import date as _date, time as _tm, datetime as _dt
    svc_date_str = (data.get("service_date") or "").strip()
    svc_time_str = (data.get("service_time") or "").strip()
    svc_date = _date.fromisoformat(svc_date_str) if svc_date_str else None
    svc_time = _tm.fromisoformat(svc_time_str)   if svc_time_str else None
    sort_order = len(po.items)
    item = POItem(
        po_id       = po.id,
        service_id  = service_id,
        category_id = category_id,
        description = description,
        quantity    = qty,
        unit_cost   = unit_cost,
        total_cost  = total_cost,
        sort_order  = sort_order,
        driver_type = driver_type or None,
        op_driver_name = None,
        service_date   = svc_date,
        service_time   = svc_time,
    )
    db.session.add(item)
    db.session.flush()
    # Auto-preenche op_pickup_datetime a partir da data/hora informada
    if svc_date:
        t = svc_time if svc_time else _tm(0, 0)
        item.op_pickup_datetime = _dt.combine(svc_date, t)
    return item


def duplicate_item(item: POItem) -> POItem:
    """Duplica um item da PO, inserindo abaixo do original."""
    new_item = POItem(
        po_id               = item.po_id,
        service_id          = item.service_id,
        category_id         = item.category_id,
        description         = item.description,
        vehicle_description = item.vehicle_description,
        quantity            = item.quantity,
        unit_cost           = item.unit_cost,
        total_cost          = item.total_cost,
        sort_order          = (item.sort_order or 0) + 1,
        driver_type         = item.driver_type,
        op_driver_name      = item.op_driver_name,
        op_driver_phone     = item.op_driver_phone,
        op_vehicle_model    = item.op_vehicle_model,
        op_vehicle_plate    = item.op_vehicle_plate,
        op_pickup_datetime  = item.op_pickup_datetime,
        op_pickup_location  = item.op_pickup_location,
        op_dropoff_location = item.op_dropoff_location,
        op_passenger_name   = item.op_passenger_name,
        op_passenger_phone  = item.op_passenger_phone,
        op_flight_number    = item.op_flight_number,
        op_notes            = item.op_notes,
        service_date        = item.service_date,
        service_time        = item.service_time,
    )
    po = item.purchase_order
    existing = list(po.items)
    for i in existing:
        if i.sort_order is not None and i.sort_order > (item.sort_order or 0):
            i.sort_order += 1
    db.session.add(new_item)
    db.session.flush()
    db.session.commit()
    return new_item


def reorder_items(po, item_ids: list[int]) -> None:
    """Atualiza sort_order dos itens da PO conforme a ordem da lista recebida."""
    for idx, item_id in enumerate(item_ids):
        item = next((i for i in po.items if i.id == item_id), None)
        if item:
            item.sort_order = idx
    db.session.commit()


def update_item(item: POItem, data: dict) -> POItem:
    """Atualiza quantidade, custo unitário, categoria, motorista e data/hora
    de um POItem (o usuário pode alterar data/hora quando quiser)."""
    from datetime import date as _date, time as _time
    if "quantity" in data:
        item.quantity = max(int(data["quantity"] or 1), 1)
    if "unit_cost" in data:
        item.unit_cost = _parse_cost(data["unit_cost"])
    if "description" in data:
        item.description = (data["description"] or "").strip()
    if "category_id" in data:
        cid = data.get("category_id")
        item.category_id = int(cid) if cid and str(cid).strip() else None
    if "driver_name" in data:
        # "Motorista" do modal de edição = TIPO (Monolíngue/Bilíngue);
        # o nome do motorista operacional vive em op_driver_name (modal operacional)
        item.driver_type = (data.get("driver_name") or "").strip() or None
    if "service_date" in data:
        raw = (data.get("service_date") or "").strip()
        try:
            item.service_date = _date.fromisoformat(raw) if raw else None
        except ValueError:
            item.service_date = None
    if "service_time" in data:
        raw = (data.get("service_time") or "").strip()
        try:
            item.service_time = _time.fromisoformat(raw) if raw else None
        except ValueError:
            item.service_time = None
    if "service_date" in data or "service_time" in data:
        # Data/hora do servico alterada: replica no pickup do item e no item
        # espelhado da SO de origem (bidirecional PO<->SO).
        if item.service_date:
            from datetime import datetime as _dt
            t = item.service_time if item.service_time else _time(0, 0)
            item.op_pickup_datetime = _dt.combine(item.service_date, t)
        elif "service_date" in data:
            item.op_pickup_datetime = None
        _sync_order_item_from_po_item(item)
    item.total_cost = round((item.unit_cost or 0) * (item.quantity or 1), 2)
    db.session.flush()
    return item


def delete_item(item: POItem) -> None:
    """Remove um POItem."""
    db.session.delete(item)
    db.session.flush()


def _parse_item_pickup_datetime(data: dict):
    date_str = (data.get("op_pickup_date") or "").strip()
    time_str = (data.get("op_pickup_time") or "").strip()
    if not date_str:
        return None
    try:
        return datetime.fromisoformat(f"{date_str}T{time_str or '00:00'}")
    except (TypeError, ValueError):
        return None


def _sync_order_item_from_po_item(item: POItem) -> None:
    """Replica data/hora, pickup e os dados do MOTORISTA/VEÍCULO do item da
    PO no item VINCULADO da SO de origem (bidirecional PO<->SO).

    O casamento e pelo vinculo estavel so_item_id gravado na criacao da PO —
    nunca por posicao. Itens sem vinculo (legados, avulsos, duplicados) nao
    sincronizam em nenhuma direcao."""
    po = item.purchase_order
    if not po or not po.order_id or not item.so_item_id:
        return
    from ..models.order import OrderItem
    oi = db.session.get(OrderItem, item.so_item_id)
    if oi is None or oi.order_id != po.order_id:
        return
    oi.service_date       = item.service_date
    oi.service_time       = item.service_time
    oi.op_pickup_datetime = item.op_pickup_datetime
    oi.op_pickup_location  = item.op_pickup_location or ""
    oi.op_dropoff_location = item.op_dropoff_location or ""
    oi.op_passenger_name   = item.op_passenger_name or ""
    oi.op_passenger_phone  = item.op_passenger_phone or ""
    oi.op_flight_number    = item.op_flight_number or ""
    oi.op_pax_count        = getattr(item, "op_pax_count", None)
    # op_notes NÃO sincroniza (observações são independentes por documento)
    oi.op_driver_name     = item.op_driver_name or ""
    oi.op_driver_phone    = item.op_driver_phone or ""
    oi.op_vehicle_model   = item.op_vehicle_model or ""
    oi.op_vehicle_plate   = item.op_vehicle_plate or ""


def update_item_operational(item: POItem, data: dict, apply_to_all: bool = False) -> None:
    """Atualiza dados operacionais por item de PO; opcionalmente replica para todos os itens."""
    pickup_dt = _parse_item_pickup_datetime(data)

    raw_pax = (data.get("op_pax_count") or "").strip() if isinstance(data.get("op_pax_count"), str) else data.get("op_pax_count")
    try:
        pax_count = int(raw_pax) if raw_pax not in (None, "") else None
    except (TypeError, ValueError):
        pax_count = None

    base_payload = {
        "op_pickup_location": data.get("op_pickup_location", "") or "",
        "op_dropoff_location": data.get("op_dropoff_location", "") or "",
        "op_driver_name": data.get("op_driver_name", "") or "",
        "op_driver_phone": data.get("op_driver_phone", "") or "",
        "op_passenger_name": data.get("op_passenger_name", "") or "",
        "op_passenger_phone": data.get("op_passenger_phone", "") or "",
        "op_vehicle_model": data.get("op_vehicle_model", "") or "",
        "op_vehicle_plate": data.get("op_vehicle_plate", "") or "",
        "op_flight_number": data.get("op_flight_number", "") or "",
        "op_pax_count": pax_count,
        "op_notes": data.get("op_notes", "") or "",
        "placa_receptivo": data.get("placa_receptivo") == "1",
        "placa_receptivo_texto": data.get("placa_receptivo_texto", "") or "",
        "placa_imagem": data.get("placa_imagem", "") or "",
        "placa_imagem_pos": data.get("placa_imagem_pos", "abaixo") or "abaixo",
    }

    targets = item.purchase_order.items if apply_to_all else [item]
    for target in targets:
        for field, value in base_payload.items():
            setattr(target, field, value)

    # Data/hora do pickup: aplica SOMENTE no item atual — o botão
    # "Aplicar para todos" não substitui data/hora dos demais itens.
    item.op_pickup_datetime = pickup_dt
    if "op_pickup_date" in data or "op_pickup_time" in data:
        # Pickup alterado: replica data/hora no serviço do item
        if pickup_dt:
            item.service_date = pickup_dt.date()
            # Hora em branco: service_time fica None (sentinela p/ agenda
            # mostrar só a data) em vez de gravar 00:00
            time_str = (data.get("op_pickup_time") or "").strip()
            item.service_time = pickup_dt.time() if time_str else None
        elif "op_pickup_date" in data:
            item.service_date = None
            item.service_time = None

    # Espelha TODOS os campos operacionais no item VINCULADO da SO
    # (bidirecional PO<->SO) — não só quando a data muda
    for target in targets:
        _sync_order_item_from_po_item(target)

    db.session.flush()
