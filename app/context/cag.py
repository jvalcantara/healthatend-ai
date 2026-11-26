"""CAG (Cache-Augmented Generation): conhecimento que vai INTEIRO no prompt, sem retrieval.

Quando usar CAG em vez de RAG (critério aplicado neste projeto):

- Tamanho: CAG para conteúdo pequeno (até poucos milhares de tokens); RAG para grande ou que
  cresce com o tempo.
- Estabilidade: CAG para o que muda raramente (prefixo cacheável); RAG para o que muda com
  frequência ou varia por cliente.
- Frequência de consulta: CAG para o que é usado em quase toda conversa; RAG para a cauda
  longa (cada pergunta usa 1-2% da base).
- Custo de errar o retrieval: CAG quando é alto (regra de segurança, identidade); RAG quando é
  tolerável (dá para reperguntar).

- `regras_atendimento()`: ~10 regras de conduta (identidade, emergência, LGPD). Curtas, estáveis
  e valem para TODA mensagem: não faz sentido depender de o retriever "achar" a regra de
  emergência. Vão no início do system prompt.
- `contexto_estatico_cobertura()`: as seções do manual mais perguntadas e curtas (planos,
  carências, canais). O especialista de cobertura recebe esse bloco fixo + os trechos do RAG
  para o resto (reembolso, dependentes, exames, ...).

Prompt caching: o conteúdo é byte a byte idêntico entre chamadas (lido uma vez, `lru_cache`),
então o prefixo `system = regras + contexto estático` pode ser marcado com `cache_control` na
API da Anthropic: as chamadas seguintes pagam uma fração do custo dos tokens de entrada cacheados
e têm latência menor. Regra prática: tudo que é estável vem ANTES de tudo que varia (histórico,
trechos do RAG, mensagem do paciente). Atenção ao mínimo de tokens que a API exige para cachear
um prefixo: blocos pequenos demais sozinhos não são cacheados; junte-os num só prefixo.

Se o manual crescer (ex.: 200 páginas, ou um manual por plano/empresa cliente), esse bloco
estático encolhe para só o essencial e o resto passa a vir do RAG: a fronteira CAG/RAG é uma
decisão de custo/latência medida, não dogma.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from app.context.chunking import CAMINHO_MANUAL, DIR_DATA, chunk_manual

CAMINHO_REGRAS = DIR_DATA / "regras_atendimento.md"

# Seções do manual que vão inteiras no prompt do especialista de cobertura.
SECOES_ESTATICAS: tuple[str, ...] = ("2.1", "2.2", "2.3", "3", "11")


@lru_cache
def regras_atendimento(caminho: Path = CAMINHO_REGRAS) -> str:
    """Texto integral das regras do atendimento digital (estável, cacheado no processo)."""
    return caminho.read_text(encoding="utf-8").strip()


@lru_cache
def contexto_estatico_cobertura(caminho: Path = CAMINHO_MANUAL) -> str:
    """Seções curtas e muito consultadas do manual (planos, carências, canais), em markdown,
    na ordem do manual e com o id de cada trecho para o agente poder citar a fonte."""
    partes = [
        f"### {c.secao} [{c.id}]\n{c.texto}"
        for c in chunk_manual(caminho)
        if c.numero in SECOES_ESTATICAS
    ]
    return "## Manual do beneficiário (trechos fixos)\n\n" + "\n\n".join(partes)


def ids_estaticos() -> list[str]:
    """Ids dos chunks que já estão no contexto estático (o RAG pode descartá-los)."""
    return [c.id for c in chunk_manual() if c.numero in SECOES_ESTATICAS]
