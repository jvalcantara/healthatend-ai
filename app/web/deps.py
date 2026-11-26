"""Dependências do FastAPI. Imports tardios: os módulos de outros agentes só são carregados
quando a rota é chamada, e os testes trocam tudo via `app.dependency_overrides`."""

from __future__ import annotations

import inspect
from functools import lru_cache

from app.config import Settings, get_settings
from app.contracts import Repositorio, ServicoAtendimento


def obter_settings() -> Settings:
    return get_settings()


@lru_cache
def _servico() -> ServicoAtendimento:
    from app.atendimento import criar_servico_padrao

    return criar_servico_padrao()


def obter_servico() -> ServicoAtendimento:
    return _servico()


_repo: Repositorio | None = None


async def obter_repositorio() -> Repositorio:
    global _repo
    if _repo is None:
        from app.storage import get_repositorio

        repo = get_repositorio()
        if inspect.isawaitable(repo):
            repo = await repo
        _repo = repo
    return _repo
