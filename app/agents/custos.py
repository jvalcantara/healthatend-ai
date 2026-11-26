"""Estimativa de custo por resposta (USD), a partir do uso de tokens do Pydantic AI.

ATENÇÃO: valores são ESTIMATIVAS configuráveis (US$ por milhão de tokens), para o painel e o
README. Confira a tabela oficial de preços da Anthropic antes de citar números; ajuste aqui
ou sobrescreva passando `precos=` ao `ServicoAtendimentoPadrao`.
Cache: escrita (5 min) ≈ 1,25x a entrada; leitura ≈ 0,1x a entrada.
"""

from __future__ import annotations

from pydantic_ai.usage import RunUsage

from app.contracts import Uso

# modelo (sem prefixo do provedor) -> preços em US$ / 1M tokens
PRECOS_USD_POR_MTOK: dict[str, dict[str, float]] = {
    "claude-haiku-5-5": {
        "entrada": 1.00,
        "saida": 5.00,
        "cache_leitura": 0.10,
        "cache_escrita": 1.25,
    },
    "claude-sonnet-5-5": {
        "entrada": 3.00,
        "saida": 15.00,
        "cache_leitura": 0.30,
        "cache_escrita": 3.75,
    },
    "claude-opus-5-5": {
        "entrada": 5.00,
        "saida": 25.00,
        "cache_leitura": 0.50,
        "cache_escrita": 6.25,
    },
}
PRECO_PADRAO = PRECOS_USD_POR_MTOK[
    "claude-sonnet-5-5"
]  # modelo desconhecido: estimativa conservadora


def nome_modelo(modelo: object) -> str:
    """'anthropic:claude-haiku-5-5' ou um Model do Pydantic AI -> 'claude-haiku-5-5'."""
    nome = modelo if isinstance(modelo, str) else getattr(modelo, "model_name", str(modelo))
    return nome.split(":", 1)[-1]


def custo_usd(
    modelo: object, uso: RunUsage, precos: dict[str, dict[str, float]] | None = None
) -> float:
    tabela = (precos or PRECOS_USD_POR_MTOK).get(nome_modelo(modelo), PRECO_PADRAO)
    # No Pydantic AI, input_tokens INCLUI os tokens lidos/escritos no cache.
    sem_cache = max(uso.input_tokens - uso.cache_read_tokens - uso.cache_write_tokens, 0)
    total = (
        sem_cache * tabela["entrada"]
        + uso.cache_read_tokens * tabela["cache_leitura"]
        + uso.cache_write_tokens * tabela["cache_escrita"]
        + uso.output_tokens * tabela["saida"]
    )
    return total / 1_000_000


def somar_uso(uso: Uso, modelo: object, run: RunUsage, precos=None) -> Uso:
    return Uso(
        tokens_entrada=uso.tokens_entrada + run.input_tokens,
        tokens_saida=uso.tokens_saida + run.output_tokens,
        tokens_cache=uso.tokens_cache + run.cache_read_tokens,
        custo_usd=round(uso.custo_usd + custo_usd(modelo, run, precos), 8),
    )
