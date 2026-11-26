"""Persistência. Use sempre `get_repositorio()`: escolhe a implementação por `settings.storage`.

- "memoria": `RepositorioMemoria` (dev/testes; nada persiste entre requisições)
- "postgres": `RepositorioPostgres` (Supabase/Docker; obrigatório no deploy serverless)
"""

from __future__ import annotations

from functools import lru_cache

from app.contracts import Repositorio
from app.storage.memoria import RepositorioMemoria
from app.storage.postgres import RepositorioPostgres

__all__ = ["RepositorioMemoria", "RepositorioPostgres", "get_repositorio"]


@lru_cache
def get_repositorio() -> Repositorio:
    """Singleton por processo. O pool do Postgres é preguiçoso (criado na 1ª query)."""
    from app.config import get_settings

    settings = get_settings()
    tipo = settings.storage.lower()
    if tipo == "memoria":
        return RepositorioMemoria()
    if tipo == "postgres":
        return RepositorioPostgres(settings.database_url)
    raise ValueError(f"STORAGE desconhecido: {settings.storage!r} (use 'memoria' ou 'postgres')")
