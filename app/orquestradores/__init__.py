"""Orquestradores alternativos ao `ServicoAtendimentoPadrao` (Pydantic AI), mesmo contrato
(`app.contracts.ServicoAtendimento`). Fora do caminho de produção: dependem do extra
`frameworks`, que a Vercel não instala. Por isso a fábrica importa tudo tarde.
"""

from __future__ import annotations

from typing import Any


def criar_servico_langgraph(**opcoes: Any):
    """`ServicoLangGraph` montado a partir de settings (ver `langgraph_serena.criar_servico`)."""
    from app.orquestradores.langgraph_serena import criar_servico

    return criar_servico(**opcoes)


__all__ = ["criar_servico_langgraph"]
