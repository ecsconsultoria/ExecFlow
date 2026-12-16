"""Agenda pública da PO — link tokenizado SEM preços, com dados operacionais.

Renderiza o MESMO template da agenda do SO (public_so/agenda.html) com o
contexto da PO: itens op_* com fallback nos campos globais da PO.
Inclui o check-in do motorista (status da viagem + revert) via POST.
"""
import gc
import hmac

from flask import abort, make_response, redirect, render_template, request, send_file, url_for

from . import public_po_bp
from ...extensions import csrf
from ...models.purchase_order import POItem, PurchaseOrder
from ...services import checkin_service
from ...services.po_agenda import build_agenda_context, po_token


def _get_po_item(po_id: int, token: str) -> POItem:
    po = PurchaseOrder.query.filter_by(id=po_id, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    if not hmac.compare_digest(token, po_token(po.id)):
        abort(404)
    item = POItem.query.filter_by(
        id=request.form.get("item_id", type=int), po_id=po_id).first()
    if item is None:
        abort(404)
    return item


@public_po_bp.route("/<int:po_id>/<token>")
def agenda(po_id, token):
    po = PurchaseOrder.query.filter_by(id=po_id, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    if not hmac.compare_digest(token, po_token(po.id)):
        abort(404)
    # Link com seleção de serviços: ?items=1,2,3 (ou ?item=<id> legado)
    # mostra somente aqueles itens; ids inválidos são ignorados
    only_item_ids = None
    raw = [str(x) for x in request.args.getlist("items") if str(x).strip()]
    if not raw:
        single = request.args.get("item", type=int)
        if single is not None:
            raw = [str(single)]
    if raw:
        ids = set()
        for part in raw:
            for tok in part.split(","):
                if tok.strip().isdigit():
                    ids.add(int(tok.strip()))
        ids &= {it.id for it in po.items}
        if ids:
            only_item_ids = sorted(ids)
    ctx = build_agenda_context(po, only_item_ids=only_item_ids)
    resp = make_response(render_template("public_so/agenda.html", **ctx))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@public_po_bp.route("/<int:po_id>/<token>/status", methods=["POST"])
@csrf.exempt
def set_status(po_id, token):
    """Check-in do motorista: aplica um novo status ao item.

    Avanço UM por UM na ordem e edição até 23:59 do dia do serviço."""
    item = _get_po_item(po_id, token)
    new_status = (request.form.get("status") or "").strip()
    if (checkin_service.checkin_editable(item)
            and checkin_service.allowed_transition(
                getattr(item, "op_driver_status", None) or "", new_status)):
        try:
            checkin_service.apply_status(item, new_status)
        except ValueError:
            abort(400)
    return redirect(url_for("public_po.agenda", po_id=po_id, token=token))


@public_po_bp.route("/<int:po_id>/<token>/pdf")
def pdf(po_id, token):
    """PDF público da PO — mesmo token HMAC da agenda do fornecedor.

    O fornecedor acessa sem usuário/senha: <base>/po-link/<id>/<token>/pdf?lang=pt|en
    """
    from sqlalchemy.orm import joinedload, lazyload, selectinload

    po = PurchaseOrder.query.filter_by(id=po_id, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    if not hmac.compare_digest(token, po_token(po.id)):
        abort(404)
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
          .filter_by(id=po_id)
          .first())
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


@public_po_bp.route("/<int:po_id>/<token>/revert", methods=["POST"])
@csrf.exempt
def revert(po_id, token):
    """Check-in do motorista: volta ao status anterior (também remove o
    No Show; bloqueado após 23:59 do dia do serviço)."""
    item = _get_po_item(po_id, token)
    if checkin_service.checkin_editable(item):
        if (getattr(item, "op_driver_status", None) or "") == "no_show":
            checkin_service.remove_no_show(item)
        else:
            checkin_service.revert_status(item)
    return redirect(url_for("public_po.agenda", po_id=po_id, token=token))
