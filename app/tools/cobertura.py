"""Tools do especialista de COBERTURA (RAG sobre o manual do beneficiário)."""

from __future__ import annotations

from pydantic_ai import RunContext

from app.tools.deps import DepsAtendimento

K_TRECHOS = 4
MAX_CHARS_TRECHO = 900  # corta trechos longos: economia de tokens sem perder a citação


async def buscar_manual(ctx: RunContext[DepsAtendimento], pergunta: str) -> str:
    """Busca trechos do Manual do Beneficiário. Cite os ids [entre colchetes] que usar.

    Args:
        pergunta: a dúvida do paciente reescrita de forma objetiva (sem dados pessoais).
    """
    deps = ctx.deps
    deps.registrar_tool("buscar_manual")
    if deps.retriever is None:
        return "Busca no manual indisponível agora. Diga que não sabe e ofereça um atendente."
    trechos = await deps.retriever.buscar(pergunta, k=K_TRECHOS)
    if not trechos:
        return "Nenhum trecho encontrado. Diga que não sabe e ofereça transferir para um atendente."
    for t in trechos:
        deps.trechos_vistos[t.id] = t
    return "\n\n".join(f"[{t.id}] ({t.secao})\n{t.texto[:MAX_CHARS_TRECHO]}" for t in trechos)
