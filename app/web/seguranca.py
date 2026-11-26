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
    """IP real atrás do proxy da Vercel (x-forwarded-for) ou da conexão direta."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    real = request.headers.get("x-real-ip")
    if real:
        return real.strip()
    return request.client.host if request.client else "desconhecido"


def hash_visitante(ip: str, user_agent: str, sal: str | None = None) -> str:
    """Identificador estável e anônimo: nunca guardamos IP nem user-agent em claro."""
    sal = sal if sal is not None else os.getenv("VISITANTE_SAL", _SAL_PADRAO)
    bruto = f"{sal}|{ip}|{user_agent}".encode()
    return "v_" + hashlib.sha256(bruto).hexdigest()[:24]


def visitante_da_requisicao(request: Request) -> str:
    return hash_visitante(ip_do_cliente(request), request.headers.get("user-agent", ""))


class HeadersSeguranca(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        resposta = await call_next(request)
        for k, v in HEADERS_SEGURANCA.items():
            resposta.headers.setdefault(k, v)
        return resposta
