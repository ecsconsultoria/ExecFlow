"""checkin_service.py — Check-in do motorista pelo link público da agenda.

Fluxo progressivo de status:
  INICIAL           → [Aceitar]
  aceito            → [A Caminho do Cliente] [Aguardando Cliente]
  a_caminho_cliente → [Aceitar] [Aguardando Cliente] [Cliente Embarcou]
  aguardando_cliente→ [Aceitar] [Cliente Embarcou] [No Show]
  cliente_embarcou  → [Aceitar] [Finalizado]
  finalizado        → somente [Reverter] (volta um passo)
  no_show           → [Aceitar] (recomeçar)
"""
from __future__ import annotations

from ..extensions import db
from ..utils import now_br

import json as _json

CHECKIN_STATUSES = [
    "aceito",
    "a_caminho_cliente",
    "aguardando_cliente",
    "cliente_embarcou",
    "finalizado",
    "no_show",
]

CHECKIN_LABELS = {
    "pt": {
        "aceito": "Aceito",
        "a_caminho_cliente": "A Caminho do Cliente",
        "aguardando_cliente": "Aguardando Cliente",
        "cliente_embarcou": "Cliente Embarcou",
        "finalizado": "Finalizado",
        "no_show": "No Show",
    },
    "en": {
        "aceito": "Accepted",
        "a_caminho_cliente": "En route to Pickup",
        "aguardando_cliente": "At Pickup",
        "cliente_embarcou": "Pax on Board",
        "finalizado": "Finished",
        "no_show": "No Show",
    },
}

# Ordem dos passos na linha do tempo do atendimento (o "no_show" é um
# desvio — aparece como ação separada no template)
TIMELINE_ORDER = [
    "aceito",
    "a_caminho_cliente",
    "aguardando_cliente",
    "cliente_embarcou",
    "finalizado",
]


def timeline_steps(current: str) -> list[dict]:
    """Passos da linha do tempo com o estado de cada um.

    done: o ponto (e o rótulo) já foram alcançados (verde).
    line_done: o SEGMENTO que sai deste passo já foi percorrido (verde).
    cur: passo atual (brilho)."""
    idx = TIMELINE_ORDER.index(current) if current in TIMELINE_ORDER else -1
    return [
        {"key": s, "done": i <= idx, "line_done": i < idx, "cur": i == idx}
        for i, s in enumerate(TIMELINE_ORDER)
    ]


def checkin_editable(item) -> bool:
    """O atendimento pode ser alterado até 23:59 do DIA DO SERVIÇO.

    Sem service_date, não há prazo (editável)."""
    sd = getattr(item, "service_date", None)
    if not sd:
        return True
    from datetime import datetime as _dt, time as _time
    deadline = _dt.combine(sd, _time(23, 59, 59))
    return now_br() <= deadline


def allowed_transition(current: str, new_status: str) -> bool:
    """Avanço UM por UM na ordem da linha do tempo (frente ou atrás).

    Sem status atual: só o primeiro passo. O no_show não é um passo da
    sequência (entra por ação própria e sai pelo revert)."""
    if new_status == "no_show":
        return True
    if current == "no_show":
        return False  # sair do no_show é via revert (um passo atrás)
    if not current:
        return new_status == TIMELINE_ORDER[0]
    if current not in TIMELINE_ORDER:
        return False
    i = TIMELINE_ORDER.index(current)
    prev_step = TIMELINE_ORDER[i - 1] if i > 0 else None
    next_step = TIMELINE_ORDER[i + 1] if i + 1 < len(TIMELINE_ORDER) else None
    return new_status in (prev_step, next_step)

# Cor da "sombra" exibida no status selecionado (chip + brilho)
STATUS_COLORS = {
    "aceito":             "#1d4ed8",  # azul
    "a_caminho_cliente":  "#eab308",  # amarelo
    "aguardando_cliente": "#cdb891",  # bege
    "cliente_embarcou":   "#84cc16",  # verde limao
    "finalizado":         "#16a34a",  # verde
    "no_show":            "#dc2626",  # vermelho
}


def visible_statuses(current: str | None) -> list[str]:
    """Botões visíveis para o status atual — anterior + próximos.

    A Caminho   -> [Aceito (anterior)] [Aguardando] [Embarcou]
    Aguardando  -> [A Caminho (anterior)] [Embarcou] [No Show]
    Embarcou    -> [Aguardando (anterior)] [Finalizado]
    Finalizado  -> só Reverter; No Show -> só Reverter.
    """
    current = current or ""
    if not current:
        return ["aceito"]
    if current == "aceito":
        return ["a_caminho_cliente", "aguardando_cliente"]
    if current == "a_caminho_cliente":
        return ["aceito", "aguardando_cliente", "cliente_embarcou"]
    if current == "aguardando_cliente":
        return ["a_caminho_cliente", "cliente_embarcou", "no_show"]
    if current == "cliente_embarcou":
        return ["aguardando_cliente", "finalizado"]
    if current == "no_show":
        return []
    # finalizado (ou desconhecido): nenhum botão — só o Reverter
    return []


def _load_hist(item) -> list[str]:
    raw = getattr(item, "op_driver_status_hist", None)
    try:
        hist = _json.loads(raw) if raw else []
        return [s for s in hist if s in CHECKIN_STATUSES]
    except (TypeError, ValueError):
        return []


def apply_status(item, status: str) -> None:
    """Aplica um novo status do motorista (empilha o anterior p/ revert).

    Vale para OrderItem (SO) e POItem (PO). "Finalizado" marca o
    op_completed_at do item; no SO, integra com a regra de conclusão do pedido.
    """
    if status not in CHECKIN_STATUSES:
        raise ValueError("Status inválido")
    if getattr(item, "op_driver_status", None) == status:
        return
    hist = _load_hist(item)
    cur = getattr(item, "op_driver_status", None)
    if cur:
        hist.append(cur)
    item.op_driver_status_hist = _json.dumps(hist[-20:])
    item.op_driver_status_prev = hist[-1] if hist else None
    item.op_driver_status      = status
    item.op_driver_status_at   = now_br()
    if status == "finalizado" and not getattr(item, "op_completed_at", None):
        item.op_completed_at = now_br()
        # SO: conclui o pedido pela regra (faturado + todas pagas + agenda concluída)
        if hasattr(item, "order"):
            from .order_service import _should_complete
            if _should_complete(item.order):
                item.order.status    = "concluido"
                item.order.closed_at = now_br()
    db.session.commit()


def revert_status(item) -> None:
    """Volta um passo no histórico.

    SEM histórico (primeiro passo marcado sem anterior): ZERA o status —
    permite deselecionar uma atualização feita por engano."""
    hist = _load_hist(item)
    if not hist:
        item.op_driver_status      = None
        item.op_driver_status_prev = None
        item.op_driver_status_hist = None
        item.op_driver_status_at   = now_br()
        item.op_completed_at       = None
        db.session.commit()
        return
    prev = hist.pop()
    item.op_driver_status_hist = _json.dumps(hist)
    item.op_driver_status_prev = hist[-1] if hist else None
    item.op_driver_status      = prev
    item.op_driver_status_at   = now_br()
    db.session.commit()


def remove_no_show(item) -> None:
    """Sai do No Show: ZERA o status — a linha do tempo volta limpa,
    sem nenhum passo marcado (independente do histórico)."""
    item.op_driver_status      = None
    item.op_driver_status_prev = None
    item.op_driver_status_hist = None
    item.op_driver_status_at   = now_br()
    item.op_completed_at       = None
    db.session.commit()
