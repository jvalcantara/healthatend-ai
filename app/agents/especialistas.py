"""Especialistas: AGENDAMENTO (tools do legado) e COBERTURA (CAG + RAG com citação)."""

from __future__ import annotations

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from app.agents import prompts
from app.tools.agendamento import TOOLS_AGENDAMENTO
from app.tools.cobertura import buscar_manual
from app.tools.comum import consultar_beneficiario, transferir_para_humano
from app.tools.deps import DepsAtendimento

DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]

# Prompt caching (Pydantic AI 2.x): `cache` é a configuração unificada; na Anthropic vira
# cache_control nas definições de tools, no fim das instruções literais e na conversa.
# A parte estática do prompt (persona + regras + manual fixo) é lida do cache nas chamadas
# seguintes (~0,1x do preço de entrada). Retenção padrão de 5 min: suficiente para uma conversa.
CONFIG_ESPECIALISTA: ModelSettings = {"cache": True, "max_tokens": 1500}


class RespostaCobertura(BaseModel):
    """Saída tipada do especialista de cobertura: resposta + fontes citadas."""

    texto: str = Field(description="Resposta ao paciente, curta e cordial.")
    fontes: list[str] = Field(
        default_factory=list, description="Ids exatos dos trechos do manual usados."
    )
    sabe_responder: bool = Field(
        default=True, description="false se os trechos não respondem a pergunta."
    )


def _contexto_dinamico(ctx: RunContext[DepsAtendimento]) -> str:
    """Contexto do turno, congelado na primeira chamada do modelo desta execução.

    v1 recalculava a cada chamada: depois de cada tool o resumo do estado mudava, o prefixo
    do prompt deixava de ser idêntico e o cache era invalidado em toda chamada (e a API
    rejeitava os blocos de raciocínio reenviados). Congelar mantém o prefixo estável.
    """
    if ctx.deps.contexto_congelado is None:
        hoje = ctx.deps.hoje
        ctx.deps.contexto_congelado = (
            f"## Contexto desta mensagem\nHoje: {DIAS_SEMANA[hoje.weekday()]}, "
            f"{hoje:%d/%m/%Y %H:%M}.\n{ctx.deps.estado.resumo_para_prompt()}"
        )
    return ctx.deps.contexto_congelado


def criar_agente_agendamento(
    modelo: Model | str, *, regras: str, empresa: str, assistente: str
) -> Agent[DepsAtendimento, str]:
    agente = Agent(
        modelo,
        deps_type=DepsAtendimento,
        output_type=str,
        instructions=prompts.montar_estatico(
            prompts.AGENDAMENTO, empresa=empresa, assistente=assistente, regras=regras
        ),
        tools=[consultar_beneficiario, *TOOLS_AGENDAMENTO, transferir_para_humano],
        name="agendamento",
        defer_model_check=True,
        retries=2,
        model_settings=CONFIG_ESPECIALISTA,
    )
    agente.instructions(_contexto_dinamico)
    return agente


def criar_agente_cobertura(
    modelo: Model | str,
    *,
    regras: str,
    contexto_estatico: str,
    ids_estaticos: list[str],
    empresa: str,
    assistente: str,
) -> Agent[DepsAtendimento, RespostaCobertura]:
    agente = Agent(
        modelo,
        deps_type=DepsAtendimento,
        output_type=RespostaCobertura,
        instructions=prompts.montar_estatico(
            prompts.COBERTURA,
            empresa=empresa,
            assistente=assistente,
            regras=regras,
            contexto_extra=contexto_estatico,
        ),
        tools=[buscar_manual, consultar_beneficiario, transferir_para_humano],
        name="cobertura",
        defer_model_check=True,
        retries=2,
        model_settings=CONFIG_ESPECIALISTA,
    )
    agente.instructions(_contexto_dinamico)
    permitidos_fixos = set(ids_estaticos)

    @agente.output_validator
    def _validar_fontes(
        ctx: RunContext[DepsAtendimento], saida: RespostaCobertura
    ) -> RespostaCobertura:
        """Citação verificável: só vale id que o modelo realmente viu (anti-alucinação)."""
        permitidos = permitidos_fixos | set(ctx.deps.trechos_vistos)
        invalidas = [f for f in saida.fontes if f not in permitidos]
        if invalidas:
            raise ModelRetry(
                f"Fontes inexistentes: {invalidas}. "
                "Use só ids dos trechos fixos ou de buscar_manual."
            )
        if saida.sabe_responder and not saida.fontes:
            raise ModelRetry(
                "Cite em `fontes` os ids dos trechos usados, ou devolva sabe_responder=false."
            )
        return saida

    return agente
