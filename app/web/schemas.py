"""Modelos de entrada/saída da API web (estendem os contratos, sem alterá-los)."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.contracts import RespostaAtendimento, TicketHumano

TAMANHO_MAX_MENSAGEM = 1000


class PedidoChat(BaseModel):
    conversa_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]*$")
    mensagem: str = Field(min_length=1, max_length=TAMANHO_MAX_MENSAGEM)

    @field_validator("mensagem")
    @classmethod
    def _nao_vazia(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("mensagem vazia")
        return v


TEXTO_HANDOFF = "Um atendente vai continuar daqui"
TEXTO_HANDOFF_ALTA = "Prioridade máxima: um atendente vai falar com você agora"


class HandoffPublico(BaseModel):
    """O que o paciente vê de um ticket: protocolo, prioridade e um texto FIXO.

    O `TicketHumano` interno tem `motivo` (ex.: "emergencia:autolesao") e `resumo` estruturado
    para o atendente; nada disso vai ao navegador.
    """

    id: str
    prioridade: str  # "alta" | "normal"
    texto: str

    @classmethod
    def de_ticket(cls, ticket: TicketHumano) -> HandoffPublico:
        alta = ticket.prioridade == "alta"
        return cls(
            id=ticket.id,
            prioridade="alta" if alta else "normal",
            texto=TEXTO_HANDOFF_ALTA if alta else TEXTO_HANDOFF,
        )


class ClassificacaoPublica(BaseModel):
    """Só a intenção detectada (sem `justificativa` nem confiança do roteador)."""

    intencao: str
    urgente: bool = False


class RespostaChat(BaseModel):
    """DTO público da resposta do chat (não expõe dados internos do atendimento)."""

    conversa_id: str
    texto: str
    agente: str
    classificacao: ClassificacaoPublica | None = None
    handoff: HandoffPublico | None = None
    fontes: list[str] = Field(default_factory=list)
    latencia_ms: int = 0
    modo_demo: bool = False  # sem ANTHROPIC_API_KEY: resposta explicativa, sem LLM
    limite_atingido: bool = False  # 429: cota estourada
    tipo_limite: str | None = None  # "visitante" | "conversa" | "global"

    @classmethod
    def de_atendimento(cls, r: RespostaAtendimento, **extra) -> RespostaChat:
        c = r.classificacao
        return cls(
            conversa_id=r.conversa_id,
            texto=r.texto,
            agente=r.agente,
            classificacao=(
                ClassificacaoPublica(intencao=str(c.intencao), urgente=c.urgente) if c else None
            ),
            handoff=HandoffPublico.de_ticket(r.handoff) if r.handoff else None,
            fontes=list(r.fontes),
            latencia_ms=r.latencia_ms,
            **extra,
        )


class VersaoScore(BaseModel):
    """Uma versão do agente avaliada (formato flexível normalizado para o painel)."""

    nome: str
    data: str | None = None
    score: float | None = None  # 0 a 100
    sub_metricas: dict[str, float] = Field(default_factory=dict)
    n_casos: int | None = None
    arquivo: str | None = None
    custo_medio_usd: float | None = None
    latencia_p95_ms: float | None = None
    modelos: dict[str, str] = Field(default_factory=dict)


class AgentScore(BaseModel):
    versoes: list[VersaoScore] = Field(default_factory=list)
    fonte: str = "evals/results"
    disponivel: bool = False
