"""Agente ROTEADOR: classifica a intenção (saída tipada `Classificacao`).

Barato e rápido (`settings.modelo_roteador`, Haiku). Recebe só o histórico curto
(últimas mensagens, já mascaradas) e nenhuma tool: o prompt é pequeno e estável.
"""

from __future__ import annotations

from pydantic_ai import Agent
from pydantic_ai.models import Model

from app.agents import prompts
from app.contracts import Classificacao

HISTORICO_ROTEADOR = 6  # mensagens (≈3 trocas): suficiente para "sim" / "o segundo horário"


def criar_roteador(
    modelo: Model | str, *, empresa: str = "HealthAtend.AI"
) -> Agent[None, Classificacao]:
    return Agent(
        modelo,
        output_type=Classificacao,
        instructions=prompts.ROTEADOR.replace("{empresa}", empresa),
        name="roteador",
        defer_model_check=True,
        retries=1,
        # roteador tem prompt curto (abaixo do mínimo cacheável do Haiku); não pedimos cache
        # 200 tokens (v1) estourava antes de terminar a saída estruturada em alguns casos
        model_settings={"max_tokens": 1024},
    )
