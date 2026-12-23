"""order_service.py — Lógica de negócio para Pedidos (Orders).

Fluxo de status:
  novo → aberto → faturado → concluido
                ↘ cancelado
"""
from datetime import date, datetime, timedelta

from ..extensions import db
from ..models.order import Order, OrderItem, OrderPayment, ORDER_STATUSES  # noqa: F401
from ..utils import now_br
from ..utils.helpers import parse_brl
from . import margin_service


# ─────────────────────────────────────────────────────────────────────────────
# Criação
# ─────────────────────────────────────────────────────────────────────────────

def create_manual(company_id: int, user_id: int) -> Order:
    """Cria um Pedido em branco (sem orçamento vinculado)."""
    from . import numbering_service

    order = Order(
        company_id   = company_id,
        number       = numbering_service.next_order(company_id),
        status       = "novo",
        billing_type = "recibo",
        total_amount = 0,
        emission_date= now_br().date(),
        created_by   = user_id,
    )
    db.session.add(order)
    db.session.flush()
    return order


def create_from_quote(quote, user_id: int) -> Order:
    """Cria um Pedido (SO-AAMMDD-NNN) a partir de um Orçamento aprovado."""
    from . import numbering_service

    order = Order(
        company_id     = quote.company_id,
        client_id      = quote.client_id,
        quote_id       = quote.id,
        number         = numbering_service.next_order(quote.company_id),
        status         = "novo",
        client_name    = quote.client_name  or "",
        contact_name   = quote.contact_name or "",
        email          = quote.email        or "",
        phone          = quote.phone        or "",
        celular        = (quote.client.whatsapp if quote.client else "") or "",
        language       = quote.language     or "pt",
        billing_type   = quote.billing_type or "recibo",
        payment_method = quote.payment_method or "",
        payment_terms  = quote.payment_terms  or "",
        obs            = quote.obs            or "",
        total_amount   = quote.total_amount   or 0,
        emission_date  = now_br().date(),
        created_by     = user_id,
    )
    db.session.add(order)
    db.session.flush()

    for qi in quote.items:
        item = OrderItem(
            order_id            = order.id,
            service_id          = qi.service_id,
            category_id         = qi.category_id,
            description         = qi.description         or "",
            vehicle_description = qi.vehicle_description or "",
            quantity            = qi.quantity            or 1,
            unit_price          = qi.unit_price          or 0,
            total_price         = qi.total_price         or 0,
            sort_order          = qi.sort_order          or 0,
            driver_name         = qi.driver_name         or "",
            state_code          = qi.state_code          or "",
            ref_note            = qi.ref_note            or "",
            service_date        = qi.service_date,
            service_time        = qi.service_time,
        )
        # Auto-preencher op_pickup_datetime se service_date/service_time vierem da RFQ
        if qi.service_date:
            from datetime import datetime as _dt, time as _tm
            t = qi.service_time if qi.service_time else _tm(0, 0)
            item.op_pickup_datetime = _dt.combine(qi.service_date, t)
        db.session.add(item)

    quote.status = "reserva_confirmada"
    db.session.commit()
    return order


def duplicate_order(order: Order, user_id: int) -> Order:
    """Duplica um SO (de qualquer status) — número novo com a data de hoje,
    cabeçalho e itens copiados (inclusive dados operacionais). Parcelas,
    faturamento, check-in e conclusão NÃO são copiados; status volta a 'novo'."""
    from . import numbering_service

    new_o = Order(
        company_id     = order.company_id,
        client_id      = order.client_id,
        number         = numbering_service.next_order(order.company_id),
        status         = "novo",
        client_name    = order.client_name  or "",
        contact_name   = order.contact_name or "",
        email          = order.email        or "",
        phone          = order.phone        or "",
        celular        = order.celular      or "",
        language       = order.language     or "pt",
        billing_type   = order.billing_type or "recibo",
        payment_method = order.payment_method or "",
        payment_terms  = order.payment_terms  or "",
        obs            = order.obs            or "",
        total_amount   = order.total_amount   or 0,
        usd_rate       = order.usd_rate,
        inclusions_json       = order.inclusions_json,
        include_cancel_policy = order.include_cancel_policy,
        emission_date  = now_br().date(),
        driver_name      = order.driver_name,
        driver_phone     = order.driver_phone,
        vehicle_model    = order.vehicle_model,
        vehicle_plate    = order.vehicle_plate,
        pickup_location  = order.pickup_location,
        dropoff_location = order.dropoff_location,
        passenger_name   = order.passenger_name,
        passenger_phone  = order.passenger_phone,
        flight_number    = order.flight_number,
        pax_count        = order.pax_count,
        vehicle_description = order.vehicle_description,
        discount_type      = order.discount_type or "R$",
        discount_value     = order.discount_value or 0,
        freight_amount     = order.freight_amount or 0,
        other_costs_amount = order.other_costs_amount or 0,
        other_costs_label  = order.other_costs_label or "",
        created_by     = user_id,
    )
    db.session.add(new_o)
    db.session.flush()

    for it in sorted(order.items, key=lambda x: x.sort_order or 0):
        db.session.add(OrderItem(
            order_id            = new_o.id,
            service_id          = it.service_id,
            category_id         = it.category_id,
            description         = it.description         or "",
            vehicle_description = it.vehicle_description or "",
            quantity            = it.quantity            or 1,
            unit_price          = it.unit_price          or 0,
            discount_value      = it.discount_value      or 0,
            total_price         = it.total_price         or 0,
            sort_order          = it.sort_order          or 0,
            driver_name         = it.driver_name         or "",
            state_code          = it.state_code          or "",
            ref_note            = it.ref_note            or "",
            service_date        = it.service_date,
            service_time        = it.service_time,
            op_driver_name      = it.op_driver_name,
            op_driver_phone     = it.op_driver_phone,
            op_vehicle_model    = it.op_vehicle_model,
            op_vehicle_plate    = it.op_vehicle_plate,
            op_pickup_datetime  = it.op_pickup_datetime,
            op_pickup_location  = it.op_pickup_location,
            op_dropoff_location = it.op_dropoff_location,
            op_passenger_name   = it.op_passenger_name,
            op_passenger_phone  = it.op_passenger_phone,
            op_flight_number    = it.op_flight_number,
            op_notes            = it.op_notes,
            op_service          = it.op_service,
        ))

    db.session.commit()
    return new_o


# ─────────────────────────────────────────────────────────────────────────────
# Atualização de campos
# ─────────────────────────────────────────────────────────────────────────────

def update_header(order: Order, data: dict) -> None:
    """Atualiza campos do cabeçalho: emissão, entrega, forma, prazo, faturamento."""
    if data.get("emission_date"):
        try:
            order.emission_date = date.fromisoformat(str(data["emission_date"]))
        except (ValueError, TypeError):
            pass
    if data.get("delivery_datetime"):
        try:
            order.delivery_datetime = datetime.fromisoformat(str(data["delivery_datetime"]))
        except (ValueError, TypeError):
            pass
    else:
        order.delivery_datetime = None
    if data.get("billing_type"):
        bt = str(data["billing_type"]).strip()
        if bt in ("recibo", "nf", "cartao", "nf_cartao"):
            order.billing_type = bt
    for field in ("payment_method", "payment_terms", "obs", "celular"):
        if field in data:
            setattr(order, field, data[field] or "")
    # Operational fields
    for field in ("driver_name", "driver_phone", "vehicle_model", "vehicle_plate",
                  "pickup_location", "dropoff_location", "passenger_name", "passenger_phone",
                  "flight_number", "vehicle_description"):
        if field in data:
            setattr(order, field, data[field] or "")
    if "pax_count" in data:
        try:
            order.pax_count = int(data["pax_count"]) if data["pax_count"] else None
        except (ValueError, TypeError):
            pass
    db.session.commit()


def update_adjustments(order: Order, data: dict) -> None:
    """Atualiza desconto, frete e outros custos."""
    order.discount_type      = data.get("discount_type", "R$") or "R$"
    order.discount_value     = _parse_float(data.get("discount_value", 0))
    order.freight_amount     = _parse_float(data.get("freight_amount", 0))
    order.other_costs_amount = _parse_float(data.get("other_costs_amount", 0))
    order.other_costs_label  = data.get("other_costs_label", "") or ""
    if "usd_rate" in data:
        rate = _parse_float(data.get("usd_rate", 0))
        order.usd_rate = rate if rate and rate > 0 else None
    # Política de cancelamento no PDF (checkbox na tela do SO)
    if "include_cancel_policy" in data:
        order.include_cancel_policy = data.get("include_cancel_policy") == "1"
    # Serviços inclusos selecionados p/ PDF (checkboxes na tela do SO)
    _inclusions = data.get("_inclusions")
    if _inclusions is not None:
        import json as _json
        from ..models.quote import DEFAULT_INCLUSIONS as _DI
        _sel = set(_inclusions)
        order.inclusions_json = _json.dumps(
            [{"text_pt": d["text_pt"], "text_en": d["text_en"]}
             for d in _DI if d.get("group") == "incluso" and d["text_pt"] in _sel],
            ensure_ascii=False)
    margin_service.recalculate_order(order)
    db.session.commit()


def update_payment_inline(payment: OrderPayment, data: dict) -> None:
    """Atualiza parcela inline (data vencimento, notas, valor)."""
    if data.get("due_date"):
        try:
            payment.due_date = date.fromisoformat(str(data["due_date"]))
        except (ValueError, TypeError):
            pass
    if "notes" in data:
        payment.notes = data["notes"] or ""
    amount_changed = False
    if data.get("amount"):
        new_amount = _parse_float(data["amount"])
        if abs(new_amount - (payment.amount or 0)) > 0.001:
            payment.amount = new_amount
            amount_changed = True
    db.session.commit()
    # Sincroniza o lançamento financeiro pendente quando o valor muda
    if amount_changed and not payment.is_paid:
        try:
            from ..models.financial import FinancialRecord
            _ref = f"order_payment:{payment.id}"
            fr = FinancialRecord.query.filter_by(
                company_id=payment.order.company_id, reference=_ref
            ).first()
            if fr and fr.status != "pago":
                fr.amount = payment.amount or 0
                db.session.commit()
        except Exception:
            db.session.rollback()


# ─────────────────────────────────────────────────────────────────────────────
# Transições de status
# ─────────────────────────────────────────────────────────────────────────────

def open_order(order: Order, user_id: int) -> None:
    if order.status != "novo":
        raise ValueError(f"Não é possível abrir pedido com status '{order.status}'")
    order.status    = "aberto"
    order.opened_at = now_br()
    order.opened_by = user_id
    db.session.commit()


def faturar(order: Order, data: dict, user_id: int) -> None:
    if order.status != "aberto":
        raise ValueError(f"Não é possível faturar pedido com status '{order.status}'")
    order.status          = "faturado"
    order.invoice_number  = data.get("invoice_number", "") or ""
    order.invoiced_at     = now_br()
    order.invoiced_by     = user_id
    if data.get("invoice_due_date"):
        try:
            order.invoice_due_date = date.fromisoformat(str(data["invoice_due_date"]))
        except (ValueError, TypeError):
            pass
    margin_service.recalculate_order(order)
    _sync_order_pending_financials(order)
    # Regra 10/2026: faturar NÃO conclui por pagamento — conclusão somente
    # pela regra (_should_complete: datas passadas OU agenda concluída)
    if _should_complete(order):
        order.status    = "concluido"
        order.closed_at = now_br()
    db.session.commit()


def fechar(order: Order, user_id: int) -> None:
    if order.status not in ("faturado", "aberto"):
        raise ValueError(f"Não é possível fechar pedido com status '{order.status}'")
    order.status    = "concluido"
    order.closed_at = now_br()
    order.closed_by = user_id
    margin_service.recalculate_order(order)
    db.session.commit()


def cancel(order: Order, reason: str, user_id: int) -> None:
    if order.status in ("concluido", "cancelado"):
        raise ValueError(f"Não é possível cancelar pedido com status '{order.status}'")
    if order.payments and all(p.is_paid for p in order.payments):
        raise ValueError("Não é possível cancelar pedido com todas as parcelas pagas")
    if not (reason or "").strip():
        raise ValueError("Informe o motivo do cancelamento")

    order.status        = "cancelado"
    order.cancelled_at  = now_br()
    order.cancelled_by  = user_id
    order.cancel_reason = reason.strip()

    # Cancela FinancialRecords vinculados às parcelas do pedido
    from ..models.financial import FinancialRecord
    payment_refs = [f"order_payment:{p.id}" for p in order.payments]
    if payment_refs:
        frs = FinancialRecord.query.filter(
            FinancialRecord.company_id == order.company_id,
            FinancialRecord.deleted_at.is_(None),
            FinancialRecord.status.notin_(("cancelado", "pago")),
            FinancialRecord.reference.in_(payment_refs),
        ).all()
        for fr in frs:
            fr.status = "cancelado"

    # Cancela AccountReceivable vinculados ao orçamento
    if order.quote_id:
        from ..models.financial import AccountReceivable
        ars = AccountReceivable.query.filter_by(
            company_id=order.company_id,
            quote_id=order.quote_id,
            status="pendente",
        ).all()
        for ar in ars:
            ar.status = "cancelado"

    # Cascade para POs — Option A: cancela POs canceláveis, pula os demais (log de auditoria)
    from . import purchase_order_service as _pos
    from ..utils.audit import log_activity as _log
    _CANCELLABLE = ("rascunho", "aberto", "enviado", "aprovado")
    for po in order.purchase_orders:
        if po.status in _CANCELLABLE:
            _pos.cancel(po, user_id, reason=f"Cascade SO {order.number}: {reason.strip()}")
            _log("purchase_order", po.id, po.company_id,
                 f"Cancelada por cascade — SO {order.number}", user_id)
        else:
            _log("purchase_order", po.id, po.company_id,
                 f"PO {po.number} em status '{po.status}' — cancelamento manual necessário "
                 f"(SO {order.number} cancelado)", user_id)

    margin_service.recalculate_order(order)
    # Nota: db.session.commit() é responsabilidade da rota (não do serviço)


def reabrir(order: Order, user_id: int) -> None:
    """Reabre um pedido faturado, desde que sem impacto financeiro.

    Bloqueia a reabertura se houver:
    - Parcelas já pagas (exige estorno primeiro)
    - Lançamentos financeiros vinculados (exige cancelamento primeiro)
    """
    if order.status not in ("faturado", "concluido"):
        raise ValueError(f"Somente pedidos faturados ou concluídos podem ser reabertos (status atual: '{order.status}')")
    # Validação financeira
    if order.payments:
        paid = [p for p in order.payments if p.is_paid]
        if paid:
            raise ValueError(
                f"Existe(m) {len(paid)} parcela(s) já paga(s). "
                "Estorne os recebimentos antes de reabrir o pedido."
            )
    # Verifica lançamentos financeiros vinculados (apenas os pagos bloqueiam)
    from ..models.financial import FinancialRecord
    refs = [f"order_payment:{p.id}" for p in order.payments]
    if refs:
        fr_count = FinancialRecord.query.filter(
            FinancialRecord.reference.in_(refs),
            FinancialRecord.status == "pago",
            FinancialRecord.deleted_at.is_(None),
        ).count()
        if fr_count > 0:
            raise ValueError(
                f"Existe(m) {fr_count} lançamento(s) financeiro(s) pago(s) vinculado(s). "
                "Estorne os recebimentos antes de reabrir o pedido."
            )
    order.status         = "aberto"
    order.reopened_at    = now_br()
    order.reopened_by    = user_id
    order.invoiced_at    = None
    order.invoice_number = ""
    order.invoice_due_date = None
    db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
# Pagamentos / Parcelas
# ─────────────────────────────────────────────────────────────────────────────

def generate_payments(order: Order, custom_total: float = None) -> list:
    """Gera parcelas baseado em payment_terms.

    Modo ADD (custom_total fornecido): acrescenta UMA parcela do valor informado
    sem apagar as parcelas não-pagas existentes.  O saldo restante fica em
    aberto para o usuário agendar manualmente quando quiser.

    Modo REGENERAR (sem custom_total): apaga todas as não-pagas e recria com
    base no prazo de pagamento aplicado sobre o saldo (total − já pago).
    """
    today = now_br().date()

    # Regra 10/2026: não gera contas sem forma de pagamento e parcelamento
    if not (order.payment_method or "").strip():
        raise ValueError("Selecione a forma de pagamento antes de gerar as contas.")
    if not (order.payment_terms or "").strip():
        raise ValueError("Selecione o parcelamento antes de gerar as contas.")

    # ── ADD MODE ────────────────────────────────────────────────────────────
    if custom_total is not None:
        existing      = list(order.payments)
        amount_to_add = round(custom_total, 2)
        if amount_to_add < 0.01:
            return []
        next_no = max((p.installment_no for p in existing), default=0) + 1
        pmt = OrderPayment(
            order_id       = order.id,
            installment_no = next_no,
            due_date       = today,
            amount         = amount_to_add,
            paid_amount    = 0,
            payment_method = (order.payment_method or "").strip() or None,
            payment_terms  = (order.payment_terms or "").strip() or None,
        )
        db.session.add(pmt)
        db.session.flush()
        return [pmt]

    # ── REGENERATE MODE ──────────────────────────────────────────────────────
    paid_pmts = [p for p in order.payments if p.is_paid]
    unpaid    = [p for p in order.payments if not p.is_paid]
    # Causa raiz (10/2026): descarta os espelhos financeiros PENDENTES das
    # parcelas que serão removidas — evita lançamentos órfãos duplicados
    if unpaid:
        from .financial_service import void_payment_financial_records
        void_payment_financial_records(unpaid, "order_payment")
    for p in unpaid:
        db.session.delete(p)
    db.session.flush()

    already_paid = sum(p.paid_amount or 0 for p in paid_pmts)
    remaining    = round(order.computed_total - already_paid, 2)
    terms_upper  = (order.payment_terms or "").upper().strip()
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
            (next_no,     today,                             half),
            (next_no + 1, today + timedelta(days=30),        remaining - half),
        ]
    elif "DIAS" in terms_upper:
        installments = [(next_no, today + timedelta(days=defer_days), remaining)]
    else:
        installments = [(next_no, today, remaining)]

    created = []
    for no, due, amount in installments:
        pmt = OrderPayment(
            order_id       = order.id,
            installment_no = no,
            due_date       = due,
            amount         = amount,
            paid_amount    = 0,
            payment_method = (order.payment_method or "").strip() or None,
            payment_terms  = (order.payment_terms or "").strip() or None,
        )
        db.session.add(pmt)
        created.append(pmt)

    db.session.flush()
    return created


def duplicate_item(item: OrderItem) -> OrderItem:
    """Duplica um item do pedido, inserindo abaixo do original."""
    new_item = OrderItem(
        order_id            = item.order_id,
        service_id          = item.service_id,
        category_id         = item.category_id,
        description         = item.description,
        vehicle_description = item.vehicle_description,
        quantity            = item.quantity,
        unit_price          = item.unit_price,
        discount_value      = item.discount_value or 0,
        total_price         = item.total_price,
        sort_order          = (item.sort_order or 0) + 1,
        driver_name         = item.driver_name,
        state_code          = item.state_code,
        ref_note            = item.ref_note,
        service_date        = item.service_date,
        service_time        = item.service_time,
    )
    # Shift sort_order of items below
    order = item.order
    existing = list(order.items)
    for i in existing:
        if i.sort_order is not None and i.sort_order > (item.sort_order or 0):
            i.sort_order += 1
    db.session.add(new_item)
    db.session.flush()
    # Recalcula direto do banco — a coleção já carregada não contém o novo item
    order.total_amount = round(
        sum(i.total_price or 0 for i in OrderItem.query.filter_by(order_id=order.id).all()), 2
    )
    db.session.commit()
    return new_item


def reorder_items(order: Order, item_ids: list[int]) -> None:
    """Atualiza sort_order dos itens conforme a ordem da lista recebida."""
    for idx, item_id in enumerate(item_ids):
        item = next((i for i in order.items if i.id == item_id), None)
        if item:
            item.sort_order = idx
    db.session.commit()


def add_payment(order: Order, data: dict) -> OrderPayment:
    next_no = max((p.installment_no for p in order.payments), default=0) + 1
    due = None
    if data.get("due_date"):
        try:
            due = date.fromisoformat(str(data["due_date"]))
        except (ValueError, TypeError):
            pass
    pmt = OrderPayment(
        order_id       = order.id,
        installment_no = next_no,
        due_date       = due,
        amount         = _parse_float(data.get("amount", 0)),
        notes          = data.get("notes", "") or "",
        paid_amount    = 0,
    )
    db.session.add(pmt)
    db.session.commit()
    return pmt


def delete_payment(payment: OrderPayment) -> None:
    if payment.is_paid:
        raise ValueError("Não é possível excluir parcela já paga")
    # Anula o espelho financeiro PENDENTE antes de excluir — evita lançamento órfão
    from .financial_service import void_payment_financial_records
    void_payment_financial_records([payment], "order_payment")
    db.session.delete(payment)
    db.session.commit()


def _should_complete(order: Order) -> bool:
    """Regra de conclusão automática (10/2026): o pedido conclui SOMENTE se
    faturado E todas as parcelas pagas cobrindo o total E (todas as datas
    dos serviços já passaram OU todos os serviços concluídos na agenda).
    Baixa total NÃO conclui mais por si só — apenas mantém 'faturado'."""
    if order.status != "faturado":
        return False
    if not order.payments or not all(p.is_paid for p in order.payments):
        return False
    total_paid = sum(p.paid_amount or 0 for p in order.payments)
    if total_paid < (order.computed_total or 0):
        return False
    if not order.items:
        return True
    today = now_br().date()
    # condição A: datas dos serviços já passaram
    if all(not it.service_date or it.service_date <= today for it in order.items):
        return True
    # condição B: todos os serviços concluídos na agenda (por item)
    return all(getattr(it, "op_completed_at", None) is not None
               for it in order.items)


def baixa(payment: OrderPayment, paid_amount: float, user_id: int, paid_date: date | None = None) -> None:
    """Liquida (parcial ou total) uma parcela de Order — Etapa 10D.

    SEMÂNTICA INCREMENTAL: `paid_amount` é SOMADO ao já recebido
    (nunca sobrescreve). Ex.: parcela 1.300 → baixa 500 → saldo 800 →
    baixa 800 → total 1.300 (pago). Baixa acima do saldo restante é
    rejeitada; parcela já quitada é rejeitada (idempotência/retry).

    Toda a operação é atômica: o pagamento, o espelho financeiro,
    o recálculo de margem e o sync de parcelas pendentes são commitados
    juntos. Se qualquer etapa falhar, nada persiste.
    """
    if paid_amount <= 0:
        raise ValueError("Valor do recebimento deve ser maior que zero.")
    if payment.is_paid:
        raise ValueError("Parcela já quitada — recebimento não registrado.")
    new_total = round((payment.paid_amount or 0.0) + float(paid_amount), 2)
    if new_total > round(payment.amount or 0.0, 2) + 0.005:
        saldo = round((payment.amount or 0.0) - (payment.paid_amount or 0.0), 2)
        raise ValueError(f"Valor excede o saldo restante da parcela (R$ {saldo:.2f}).")

    _paid_date = paid_date if paid_date else now_br().date()
    _now = now_br()
    _paid_at = _now.replace(year=_paid_date.year, month=_paid_date.month, day=_paid_date.day)
    payment.paid_amount = new_total  # acumulado — nunca sobrescreve
    payment.paid_at     = _paid_at
    payment.paid_by     = user_id

    order = payment.order

    margin_service.recalculate_order(order)

    # Regra 10/2026: baixa total NÃO conclui — mantém 'faturado'; a conclusão
    # só acontece pela regra (_should_complete)
    if _should_complete(order):
        order.status    = "concluido"
        order.closed_at = now_br()

    # Espelho financeiro — criado ANTES do commit para atomicidade.
    # FR por parcela reflete o TOTAL acumulado recebido (histórico de cada
    # recebimento fica no audit_log).
    _sync_payment_financial_record(payment, order, _paid_date, new_total)
    _sync_order_pending_financials(order)

    db.session.commit()


def _sync_payment_financial_record(payment: OrderPayment, order, paid_date, paid_amount) -> None:
    """Cria/atualiza o FinancialRecord de uma parcela paga (receita).

    Chamado ANTES do commit principal para garantir atomicidade.
    """
    from ..models.financial import FinancialRecord
    _ref = f"order_payment:{payment.id}"
    fr = FinancialRecord.query.filter_by(
        company_id=order.company_id, reference=_ref
    ).filter(FinancialRecord.deleted_at.is_(None)).first()
    if fr:
        fr.amount        = paid_amount
        fr.paid_date     = paid_date
        fr.emission_date = order.emission_date
        fr.status        = "pago"
    else:
        total_inst = len(order.payments)
        db.session.add(FinancialRecord(
            company_id     = order.company_id,
            type           = "revenue",
            category       = "receita_servico",
            description    = f"{order.number} — parcela {payment.installment_no}/{total_inst}",
            amount         = paid_amount,
            status         = "pago",
            payment_method = order.payment_method or "",
            emission_date  = order.emission_date,
            paid_date      = paid_date,
            reference      = _ref,
        ))


def _sync_order_pending_financials(order: Order) -> None:
    """Cria/atualiza lançamentos pendentes de receita para parcelas em aberto do SO.

    Não faz rollback — o caller gerencia a transação.
    """
    from ..models.financial import FinancialRecord
    total_inst = len(order.payments)
    for p in order.payments:
        if p.is_paid:
            continue
        _ref = f"order_payment:{p.id}"
        fr = FinancialRecord.query.filter_by(
            company_id=order.company_id, reference=_ref
        ).filter(FinancialRecord.deleted_at.is_(None)).first()
        if fr and fr.status != "pago":
            fr.type           = "revenue"
            fr.category       = "receita_servico"
            fr.description    = f"{order.number} — parcela {p.installment_no}/{total_inst}"
            fr.amount         = p.amount or 0
            fr.status         = "pendente"
            fr.payment_method = order.payment_method or ""
            fr.emission_date  = order.emission_date
            fr.due_date       = p.due_date
            fr.paid_date      = None
        elif not fr:
            db.session.add(FinancialRecord(
                company_id     = order.company_id,
                type           = "revenue",
                category       = "receita_servico",
                description    = f"{order.number} — parcela {p.installment_no}/{total_inst}",
                amount         = p.amount or 0,
                status         = "pendente",
                payment_method = order.payment_method or "",
                emission_date  = order.emission_date,
                due_date       = p.due_date,
                reference      = _ref,
            ))


# ─────────────────────────────────────────────────────────────────────────────
# Helpers internos
# ─────────────────────────────────────────────────────────────────────────────

def _item_total(item) -> float:
    """Total do item com desconto: (unit * qtd) - desconto, nunca negativo."""
    return max(0.0, round((item.unit_price or 0) * (item.quantity or 1)
                          - (item.discount_value or 0), 2))


def _parse_float(value) -> float:
    try:
        return parse_brl(value)
    except (TypeError, ValueError):
        return 0.0


def update_item_discounts(order: Order, data: dict) -> None:
    """Salva os descontos por item vindos dos inputs inline da tabela
    (item_discount_<id>) e recalcula o total de cada item e do pedido."""
    for item in order.items:
        key = f"item_discount_{item.id}"
        if key in data:
            item.discount_value = _parse_float(data.get(key, 0))
            item.total_price = _item_total(item)
    order.total_amount = sum(i.total_price or 0 for i in order.items)


def _parse_item_pickup_datetime(data: dict):
    date_str = (data.get("op_pickup_date") or "").strip()
    time_str = (data.get("op_pickup_time") or "").strip()
    if not date_str:
        return None
    try:
        return datetime.fromisoformat(f"{date_str}T{time_str or '00:00'}")
    except (TypeError, ValueError):
        return None


def _sync_po_items_from_order_item(item: OrderItem) -> None:
    """Replica os DADOS OPERACIONAIS do item da SO nos itens VINCULADOS
    das POs ativas (bidirecional SO<->PO).

    O casamento é pelo vínculo estável so_item_id gravado na criação da
    PO — nunca por posição. Itens de PO sem vínculo (legados, avulsos,
    duplicados) não sincronizam em nenhuma direção. POs excluídas e
    canceladas ficam de fora. Última alteração vence."""
    from ..models.purchase_order import PurchaseOrder
    pos = (PurchaseOrder.query
           .filter_by(order_id=item.order_id, deleted_at=None)
           .filter(PurchaseOrder.status.notin_(["excluido", "cancelado"]))
           .all())
    for po in pos:
        for poi in po.items:
            if poi.so_item_id != item.id:
                continue
            # A PO não tem coluna op_service: o campo "Serviço" operacional
            # da PO é a description — espelha o op_service do SO
            poi.description         = item.op_service or item.description or ""
            poi.vehicle_description = item.vehicle_description or ""
            poi.service_date        = item.service_date
            poi.service_time        = item.service_time
            poi.op_pickup_datetime  = item.op_pickup_datetime
            poi.op_pickup_location  = item.op_pickup_location or ""
            poi.op_dropoff_location = item.op_dropoff_location or ""
            poi.op_passenger_name   = item.op_passenger_name or ""
            poi.op_passenger_phone  = item.op_passenger_phone or ""
            poi.op_flight_number    = item.op_flight_number or ""
            poi.op_pax_count        = getattr(item, 'op_pax_count', None)
            # op_notes NÃO sincroniza (observações são independentes por documento)
            poi.op_driver_name      = item.op_driver_name or ""
            poi.op_driver_phone     = item.op_driver_phone or ""
            poi.op_vehicle_model    = item.op_vehicle_model or ""
            poi.op_vehicle_plate    = item.op_vehicle_plate or ""


# ─────────────────────────────────────────────────────────────────────────────
# Itens do pedido
# ─────────────────────────────────────────────────────────────────────────────

def add_item(order: Order, data: dict) -> OrderItem:
    qty    = max(1, int(data.get("quantity") or 1))
    price  = _parse_float(data.get("unit_price", 0))
    svc_id = int(data["service_id"]) if data.get("service_id") else None
    cat_id = int(data["category_id"]) if data.get("category_id") else None
    desc   = data.get("description", "") or ""
    if svc_id and not desc:
        from ..models.service import Service
        svc = db.session.get(Service, svc_id)
        if svc:
            desc = svc.name
    # Parse service_date / service_time vindos do formulário
    from datetime import date as _date, time as _tm, datetime as _dt
    svc_date_str = (data.get("service_date") or "").strip()
    svc_time_str = (data.get("service_time") or "").strip()
    svc_date = _date.fromisoformat(svc_date_str) if svc_date_str else None
    svc_time = _tm.fromisoformat(svc_time_str)   if svc_time_str else None
    disc   = _parse_float(data.get("discount", 0))
    item = OrderItem(
        order_id            = order.id,
        service_id          = svc_id,
        category_id         = cat_id,
        description         = desc,
        ref_note            = data.get("ref_note", "") or "",
        vehicle_description = data.get("vehicle_description", "") or "",
        driver_name         = data.get("driver_type", "") or "",
        quantity            = qty,
        discount_value      = disc,
        unit_price          = price,
        sort_order          = max((i.sort_order or 0 for i in order.items), default=0) + 1,
        service_date        = svc_date,
        service_time        = svc_time,
    )
    db.session.add(item)
    db.session.flush()
    # Auto-preenche op_pickup_datetime a partir da data/hora informada
    if svc_date:
        t = svc_time if svc_time else _tm(0, 0)
        item.op_pickup_datetime = _dt.combine(svc_date, t)
    item.total_price = _item_total(item)
    db.session.flush()
    db.session.expire(order, ['items'])  # força reload para incluir o novo item no total
    order.total_amount = sum(i.total_price or 0 for i in order.items)
    margin_service.recalculate_order(order)
    db.session.commit()
    return item


def update_item(item: OrderItem, data: dict) -> None:
    """Atualiza quantidade, valor unitário, categoria, motorista e data/hora
    de um item do pedido (o usuário pode alterar data/hora quando quiser)."""
    from datetime import date as _date, time as _time
    raw_qty   = data.get("quantity", "")
    raw_price = data.get("unit_price", "")
    if raw_qty:
        item.quantity = max(1, int(raw_qty))
    if raw_price:
        item.unit_price = _parse_float(raw_price)
    if "discount" in data:
        item.discount_value = _parse_float(data.get("discount", 0))
    if "category_id" in data:
        cid = data.get("category_id")
        item.category_id = int(cid) if cid and str(cid).strip() else None
    if "driver_name" in data:
        item.driver_name = (data.get("driver_name") or "").strip() or None
    if "description" in data:
        item.description = (data.get("description") or "").strip()
        # O texto do serviço editado vale TAMBÉM para os dados operacionais:
        # sem isso, o op_service antigo vence na criação da PO vinculada e
        # no link/PDF da agenda (texto desatualizado)
        item.op_service = item.description or None
    if "vehicle_description" in data:
        item.vehicle_description = (data.get("vehicle_description") or "").strip() or None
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
        # Data/hora do servico alterada: replica no pickup do item e nos itens
        # espelhados das POs ativas (bidirecional SO<->PO).
        if item.service_date:
            from datetime import datetime as _dt
            t = item.service_time if item.service_time else _time(0, 0)
            item.op_pickup_datetime = _dt.combine(item.service_date, t)
        elif "service_date" in data:
            item.op_pickup_datetime = None
        _sync_po_items_from_order_item(item)
    item.total_price = _item_total(item)
    order = item.order
    order.total_amount = sum(i.total_price or 0 for i in order.items)
    margin_service.recalculate_order(order)
    db.session.commit()


def update_item_operational(item: OrderItem, data: dict, apply_to_all: bool = False) -> None:
    """Atualiza dados operacionais por item; opcionalmente replica para todos os itens da SO."""
    pickup_dt = _parse_item_pickup_datetime(data)

    base_payload = {
        "op_driver_name": data.get("op_driver_name", "") or "",
        "op_driver_phone": data.get("op_driver_phone", "") or "",
        "op_vehicle_model": data.get("op_vehicle_model", "") or "",
        "op_vehicle_plate": data.get("op_vehicle_plate", "") or "",
        "op_pickup_location": data.get("op_pickup_location", "") or "",
        "op_dropoff_location": data.get("op_dropoff_location", "") or "",
        "op_passenger_name": data.get("op_passenger_name", "") or "",
        "op_passenger_phone": data.get("op_passenger_phone", "") or "",
        "op_flight_number": data.get("op_flight_number", "") or "",
        "op_notes": data.get("op_notes", "") or "",
        # Serviço dos dados operacionais — NÃO toca o serviço original do item
        "op_service": data.get("op_service", "") or "",
    }

    targets = item.order.items if apply_to_all else [item]
    for target in targets:
        for field, value in base_payload.items():
            setattr(target, field, value)
            if field == "op_service":
                # Espelha no campo do "editar item" (description) — os dois
                # lugares de edição do serviço ficam sempre iguais
                target.description = value

    # Data/hora do pickup: aplica SOMENTE no item atual — o botão
    # "Aplicar para todos" não substitui data/hora dos demais itens.
    item.op_pickup_datetime = pickup_dt
    if "op_pickup_date" in data or "op_pickup_time" in data:
        # Pickup alterado: replica data/hora no serviço do item da SO
        if pickup_dt:
            item.service_date = pickup_dt.date()
            # Hora em branco: service_time fica None (sentinela p/ agenda
            # mostrar só a data) em vez de gravar 00:00
            time_str = (data.get("op_pickup_time") or "").strip()
            item.service_time = pickup_dt.time() if time_str else None
        elif "op_pickup_date" in data:
            item.service_date = None
            item.service_time = None

    # Espelha TODOS os campos operacionais nos itens VINCULADOS das POs
    # ativas (bidirecional SO<->PO)
    for target in targets:
        _sync_po_items_from_order_item(target)

    db.session.commit()


def delete_item(item: OrderItem) -> None:
    order = item.order
    db.session.delete(item)
    db.session.flush()
    db.session.expire(order, ['items'])  # força reload para excluir o item deletado do total
    order.total_amount = sum(i.total_price or 0 for i in order.items)
    margin_service.recalculate_order(order)
    db.session.commit()
