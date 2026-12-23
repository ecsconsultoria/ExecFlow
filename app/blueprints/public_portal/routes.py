"""Portal público — rotas centralizadas de acesso externo sem login.

https://portal.executivecarsp.com

  /quote/<number>/<token>          RFQ HTML (+ paypal/pix — delegam às views
                                   legadas de public_quotes, sem duplicação)
  /so/<token>?lang=pt|en           PDF do SO (order_pdf)
  /so/schedule/<token>?items=      agenda do SO (so_agenda)
  /po/<token>?lang=pt|en           PDF da PO (purchase_order_pdf)
  /po/schedule/<token>?items=      agenda da PO (po_agenda + check-in)
  /po/schedule/<token>/status      POST — check-in do motorista
  /po/schedule/<token>/revert      POST — reverte status

Tokens de /so e /po são COMPOSTOS: base36(id).assinatura, com HMAC-SHA256
namespacedo "portal:<kind>:<id>" — o id só é confiado depois que a assinatura
do MESMO tipo confere (impede uso cruzado SO<->PO). Nada é armazenado.

As rotas legadas (/q, /so-link, /po-link, /l) permanecem intactas.
"""
import gc
import hmac

from flask import (abort, current_app, make_response, redirect,
                   render_template, request, send_file, url_for)

from . import public_portal_bp
from ...extensions import csrf, db
from ...models.order import Order
from ...models.purchase_order import POItem, PurchaseOrder
from ...models.quote import Quote
from ...services import checkin_service
from ...services.po_agenda import build_agenda_context as build_po_agenda
from ...services.quote_html import public_token
from ...services.so_agenda import build_agenda_context as build_so_agenda
from ...utils import (verify_portal_token, verify_quote_short_token,
                      verify_doc_short_token, verify_signed_items)


def _no_cache(resp):
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


def _portal_id(kind: str, token: str) -> int:
    """Valida o token composto do portal e devolve o id (404 se inválido).

    O id embutido no token NUNCA é confiado sem a assinatura validar."""
    obj_id = verify_portal_token(kind, token, current_app.config["SECRET_KEY"])
    if obj_id is None:
        abort(404)
    return obj_id


def _only_item_ids(valid_ids) -> list[int] | None:
    """Filtro ?items= — mesma regra leniente das rotas legadas."""
    raw = [str(x) for x in request.args.getlist("items") if str(x).strip()]
    if not raw:
        single = request.args.get("item", type=int)
        if single is not None:
            raw = [str(single)]
    if not raw:
        return None
    ids = set()
    for part in raw:
        for tok in part.split(","):
            if tok.strip().isdigit():
                ids.add(int(tok.strip()))
    ids &= set(valid_ids)
    return sorted(ids) if ids else None


# ── Quotation (RFQ) — delega às views legadas (nenhuma lógica duplicada) ────
# O link bonito do portal usa o TOKEN CURTO (8 chars base36):
#   /quote/<number>/<short>            — o token COMPLETO (24 hex) também
#   continua aceito (links antigos). Os retornos do PayPal apontam para a
#   rota legada /q/... (que permanece viva).

def _resolve_quote(number: str, token: str):
    """Resolve o token do RFQ: completo (legado), curto ou seleção ASSINADA.

    Devolve (quote, token_completo, ids_assinados|None). A seleção assinada
    substitui qualquer ?items= da URL (restritiva — não pode ser ampliada)."""
    quote = Quote.query.filter_by(number=number, deleted_at=None).first()
    if quote is None:
        abort(404)
    full = public_token(quote.id)
    if hmac.compare_digest(token, full):
        return quote, full, None
    if verify_quote_short_token(quote.id, token, current_app.config["SECRET_KEY"]):
        return quote, full, None
    if "." in token:
        ids = verify_signed_items("quote", quote.id, token,
                                  current_app.config["SECRET_KEY"],
                                  {it.id for it in quote.items})
        if ids is not None:
            return quote, full, ids
    abort(404)


def _apply_signed_items(ids) -> None:
    """Injeta a seleção assinada em request.args (substitui ?items=)."""
    if ids is None:
        return
    from werkzeug.datastructures import MultiDict
    request.args = MultiDict(request.args)
    request.args.setlist("items", [str(i) for i in ids])


@public_portal_bp.route("/quote/<number>/<token>")
def quote_view(number, token):
    from ..public_quotes.routes import view as _view
    _quote, full, ids = _resolve_quote(number, token)
    _apply_signed_items(ids)
    return _view(number, full)


@public_portal_bp.route("/quote/<number>/<token>/paypal")
def quote_paypal(number, token):
    from ..public_quotes.routes import paypal as _view
    _quote, full, ids = _resolve_quote(number, token)
    _apply_signed_items(ids)
    return _view(number, full)


@public_portal_bp.route("/quote/<number>/<token>/paypal/create-order", methods=["POST"])
@csrf.exempt
def quote_paypal_create_order(number, token):
    from ..public_quotes.routes import paypal_create_order as _view
    _quote, full, ids = _resolve_quote(number, token)
    _apply_signed_items(ids)
    return _view(number, full)


@public_portal_bp.route("/quote/<number>/<token>/paypal/capture", methods=["POST"])
@csrf.exempt
def quote_paypal_capture(number, token):
    from ..public_quotes.routes import paypal_capture as _view
    _quote, full, ids = _resolve_quote(number, token)
    _apply_signed_items(ids)
    return _view(number, full)


@public_portal_bp.route("/quote/<number>/<token>/pix", methods=["POST"])
@csrf.exempt
def quote_pix(number, token):
    from ..public_quotes.routes import pix_create as _view
    _quote, full, ids = _resolve_quote(number, token)
    _apply_signed_items(ids)
    return _view(number, full)


@public_portal_bp.route("/quote/<number>/<token>/pix/<txid>/status")
def quote_pix_status(number, token, txid):
    from ..public_quotes.routes import pix_status as _view
    _quote, full, ids = _resolve_quote(number, token)
    _apply_signed_items(ids)
    return _view(number, full, txid)


# ── Sales Order (SO) ────────────────────────────────────────────────────────

def _so_pdf_response(order_id: int):
    """Resposta do PDF do SO (compartilhada pelos dois formatos de token)."""
    from sqlalchemy.orm import lazyload, selectinload

    lang = request.args.get("lang", "pt")
    if lang not in ("pt", "en"):
        lang = "pt"
    from ...services.order_pdf import generate_order_pdf
    order = (Order.query
             .options(
                 lazyload('*'),
                 selectinload(Order.items),
                 selectinload(Order.payments),
             )
             .populate_existing()
             .filter_by(id=order_id, deleted_at=None)
             .first())
    if order is None:
        abort(404)
    buf = generate_order_pdf(order, lang=lang)
    gc.collect()
    resp = make_response(send_file(buf, mimetype="application/pdf",
                                   download_name=f"{order.number}.pdf",
                                   as_attachment=False, conditional=False))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["ETag"] = ""
    resp.headers["Last-Modified"] = ""
    return resp


def _so_schedule_response(order_id: int, only_ids=None):
    """Resposta da agenda do SO (compartilhada pelos formatos de token)."""
    order = Order.query.filter_by(id=order_id, deleted_at=None).first()
    if order is None:
        abort(404)
    ctx = build_so_agenda(
        order,
        only_item_ids=(only_ids if only_ids is not None
                       else _only_item_ids({it.id for it in order.items})))
    return _no_cache(make_response(render_template("public_so/agenda.html", **ctx)))


@public_portal_bp.route("/so/<token>")
def so_pdf(token):
    """PDF do SO — token composto do portal (links antigos)."""
    return _so_pdf_response(_portal_id("so", token))


@public_portal_bp.route("/so/<number>/<short>")
def so_pdf_pretty(number, short):
    """PDF do SO — link bonito: /so/<number>/<token-curto>."""
    order = Order.query.filter_by(number=number, deleted_at=None).first()
    if order is None or not verify_doc_short_token(
            "so", order.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    return _so_pdf_response(order.id)


@public_portal_bp.route("/so/schedule/<token>")
def so_schedule(token):
    """Agenda do SO (HTML, sem preços) — token composto do portal."""
    return _so_schedule_response(_portal_id("so", token))


@public_portal_bp.route("/so/schedule/<number>/<short>")
def so_schedule_pretty(number, short):
    """Agenda do SO — link bonito: /so/schedule/<number>/<token-curto>.

    Aceita também a seleção ASSINADA: /so/schedule/<number>/<itens>.<sig>
    (à prova de adulteração — qualquer item alterado invalida o link)."""
    order = Order.query.filter_by(number=number, deleted_at=None).first()
    if order is None:
        abort(404)
    if "." in short:
        ids = verify_signed_items("so", order.id, short,
                                  current_app.config["SECRET_KEY"],
                                  {it.id for it in order.items})
        if ids is None:
            abort(404)
        return _so_schedule_response(order.id, only_ids=ids)
    if not verify_doc_short_token(
            "so", order.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    return _so_schedule_response(order.id)


@public_portal_bp.route("/so/pay/<number>/<short>/<int:pmt_id>")
def so_pay_pretty(number, short, pmt_id):
    """Link bonito de pagamento da parcela (PDF do SO) — Cartão via PayPal."""
    order = Order.query.filter_by(number=number, deleted_at=None).first()
    if order is None or not verify_doc_short_token(
            "so", order.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    from ..public_so.routes import pay as _pay
    from ...services.so_agenda import so_token
    return _pay(order.id, so_token(order.id), pmt_id)


@public_portal_bp.route("/so/pay/<number>/<short>/<int:pmt_id>/done")
def so_pay_done_pretty(number, short, pmt_id):
    """Retorno do PayPal pelo link bonito — captura e baixa da parcela."""
    order = Order.query.filter_by(number=number, deleted_at=None).first()
    if order is None or not verify_doc_short_token(
            "so", order.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    from ..public_so.routes import pay_done as _pay_done
    from ...services.so_agenda import so_token
    return _pay_done(order.id, so_token(order.id), pmt_id)


# ── Purchase Order (PO) ─────────────────────────────────────────────────────

def _po_pdf_response(po_id: int):
    """Resposta do PDF da PO (compartilhada pelos dois formatos de token)."""
    from sqlalchemy.orm import joinedload, lazyload, selectinload

    lang = request.args.get("lang", "pt")
    if lang not in ("pt", "en"):
        lang = "pt"
    from ...services.purchase_order_pdf import generate_po_pdf
    po = (PurchaseOrder.query
          .options(
              lazyload('*'),
              joinedload(PurchaseOrder.company).lazyload('*'),
              joinedload(PurchaseOrder.supplier).lazyload('*'),
              joinedload(PurchaseOrder.order).lazyload('*'),
              joinedload(PurchaseOrder.service_order).lazyload('*'),
              selectinload(PurchaseOrder.items),
          )
          .filter_by(id=po_id, deleted_at=None)
          .filter(PurchaseOrder.status != "excluido")
          .first())
    if po is None:
        abort(404)
    buf = generate_po_pdf(po, lang=lang)
    buf.seek(0)
    gc.collect()
    resp = make_response(send_file(buf, mimetype="application/pdf",
                                   download_name=f"{po.number}.pdf",
                                   as_attachment=False, conditional=False))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


def _po_schedule_response(po_id: int, status_url: str, revert_url: str,
                          only_ids=None):
    """Resposta da agenda da PO com o check-in apontando para as rotas do
    formato de token usado (composto ou curto)."""
    po = PurchaseOrder.query.filter_by(id=po_id, deleted_at=None).first()
    if po is None:
        abort(404)
    ctx = build_po_agenda(
        po,
        only_item_ids=(only_ids if only_ids is not None
                       else _only_item_ids({it.id for it in po.items})))
    ctx["status_url"] = status_url
    ctx["revert_url"] = revert_url
    return _no_cache(make_response(render_template("public_so/agenda.html", **ctx)))


@public_portal_bp.route("/po/<token>")
def po_pdf(token):
    """PDF da PO — token composto do portal (links antigos)."""
    return _po_pdf_response(_portal_id("po", token))


@public_portal_bp.route("/po/<number>/<short>")
def po_pdf_pretty(number, short):
    """PDF da PO — link bonito: /po/<number>/<token-curto>."""
    po = PurchaseOrder.query.filter_by(number=number, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None or not verify_doc_short_token(
            "po", po.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    return _po_pdf_response(po.id)


@public_portal_bp.route("/po/schedule/<token>")
def po_schedule(token):
    """Agenda da PO (HTML + check-in do motorista) — token composto."""
    po_id = _portal_id("po", token)
    return _po_schedule_response(
        po_id,
        url_for("public_portal.po_status", token=token),
        url_for("public_portal.po_revert", token=token))


@public_portal_bp.route("/po/schedule/<number>/<short>")
def po_schedule_pretty(number, short):
    """Agenda da PO — link bonito: /po/schedule/<number>/<token-curto>.

    Aceita também a seleção ASSINADA: /po/schedule/<number>/<itens>.<sig>
    (à prova de adulteração — qualquer item alterado invalida o link)."""
    po = PurchaseOrder.query.filter_by(number=number, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    status_url = url_for("public_portal.po_status_pretty", number=number, short=short)
    revert_url = url_for("public_portal.po_revert_pretty", number=number, short=short)
    if "." in short:
        ids = verify_signed_items("po", po.id, short,
                                  current_app.config["SECRET_KEY"],
                                  {it.id for it in po.items})
        if ids is None:
            abort(404)
        return _po_schedule_response(po.id, status_url, revert_url, only_ids=ids)
    if not verify_doc_short_token(
            "po", po.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    return _po_schedule_response(po.id, status_url, revert_url)


def _get_portal_po_item(po_id: int) -> POItem:
    """Item da PO do POST de check-in — precisa pertencer à PO do token."""
    item = POItem.query.filter_by(
        id=request.form.get("item_id", type=int), po_id=po_id).first()
    if item is None:
        abort(404)
    return item


@public_portal_bp.route("/po/schedule/<token>/status", methods=["POST"])
@csrf.exempt
def po_status(token):
    """Check-in do motorista: aplica um novo status ao item.

    Acesso público protegido pelo próprio token (mesmo mecanismo da rota
    legada /po-link); o token é validado antes de qualquer escrita.
    Avanço UM por UM e edição até 23:59 do dia do serviço."""
    po_id = _portal_id("po", token)
    item = _get_portal_po_item(po_id)
    new_status = (request.form.get("status") or "").strip()
    if (checkin_service.checkin_editable(item)
            and checkin_service.allowed_transition(
                getattr(item, "op_driver_status", None) or "", new_status)):
        try:
            checkin_service.apply_status(item, new_status)
        except ValueError:
            abort(400)
    return redirect(url_for("public_portal.po_schedule", token=token))


@public_portal_bp.route("/po/schedule/<token>/revert", methods=["POST"])
@csrf.exempt
def po_revert(token):
    """Check-in do motorista: volta ao status anterior (também remove o
    No Show; bloqueado após 23:59 do dia do serviço)."""
    po_id = _portal_id("po", token)
    item = _get_portal_po_item(po_id)
    if checkin_service.checkin_editable(item):
        if (getattr(item, "op_driver_status", None) or "") == "no_show":
            checkin_service.remove_no_show(item)
        else:
            checkin_service.revert_status(item)
    return redirect(url_for("public_portal.po_schedule", token=token))


def _po_by_short(number: str, short: str):
    """PO do link bonito (404 se número/token-curto inválidos).

    Token com "." = seleção ASSINADA: devolve também os ids assinados —
    o check-in fica restrito aos itens da seleção."""
    po = PurchaseOrder.query.filter_by(number=number, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    if "." in short:
        ids = verify_signed_items("po", po.id, short,
                                  current_app.config["SECRET_KEY"],
                                  {it.id for it in po.items})
        if ids is None:
            abort(404)
        return po, set(ids)
    if not verify_doc_short_token(
            "po", po.id, short, current_app.config["SECRET_KEY"]):
        abort(404)
    return po, None


def _get_portal_po_item(po_id: int, allowed: set[int] | None = None) -> POItem:
    """Item da PO do POST de check-in — precisa pertencer à PO do token e,
    quando o link tem seleção assinada, estar na seleção."""
    item = POItem.query.filter_by(
        id=request.form.get("item_id", type=int), po_id=po_id).first()
    if item is None:
        abort(404)
    if allowed is not None and item.id not in allowed:
        abort(404)
    return item


@public_portal_bp.route("/po/schedule/<number>/<short>/motorista", methods=["GET", "POST"])
@csrf.exempt
def po_driver_form(number, short):
    """Formulário público para o FORNECEDOR preencher os dados do motorista
    (nome, telefone, veículo e placa) — adianta o processo antes da
    confirmação. Grava nos itens da PO do escopo do link (todos ou os da
    seleção assinada) e espelha nos itens VINCULADOS do SO.

    Mesmo token da agenda; edição até 23:59 do dia do serviço (itens
    vencidos ficam de fora); PO excluída/cancelada -> 404."""
    from ...services.purchase_order_service import _sync_order_item_from_po_item

    po = PurchaseOrder.query.filter_by(number=number, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    if "." in short:
        ids = verify_signed_items("po", po.id, short,
                                  current_app.config["SECRET_KEY"],
                                  {it.id for it in po.items})
        if ids is None:
            abort(404)
        items = [it for it in po.items if it.id in ids]
    else:
        if not verify_doc_short_token(
                "po", po.id, short, current_app.config["SECRET_KEY"]):
            abort(404)
        items = list(po.items)
    if not items:
        abort(404)
    editable = [it for it in items if checkin_service.checkin_editable(it)]
    saved = False
    if request.method == "POST" and editable:
        nome = (request.form.get("driver_name") or "").strip()
        telefone = (request.form.get("driver_phone") or "").strip()
        veiculo = (request.form.get("vehicle_model") or "").strip()
        placa = (request.form.get("vehicle_plate") or "").strip()
        for it in editable:
            it.op_driver_name    = nome
            it.op_driver_phone   = telefone
            it.op_vehicle_model  = veiculo
            it.op_vehicle_plate  = placa
            _sync_order_item_from_po_item(it)
        db.session.commit()
        saved = True
    first = editable[0] if editable else items[0]
    ctx = {
        "po_number": po.number,
        "driver_name": first.op_driver_name or "",
        "driver_phone": first.op_driver_phone or "",
        "vehicle_model": first.op_vehicle_model or "",
        "vehicle_plate": first.op_vehicle_plate or "",
        "editable": bool(editable),
        "n_items": len(items),
        "saved": saved,
    }
    return _no_cache(make_response(
        render_template("public_so/driver_form.html", **ctx)))


@public_portal_bp.route("/po/schedule/<number>/<short>/status", methods=["POST"])
@csrf.exempt
def po_status_pretty(number, short):
    """Check-in do motorista — link bonito (token curto validado antes).

    Regras: avanço UM por UM na ordem da linha do tempo e edição somente
    até 23:59 do dia do serviço (violações são ignoradas com redirect)."""
    po, allowed = _po_by_short(number, short)
    item = _get_portal_po_item(po.id, allowed)
    new_status = (request.form.get("status") or "").strip()
    if (checkin_service.checkin_editable(item)
            and checkin_service.allowed_transition(
                getattr(item, "op_driver_status", None) or "", new_status)):
        try:
            checkin_service.apply_status(item, new_status)
        except ValueError:
            abort(400)
    return redirect(url_for("public_portal.po_schedule_pretty", number=number, short=short))


@public_portal_bp.route("/po/schedule/<number>/<short>/revert", methods=["POST"])
@csrf.exempt
def po_revert_pretty(number, short):
    """Check-in do motorista: volta ao status anterior — link bonito
    (também remove o No Show; bloqueado após 23:59 do dia do serviço)."""
    po, allowed = _po_by_short(number, short)
    item = _get_portal_po_item(po.id, allowed)
    if checkin_service.checkin_editable(item):
        if (getattr(item, "op_driver_status", None) or "") == "no_show":
            checkin_service.remove_no_show(item)
        else:
            checkin_service.revert_status(item)
    return redirect(url_for("public_portal.po_schedule_pretty", number=number, short=short))
