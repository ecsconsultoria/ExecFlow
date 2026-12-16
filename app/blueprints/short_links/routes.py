"""Rotas de link curto.

Legado (base62, case-sensitive — links antigos continuam funcionando):
  /l/<code>      → agenda pública da PO (check-in do motorista)
  /l/so/<code>   → agenda pública do SO

Novos links (base36 minúscula — imunes a lowercasing de WhatsApp/Excel):
  /l/p/<code>    → agenda pública da PO (portal)
  /l/s/<code>    → agenda pública do SO (portal)
  /l/q/<code>    → orçamento público (RFQ) — rota do portal
  /l/qi/<code>   → RFQ com seleção de itens: <quote_b36>-<item_b36>-<item_b36>...
                   (itens validados no servidor antes do redirect)
  /l/p e /l/s    → também aceitam seleção de itens no mesmo formato
                   (<code>-<item_b36>-...) com validação no servidor
"""
from flask import abort, current_app, redirect, url_for

from . import short_links_bp
from ...models.order import Order
from ...models.purchase_order import PurchaseOrder
from ...models.quote import Quote
from ...services.po_agenda import po_token
from ...services.short_link import decode, decode_lower
from ...services.so_agenda import so_token
from ...utils import (make_doc_short_token, make_quote_short_token,
                      signed_items_token)


def _validated_items(parts, valid_ids) -> list[int]:
    """Ids válidos (base36) na ordem do código, pertencentes ao registro."""
    ids = []
    for part in parts:
        item_id = decode_lower(part)
        if item_id is not None and item_id in valid_ids and item_id not in ids:
            ids.append(item_id)
    return ids


@short_links_bp.route("/l/<code>")
def go(code):
    po_id = decode(code)
    if po_id is None:
        abort(404)
    po = PurchaseOrder.query.filter_by(id=po_id, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    return redirect(url_for("public_po.agenda", po_id=po.id,
                            token=po_token(po.id), _external=True))


@short_links_bp.route("/l/so/<code>")
def go_so(code):
    """Link curto da agenda do SO (legado, base62)."""
    order_id = decode(code)
    if order_id is None:
        abort(404)
    order = Order.query.filter_by(id=order_id, deleted_at=None).first()
    if order is None:
        abort(404)
    return redirect(url_for("public_so.agenda", order_id=order.id,
                            token=so_token(order.id), _external=True))


@short_links_bp.route("/l/p/<code>")
def go_po_lower(code):
    """Link curto da PO em base36 minúscula — imune a lowercasing.

    Redireciona para o link BONITO do portal (que fica na barra).
    Aceita seleção de itens: <code>-<item_b36>-<item_b36>... (validados)."""
    parts = code.split("-")
    po_id = decode_lower(parts[0])
    if po_id is None:
        abort(404)
    po = PurchaseOrder.query.filter_by(id=po_id, deleted_at=None).filter(
        PurchaseOrder.status != "excluido").first()
    if po is None:
        abort(404)
    ids = _validated_items(parts[1:], {it.id for it in po.items})
    if ids:
        short = signed_items_token("po", po.id, ids, current_app.config["SECRET_KEY"])
    else:
        short = make_doc_short_token("po", po.id, current_app.config["SECRET_KEY"])
    return redirect(url_for("public_portal.po_schedule_pretty", number=po.number,
                            short=short, _external=True))


@short_links_bp.route("/l/s/<code>")
def go_so_lower(code):
    """Link curto da agenda do SO em base36 minúscula — imune a lowercasing.

    Redireciona para o link BONITO do portal (que fica na barra).
    Aceita seleção de itens: <code>-<item_b36>-<item_b36>... (validados)."""
    parts = code.split("-")
    order_id = decode_lower(parts[0])
    if order_id is None:
        abort(404)
    order = Order.query.filter_by(id=order_id, deleted_at=None).first()
    if order is None:
        abort(404)
    ids = _validated_items(parts[1:], {it.id for it in order.items})
    if ids:
        short = signed_items_token("so", order.id, ids, current_app.config["SECRET_KEY"])
    else:
        short = make_doc_short_token("so", order.id, current_app.config["SECRET_KEY"])
    return redirect(url_for("public_portal.so_schedule_pretty", number=order.number,
                            short=short, _external=True))


@short_links_bp.route("/l/q/<code>")
def go_quote(code):
    """Link curto do orçamento (RFQ) em base36 — redireciona para o link
    BONITO do portal (/quote/<number>/<token-curto>), que fica na barra."""
    quote_id = decode_lower(code)
    if quote_id is None:
        abort(404)
    quote = Quote.query.filter_by(id=quote_id, deleted_at=None).first()
    if quote is None:
        abort(404)
    return redirect(url_for("public_portal.quote_view", number=quote.number,
                            token=make_quote_short_token(quote.id, current_app.config["SECRET_KEY"]),
                            _external=True))


@short_links_bp.route("/l/qi/<code>")
def go_quote_items(code):
    """Link curto do RFQ com seleção de itens: <quote_b36>-<item_b36>-<item_b36>...

    Cada item é validado contra os itens do orçamento antes do redirect
    (regra leniente: itens inválidos são ignorados; sem itens válidos o
    redirect abre o orçamento completo)."""
    parts = code.split("-")
    if len(parts) < 2:
        abort(404)
    quote_id = decode_lower(parts[0])
    if quote_id is None:
        abort(404)
    quote = Quote.query.filter_by(id=quote_id, deleted_at=None).first()
    if quote is None:
        abort(404)
    valid = {it.id for it in quote.items}
    ids = []
    for part in parts[1:]:
        item_id = decode_lower(part)
        if item_id is not None and item_id in valid and item_id not in ids:
            ids.append(item_id)
    if ids:
        token = signed_items_token("quote", quote.id, ids, current_app.config["SECRET_KEY"])
    else:
        token = make_quote_short_token(quote.id, current_app.config["SECRET_KEY"])
    return redirect(url_for("public_portal.quote_view", number=quote.number,
                            token=token, _external=True))
