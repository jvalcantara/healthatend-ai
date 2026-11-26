"""CONTRATOS entre as partes do sistema.

Cada parte é construída por um agente diferente, em paralelo. Este arquivo é a fronteira:
- NÃO mude assinaturas daqui sem registrar em COORDENACAO.md (seção "Mudanças de contrato").
- Implementações concretas ficam nos módulos indicados em cada Protocol.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field

from app.relogio import agora


# ============================================================ conversa
class Papel(StrEnum):
    USUARIO = "usuario"
    ASSISTENTE = "assistente"


class Mensagem(BaseModel):
    conversa_id: str
    papel: Papel
    texto: str  # SEMPRE já mascarado (sem dados pessoais) quando persistido
    criado_em: datetime = Field(default_factory=agora)


class Intencao(StrEnum):
    AGENDAR = "agendar"
    REMARCAR = "remarcar"
    CANCELAR = "cancelar"
    CONSULTAR_AGENDAMENTOS = "consultar_agendamentos"
    COBERTURA = "cobertura"  # dúvidas sobre plano, carência, reembolso, exames...
    URGENCIA = "urgencia"
    FALAR_COM_HUMANO = "falar_com_humano"
    SAUDACAO = "saudacao"
    FORA_DO_ESCOPO = "fora_do_escopo"


class Classificacao(BaseModel):
    """Saída tipada do agente roteador."""

    intencao: Intencao
    urgente: bool = False
    confianca: float = Field(ge=0, le=1)
    justificativa: str = ""


class TicketHumano(BaseModel):
    """Criado na passagem para humano: o atendente recebe o contexto pronto."""

    id: str
    conversa_id: str
    motivo: str
    prioridade: str  # "alta" | "normal"
    resumo: str  # resumo estruturado da conversa (mascarado)
    criado_em: datetime = Field(default_factory=agora)


class Uso(BaseModel):
    tokens_entrada: int = 0
    tokens_saida: int = 0
    tokens_cache: int = 0
    custo_usd: float = 0.0


class RespostaAtendimento(BaseModel):
    """O que a API devolve ao canal (web chat) a cada mensagem do paciente."""

    conversa_id: str
    texto: str  # já DESMASCARADO para o paciente ver
    agente: str  # "roteador" | "agendamento" | "cobertura" | "handoff" | "guardrail"
    classificacao: Classificacao | None = None
    handoff: TicketHumano | None = None
    fontes: list[str] = Field(default_factory=list)  # ids/seções do manual usados
    tools_chamadas: list[str] = Field(default_factory=list)
    uso: Uso = Field(default_factory=Uso)
    latencia_ms: int = 0


class ServicoAtendimento(Protocol):
    """Implementação: app/atendimento.py (agente ATENDIMENTO).

    Consumido por: app/main.py (agente WEB) e evals/ (agente EVALS).
    Deve: mascarar PII da entrada, carregar histórico, rotear, executar especialista,
    persistir mensagens/eventos, desmascarar a saída, medir uso e latência.
    """

    async def responder(
        self, conversa_id: str, texto_usuario: str, visitante: str | None = None
    ) -> RespostaAtendimento: ...


# ============================================================ contexto (RAG / CAG)
class Trecho(BaseModel):
    id: str  # ex.: "manual#3-carencias#0"
    secao: str  # ex.: "3. Carências"
    texto: str
    score: float = 0.0


class Retriever(Protocol):
    """Implementação: app/context/rag.py (agente CONTEXTO). Consumido por ATENDIMENTO."""

    async def buscar(self, consulta: str, k: int = 4) -> list[Trecho]: ...


# CAG: `app/context/cag.py` expõe `regras_atendimento() -> str` (texto inteiro, estável,
# vai no início do system prompt para aproveitar prompt caching).


# ============================================================ persistência e métricas
class TipoEvento(StrEnum):
    CONVERSA_INICIADA = "conversa_iniciada"
    MENSAGEM_RECEBIDA = "mensagem_recebida"
    INTENCAO_DETECTADA = "intencao_detectada"
    TOOL_CHAMADA = "tool_chamada"
    AGENDAMENTO_CRIADO = "agendamento_criado"
    AGENDAMENTO_CANCELADO = "agendamento_cancelado"
    HANDOFF = "handoff"
    GUARDRAIL_ACIONADO = "guardrail_acionado"
    ERRO_LEGADO = "erro_legado"
    RESPOSTA_ENVIADA = "resposta_enviada"


class Evento(BaseModel):
    conversa_id: str
    tipo: TipoEvento
    dados: dict = Field(default_factory=dict)  # nunca com dado pessoal
    criado_em: datetime = Field(default_factory=agora)


class Metricas(BaseModel):
    """Alimenta o /painel."""

    conversas: int = 0
    mensagens: int = 0
    resolvidas_sem_humano_pct: float = 0.0
    handoffs: int = 0
    agendamentos: int = 0
    guardrails_acionados: int = 0
    latencia_media_ms: float = 0.0
    latencia_p95_ms: float = 0.0
    custo_medio_usd: float = 0.0
    legado_chamadas: int = 0
    legado_retries: int = 0
    legado_falhas_para_usuario: int = 0
    intencoes: dict[str, int] = Field(default_factory=dict)


class Repositorio(Protocol):
    """Implementações: app/storage/memoria.py e app/storage/postgres.py (agente INFRA).

    Fábrica: app/storage/__init__.py -> `get_repositorio()` (escolhe por settings.storage).
    """

    async def salvar_mensagem(self, msg: Mensagem) -> None: ...
    async def historico(self, conversa_id: str, limite: int = 20) -> list[Mensagem]: ...
    async def registrar_evento(self, evento: Evento) -> None: ...
    async def salvar_ticket(self, ticket: TicketHumano) -> None: ...
    async def salvar_cofre(self, conversa_id: str, tokens: dict[str, str]) -> None: ...
    async def carregar_cofre(self, conversa_id: str) -> dict[str, str]: ...
    async def metricas(self) -> Metricas: ...
    async def contar_msgs(
        self, visitante: str | None = None, desde: datetime | None = None
    ) -> int: ...
