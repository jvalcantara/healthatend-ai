"""Cifra dos valores reais de PII guardados no cofre (Fernet = AES-128-CBC + HMAC).

A chave vem de `PII_CHAVE`. Aceita dois formatos:
- uma chave Fernet (base64 de 32 bytes, `Fernet.generate_key()`), usada como está;
- qualquer senha longa (≥ 24 caracteres), da qual derivamos a chave com PBKDF2-SHA256
  (600 mil iterações). Assim quem faz o deploy só precisa inventar uma senha forte.

Sem a variável,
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
        return _normalizar_chave(chave)
    if em_producao():
        raise RuntimeError("PII_CHAVE não configurada: obrigatória em produção.")
    # Fallback de DEV: chave determinística derivada de frase pública. Não protege nada.
    return base64.urlsafe_b64encode(hashlib.sha256(_FRASE_DEV).digest())


_SAL_PBKDF2 = b"healthatend.ai/cofre-pii/v1"


def _normalizar_chave(chave: str | bytes) -> bytes:
    bruta = chave.encode() if isinstance(chave, str) else chave
    bruta = bruta.strip()
    try:
        if len(base64.urlsafe_b64decode(bruta)) == 32:
            return bruta  # já é uma chave Fernet
    except (ValueError, TypeError):
        pass
    if len(bruta) < 24:
        raise RuntimeError("PII_CHAVE muito curta: use pelo menos 24 caracteres.")
    derivada = hashlib.pbkdf2_hmac("sha256", bruta, _SAL_PBKDF2, 600_000)
    return base64.urlsafe_b64encode(derivada)


@lru_cache
def fernet() -> Fernet:
    return Fernet(_chave())


def cifrar(valor: str) -> bytes:
    return fernet().encrypt(valor.encode("utf-8"))


def decifrar(token: bytes) -> str:
    return fernet().decrypt(bytes(token)).decode("utf-8")
