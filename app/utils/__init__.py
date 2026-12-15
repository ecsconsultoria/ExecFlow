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


__all__ = ["now_br", "utc_to_br", "make_client_token",
           "make_portal_token", "verify_portal_token"]
