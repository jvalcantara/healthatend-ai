"""Cifra dos valores reais de PII guardados no cofre (Fernet = AES-128-CBC + HMAC).

A chave vem de `PII_CHAVE` (gere com
`uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).

ATENÇÃO: enquanto o campo `pii_chave` não existe em `app/config.py` (pedido feito ao
ORQUESTRADOR em COORDENACAO.md), a chave é lida direto com `os.getenv`. Sem a variável,
usamos uma chave DERIVADA DE UMA FRASE FIXA, pública, **apenas para dev/testes**. Em
produção a ausência da chave é erro. "Produção" = `AMBIENTE` (settings ou env) em
prod/producao/production OU `VERCEL_ENV=production` (a Vercel define sozinha; assim um
deploy que esqueceu `AMBIENTE` não cifra o cofre com a chave pública).
"""

from __future__ import annotations

import base64
import hashlib
import os
from functools import lru_cache

from cryptography.fernet import Fernet

from app.config import get_settings

_AMBIENTES_PRODUCAO = {"prod", "producao", "production"}
_FRASE_DEV = b"healthatend-dev-somente-local-nao-use-em-producao"


def em_producao() -> bool:
    ambientes = {
        (get_settings().ambiente or "").strip().lower(),
        (os.getenv("AMBIENTE") or "").strip().lower(),
    }
    return bool(ambientes & _AMBIENTES_PRODUCAO) or (
        (os.getenv("VERCEL_ENV") or "").strip().lower() == "production"
    )


def _chave() -> bytes:
    settings = get_settings()
    chave = getattr(settings, "pii_chave", None) or os.getenv("PII_CHAVE")
    if chave:
        return chave.encode() if isinstance(chave, str) else chave
    if em_producao():
        raise RuntimeError("PII_CHAVE não configurada: obrigatória em produção.")
    # Fallback de DEV: chave determinística derivada de frase pública. Não protege nada.
    return base64.urlsafe_b64encode(hashlib.sha256(_FRASE_DEV).digest())


@lru_cache
def fernet() -> Fernet:
    return Fernet(_chave())


def cifrar(valor: str) -> bytes:
    return fernet().encrypt(valor.encode("utf-8"))


def decifrar(token: bytes) -> str:
    return fernet().decrypt(bytes(token)).decode("utf-8")
