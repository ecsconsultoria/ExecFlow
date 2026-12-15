"""app/utils/__init__.py — shared utility helpers."""
import hashlib
import hmac
from datetime import datetime, timezone, timedelta

TZ_BR = timezone(timedelta(hours=-3))


def now_br() -> datetime:
    """Return current datetime in Brasilia time (naive)."""
    return datetime.now(TZ_BR).replace(tzinfo=None)


def utc_to_br(dt):
    if dt is None:
        return None
    utc = dt.replace(tzinfo=timezone.utc)
    return utc.astimezone(TZ_BR).replace(tzinfo=None)


def make_client_token(quote_id: int, secret: str) -> str:
    return hmac.new(secret.encode(), str(quote_id).encode(), hashlib.sha256).hexdigest()[:24]


# ── Token composto do portal público (portal.executivecarsp.com) ────────────
# Formato: <base36(id)>.<assinatura> — tudo minúsculo (imune a lowercasing de
# WhatsApp/Excel). A assinatura usa namespace exclusivo por tipo de documento:
# HMAC-SHA256(SECRET_KEY, "portal:<kind>:<id>")[:24]. Stateless: nada é
# armazenado; o id NUNCA é confiado sem a assinatura validar.
PORTAL_TOKEN_KINDS = ("so", "po")


def make_portal_token(kind: str, obj_id: int, secret: str) -> str:
    """Gera o token composto do portal: base36(id).hmac('portal:<kind>:<id>')."""
    from ..services.short_link import encode_lower

    if kind not in PORTAL_TOKEN_KINDS:
        raise ValueError(f"kind inválido para token do portal: {kind!r}")
    signature = hmac.new(secret.encode(),
                         f"portal:{kind}:{obj_id}".encode(),
                         hashlib.sha256).hexdigest()[:24]
    return f"{encode_lower(int(obj_id))}.{signature}"


def verify_portal_token(kind: str, token: str, secret: str) -> int | None:
    """Valida o token composto do portal e devolve o id (ou None se inválido).

    Comparação com hmac.compare_digest; o id embutido só é aceito depois que
    a assinatura do MESMO tipo (kind) confere — impede o uso cruzado de um
    token de SO em rota de PO e vice-versa."""
    from ..services.short_link import decode_lower

    if not isinstance(token, str) or "." not in token or kind not in PORTAL_TOKEN_KINDS:
        return None
    id_part, _, sig_part = token.partition(".")
    if not id_part or not sig_part:
        return None
    obj_id = decode_lower(id_part)
    if obj_id is None:
        return None
    expected = make_portal_token(kind, obj_id, secret)
    if not hmac.compare_digest(token, expected):
        return None
    return obj_id


# ── Token CURTO do orçamento (link bonito do portal) ────────────────────────
# /quote/RFQ-261214-001/<8 chars base36> — mesmo namespace HMAC dedicado
# ("quote-short:<id>"), 8 caracteres ≈ 41 bits: adivinhar online é inviável
# (2^41 tentativas), sem tabela e sem mudar os tokens antigos.
_QUOTE_SHORT_ALPHA = "0123456789abcdefghijklmnopqrstuvwxyz"
_QUOTE_SHORT_LEN = 8


def make_quote_short_token(quote_id: int, secret: str) -> str:
    """Token curto do orçamento (8 caracteres base36 minúsculos)."""
    digest = hmac.new(secret.encode(),
                      f"quote-short:{quote_id}".encode(),
                      hashlib.sha256).hexdigest()
    n = int(digest, 16) % (36 ** _QUOTE_SHORT_LEN)
    out = ""
    for _ in range(_QUOTE_SHORT_LEN):
        n, r = divmod(n, 36)
        out = _QUOTE_SHORT_ALPHA[r] + out
    return out


def verify_quote_short_token(quote_id: int, token: str, secret: str) -> bool:
    """Valida o token curto do orçamento (compare_digest)."""
    if (not isinstance(token, str) or len(token) != _QUOTE_SHORT_LEN
            or any(c not in _QUOTE_SHORT_ALPHA for c in token)):
        return False
    return hmac.compare_digest(token, make_quote_short_token(quote_id, secret))


# ── Token CURTO genérico de documentos (SO/PO) — mesmo mecanismo do RFQ ──────
# /so/<number>/<8 chars base36> e /po/<number>/<8 chars base36> — namespace
# HMAC dedicado por tipo ("<kind>-short:<id>"); sem tabela, sem expiração.

def make_doc_short_token(kind: str, obj_id: int, secret: str) -> str:
    """Token curto (8 chars base36) de SO/PO para os links bonitos."""
    if kind not in ("so", "po"):
        raise ValueError(f"kind inválido para token curto: {kind!r}")
    digest = hmac.new(secret.encode(),
                      f"{kind}-short:{obj_id}".encode(),
                      hashlib.sha256).hexdigest()
    n = int(digest, 16) % (36 ** _QUOTE_SHORT_LEN)
    out = ""
    for _ in range(_QUOTE_SHORT_LEN):
        n, r = divmod(n, 36)
        out = _QUOTE_SHORT_ALPHA[r] + out
    return out


def verify_doc_short_token(kind: str, obj_id: int, token: str, secret: str) -> bool:
    """Valida o token curto de SO/PO (compare_digest)."""
    if kind not in ("so", "po"):
        return False
    if (not isinstance(token, str) or len(token) != _QUOTE_SHORT_LEN
            or any(c not in _QUOTE_SHORT_ALPHA for c in token)):
        return False
    return hmac.compare_digest(token, make_doc_short_token(kind, obj_id, secret))


# ── Seleção de itens ASSINADA (links bonitos à prova de adulteração) ────────
# Formato: <item_b36>-<item_b36>...<sig_hex16> — a assinatura cobre o
# conjunto CANÔNICO (ids ordenados e únicos) do documento; qualquer
# alteração nos itens do link invalida a assinatura (404).

def signed_items_token(kind: str, obj_id: int, item_ids, secret: str) -> str:
    """Token do link com seleção: <itens em base36>.<assinatura HMAC>."""
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        raise ValueError("item_ids vazio")
    from ..services.short_link import encode_lower
    code = "-".join(encode_lower(i) for i in ids)
    csv = ",".join(str(i) for i in ids)
    sig = hmac.new(secret.encode(),
                   f"{kind}-items:{obj_id}:{csv}".encode(),
                   hashlib.sha256).hexdigest()[:16]
    return f"{code}.{sig}"


def verify_signed_items(kind: str, obj_id: int, token: str, secret: str,
                        valid_ids) -> list[int] | None:
    """Valida a seleção assinada e devolve os ids (ou None se inválida).

    - A assinatura é recalculada sobre o conjunto canônico (ordenado/único)
      decodificado do código — duplicatas/reordenação não quebram o link,
      mas QUALQUER item adicionado/trocado/removido invalida a assinatura.
    - Itens que não pertencem ao documento invalidam o link (não são
      simplesmente filtrados — a seleção assinada é restritiva por design)."""
    from ..services.short_link import decode_lower

    if not isinstance(token, str) or "." not in token:
        return None
    code, _, sig = token.partition(".")
    if not code or not sig:
        return None
    ids = []
    for part in code.split("-"):
        item_id = decode_lower(part)
        if item_id is None:
            return None
        ids.append(item_id)
    if not ids:
        return None
    ids = sorted(set(ids))
    valid = set(valid_ids)
    if any(i not in valid for i in ids):
        return None
    csv = ",".join(str(i) for i in ids)
    expected = hmac.new(secret.encode(),
                        f"{kind}-items:{obj_id}:{csv}".encode(),
                        hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(sig, expected):
        return None
    return ids


__all__ = ["now_br", "utc_to_br", "make_client_token",
           "make_portal_token", "verify_portal_token",
           "make_quote_short_token", "verify_quote_short_token",
           "make_doc_short_token", "verify_doc_short_token",
           "signed_items_token", "verify_signed_items"]
