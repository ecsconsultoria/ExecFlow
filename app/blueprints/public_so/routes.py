"""Agenda pública do SO — link tokenizado SEM preços, com dados operacionais.

Mesmo visual do link público do RFQ, mas: nenhum valor monetário e os dados
preenchidos em "Dados Operacionais" do SO (motorista, rota, passageiro, voo).
O check-in do motorista vive SOMENTE no link da PO (o cliente não vê status).
"""
import gc
import hmac

from flask import abort, make_response, render_template, request, send_file

from . import public_so_bp
from ...models.order import Order
from ...services.so_agenda import build_agenda_context, so_token


@public_so_bp.route("/<int:order_id>/<token>")
def agenda(order_id, token):
    order = Order.query.filter_by(id=order_id, deleted_at=None).first()
    if order is None:
        abort(404)
    if not hmac.compare_digest(token, so_token(order.id)):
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
        ids &= {it.id for it in order.items}
        if ids:
            only_item_ids = sorted(ids)
    ctx = build_agenda_context(order, only_item_ids=only_item_ids)
    resp = make_response(render_template("public_so/agenda.html", **ctx))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@public_so_bp.route("/<int:order_id>/<token>/pdf")
def pdf(order_id, token):
    """PDF público do SO — mesmo token HMAC da agenda (o cliente acessa
    sem usuário/senha): <base>/so-link/<id>/<token>/pdf?lang=pt|en

    Mesmo padrão do PDF público da PO (po-link)."""
    from sqlalchemy.orm import lazyload, selectinload

    order = Order.query.filter_by(id=order_id, deleted_at=None).first()
    if order is None:
        abort(404)
    if not hmac.compare_digest(token, so_token(order.id)):
        abort(404)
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
             .filter_by(id=order_id)
             .first())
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
