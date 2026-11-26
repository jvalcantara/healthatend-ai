"""Identificação anônima do visitante e headers de segurança."""

from __future__ import annotations

import hashlib
import os

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

# Sal do hash do visitante. Em produção defina VISITANTE_SAL nas Environment Variables.
_SAL_PADRAO = "healthatend-dev-sal"

CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

HEADERS_SEGURANCA = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": CSP,
}


def ip_do_cliente(request: Request) -> str:
    """IP real do cliente.

    Na Vercel, `x-real-ip` é preenchido pela borda com o IP de quem conectou (não dá para o
    cliente forjar). Fora dela, usamos o PRIMEIRO item de `x-forwarded-for` (proxy reverso
    local) e, por fim, o IP da conexão direta.
    """
    real = request.headers.get("x-real-ip", "").strip()
    if real:
        return real
    xff = request.headers.get("x-forwarded-for", "")
    if xff.strip():
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "desconhecido"


def hash_visitante(ip: str, sal: str | None = None) -> str:
    """Identificador estável e anônimo: nunca guardamos o IP em claro.

    Só o IP entra no hash (com sal). User-Agent NÃO entra: trocá-lo era um jeito trivial de
    burlar o limite por visitante e esgotar o teto global da demo.
    """
    sal = sal if sal is not None else os.getenv("VISITANTE_SAL", _SAL_PADRAO)
    bruto = f"{sal}|{ip}".encode()
    return "v_" + hashlib.sha256(bruto).hexdigest()[:24]


def visitante_da_requisicao(request: Request) -> str:
    return hash_visitante(ip_do_cliente(request))


class HeadersSeguranca(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        resposta = await call_next(request)
        for k, v in HEADERS_SEGURANCA.items():
            resposta.headers.setdefault(k, v)
        return resposta
