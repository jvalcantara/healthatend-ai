"""Engenharia de contexto: RAG híbrido (pgvector + full-text) e CAG (regras no prompt).

API pública:
- `get_retriever()` -> Retriever (`await r.buscar(consulta, k=4)` -> list[Trecho])
- `regras_atendimento()` / `contexto_estatico_cobertura()` / `ids_estaticos()` (CAG)
"""

from app.context.cag import contexto_estatico_cobertura, ids_estaticos, regras_atendimento
from app.context.rag import RetrieverMemoria, RetrieverPgvector, get_retriever

__all__ = [
    "RetrieverMemoria",
    "RetrieverPgvector",
    "contexto_estatico_cobertura",
    "get_retriever",
    "ids_estaticos",
    "regras_atendimento",
]
