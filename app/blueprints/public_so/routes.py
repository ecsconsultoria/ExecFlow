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


# ─────────────────────────────────────────────────────────────────────────────
# Pagamento de parcela via PayPal (link clicável do PDF do SO)
# ─────────────────────────────────────────────────────────────────────────────

def _get_order_public(order_id: int, token: str) -> Order:
    """SO público válido (id + token HMAC) ou 404."""
    order = Order.query.filter_by(id=order_id, deleted_at=None).first()
    if order is None or not hmac.compare_digest(token, so_token(order.id)):
        abort(404)
    return order


def _get_open_payment(order: Order, pmt_id: int):
    """Parcela aberta (não quitada) do SO ou 404."""
    from ...models.order import OrderPayment
    pmt = OrderPayment.query.filter_by(id=pmt_id, order_id=order.id).first()
    if pmt is None or pmt.is_paid:
        abort(404)
    return pmt


def _pay_page(status: str, msg: str = "") -> str:
    """Página simples de retorno do pagamento (tema escuro da página pública)."""
    if status == "ok":
        title_pt, txt_pt = "Pagamento concluído", "Sua parcela foi paga via PayPal. Obrigado!"
        title_en, txt_en = "Payment completed", "Your installment was paid via PayPal. Thank you!"
    elif status == "cancelado":
        title_pt, txt_pt = "Pagamento não concluído", "O pagamento foi cancelado ou a página foi acessada diretamente."
        title_en, txt_en = "Payment not completed", "The payment was cancelled or this page was opened directly."
    elif status == "pendente":
        title_pt, txt_pt = "Pagamento pendente", f"Status PayPal: {msg}. Se o pagamento foi feito, aguarde a confirmação."
        title_en, txt_en = "Payment pending", f"PayPal status: {msg}. If you paid, please wait for confirmation."
    else:
        title_pt, txt_pt = "Erro no pagamento", msg or "Não foi possível processar o pagamento. Tente novamente."
        title_en, txt_en = "Payment error", msg or "Could not process the payment. Please try again."
    return (
        "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
        "<title>PayPal — Executive Car SP</title></head>"
        "<body style='margin:0;background:#080807;color:#f7f7f5;font-family:Arial,sans-serif;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;text-align:center'>"
        "<div><p style='color:#d9ad56;font-weight:700'>EXECUTIVE CAR SP</p>"
        f"<p style='font-size:18px;font-weight:700'>{title_pt}</p>"
        f"<p style='max-width:460px'>{txt_pt}</p>"
        f"<p style='max-width:460px;color:#9a9a93'>{title_en} — {txt_en}</p>"
        "</div></body></html>"
    )


def _pay_landing(approve_url: str) -> str:
    """Página-ponte do pagamento: abre o checkout do PayPal em OUTRA ABA e
    devolve a aba atual ao PDF.

    Visualizadores que não honram a flag NewWindow da anotação (Adobe no
    Edge, Firefox, etc.) navegam a aba do PDF até aqui; esta página abre o
    PayPal numa aba nova e volta (history.back) para o PDF. Se a página já
    abriu numa aba própria (o viewer preservou o PDF), usa a própria aba."""
    import json as _json
    _url_js = _json.dumps(approve_url)
    return (
        "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
        "<title>PayPal — Executive Car SP</title></head>"
        "<body style='margin:0;background:#080807;color:#f7f7f5;font-family:Arial,sans-serif;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;text-align:center'>"
        "<div><p style='color:#d9ad56;font-weight:700'>EXECUTIVE CAR SP</p>"
        "<p id='wait' style='font-size:16px'>Abrindo o PayPal…</p>"
        "<p id='msg' style='display:none;max-width:440px'>O PayPal foi aberto em outra aba. "
        "Se ela não aparecer, clique no botão abaixo.<br/>"
        "<span style='color:#9a9a93'>PayPal opened in a new tab. If it didn't, use the button below.</span></p>"
        "<a id='btn' href='" + approve_url + "' target='_blank' rel='noopener' "
        "style='display:none;background:#0070ba;color:#fff;text-decoration:none;font-weight:700;"
        "padding:12px 28px;border-radius:999px'>Continuar para o PayPal</a>"
        "</div><script>"
        "var PAY_URL = " + _url_js + ";"
        "function showBtn(){document.getElementById('wait').style.display='none';"
        "document.getElementById('msg').style.display='block';"
        "document.getElementById('btn').style.display='inline-block';}"
        "if (history.length <= 1) {"
        "  window.location.replace(PAY_URL);"
        "} else {"
        "  var w = null;"
        "  try { w = window.open(PAY_URL, '_blank'); } catch (e) {}"
        "  if (w) {"
        "    document.getElementById('wait').style.display='none';"
        "    document.getElementById('msg').style.display='block';"
        "    setTimeout(function () { try { history.back(); } catch (e) {} }, 700);"
        "  } else { showBtn(); }"
        "}"
        "</script></body></html>"
    )


@public_so_bp.route("/<int:order_id>/<token>/pay/<int:pmt_id>")
def pay(order_id, token, pmt_id):
    """Link de pagamento da parcela (PDF do SO) — Cartão de Crédito via PayPal.

    Cria o pedido no PayPal NA HORA DO CLIQUE (não na geração do PDF) para o
    link nunca expirar, e abre o checkout em OUTRA ABA (página-ponte)."""
    from ...services.paypal_service import paypal_approve_url

    order = _get_order_public(order_id, token)
    pmt = _get_open_payment(order, pmt_id)
    amount = pmt.balance
    if amount <= 0:
        abort(404)
    base = request.url.split("?")[0]
    approve, erro = paypal_approve_url(
        amount,
        f"{order.number} parcela {pmt.installment_no}",
        return_url=f"{base}/done",
        cancel_url=f"{base}/done",
    )
    if erro:
        return _pay_page("erro", erro), 503
    return _pay_landing(approve)


@public_so_bp.route("/<int:order_id>/<token>/pay/<int:pmt_id>/done")
def pay_done(order_id, token, pmt_id):
    """Retorno do PayPal: captura o pedido aprovado e dá baixa na parcela.

    Idempotente: reabrir a página após o pagamento não dobra a baixa."""
    from ...models.order import OrderPayment
    from ...services.paypal_service import capture_order
    from ...services import order_service
    from ...extensions import db
    from ...utils.audit import log_activity

    order = _get_order_public(order_id, token)
    pmt = OrderPayment.query.filter_by(id=pmt_id, order_id=order.id).first()
    if pmt is None:
        abort(404)
    pp_order = (request.args.get("token") or "").strip()
    if not pp_order:
        return _pay_page("cancelado")
    try:
        status = capture_order(pp_order)
    except Exception as exc:
        return _pay_page("erro", str(exc)[:200])
    if status == "COMPLETED":
        if not pmt.is_paid:
            _paid = pmt.balance
            try:
                order_service.baixa(pmt, paid_amount=pmt.balance, user_id=None)
            except ValueError:
                _paid = 0  # já quitada por outra captura (idempotência)
            if _paid:
                # Histórico do SO: mesma assinatura da baixa manual (o cliente
                # paga pela página pública — sem usuário logado)
                log_activity("order", order.id, order.company_id,
                             f"Parcela {pmt.installment_no} baixada R$ {_paid:.2f} via PayPal", None)
                if order.status == "concluido" and order.closed_at:
                    log_activity("order", order.id, order.company_id,
                                 "SO concluído (regra: datas/agenda)", None)
                db.session.commit()
        return _pay_page("ok")
    return _pay_page("pendente", status)
