"""Identificação anônima do visitante e headers de segurança."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

# Sal do hash do visitante. Em produção defina VISITANTE_SAL nas Environment Variables.
_SAL_PADRAO = "healthatend-dev-sal"

CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "font-src 'self'; "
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


def _rede_do_ip(ip: str) -> str:
    """IPv6 conta pela rede /64: um único cliente costuma ter 2^64 endereços e poderia trocar
    de IP a cada mensagem para burlar o limite por visitante. IPv4 conta pelo endereço."""
    try:
        end = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(end, ipaddress.IPv6Address):
        if end.ipv4_mapped is not None:
            return str(end.ipv4_mapped)
        return str(ipaddress.ip_network(f"{end}/64", strict=False))
    return str(end)


def hash_visitante(ip: str, sal: str | None = None) -> str:
    """Identificador estável e anônimo: nunca guardamos o IP em claro.

    Só o IP entra no hash (com sal). User-Agent NÃO entra: trocá-lo era um jeito trivial de
    burlar o limite por visitante e esgotar o teto global da demo.
    """
    if sal is None:
        # Sem VISITANTE_SAL, usa a chave do cofre (segredo que já existe em produção): com um
        # sal público, daria para descobrir o IP testando os 4 bilhões de endereços IPv4.
        sal = os.getenv("VISITANTE_SAL") or os.getenv("PII_CHAVE") or _SAL_PADRAO
    bruto = f"{sal}|{_rede_do_ip(ip)}".encode()
    return "v_" + hashlib.sha256(bruto).hexdigest()[:24]


def visitante_da_requisicao(request: Request) -> str:
    return hash_visitante(ip_do_cliente(request))


class HeadersSeguranca(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        resposta = await call_next(request)
        for k, v in HEADERS_SEGURANCA.items():
            resposta.headers.setdefault(k, v)
        return resposta


# ------------------------------------------------------------------ id de conversa assinado
# O id da conversa é emitido pelo servidor e assinado com o visitante. Sem isso, quem
# descobrisse (ou inventasse) o id de outra pessoa poderia continuar a conversa dela, e a
# Serena, que vê o histórico, poderia repetir dados pessoais dela na resposta.


def _chave_conversa() -> bytes:
    base = os.getenv("PII_CHAVE") or os.getenv("VISITANTE_SAL") or _SAL_PADRAO
    return hashlib.sha256(b"healthatend.ai/conversa/v1|" + base.encode()).digest()


def _assinatura(aleatorio: str, visitante: str) -> str:
    msg = f"{aleatorio}|{visitante}".encode()
    return hmac.new(_chave_conversa(), msg, hashlib.sha256).hexdigest()[:24]


def nova_conversa_id(visitante: str) -> str:
    aleatorio = secrets.token_hex(16)
    return aleatorio + _assinatura(aleatorio, visitante)


def conversa_do_visitante(conversa_id: str, visitante: str) -> bool:
    """True só para ids emitidos por este servidor para ESTE visitante."""
    if len(conversa_id) != 56:
        return False
    aleatorio, assinatura = conversa_id[:32], conversa_id[32:]
    return hmac.compare_digest(assinatura, _assinatura(aleatorio, visitante))
