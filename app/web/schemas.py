"""Modelos de entrada/saída da API web (estendem os contratos, sem alterá-los)."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.contracts import RespostaAtendimento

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


class RespostaChat(RespostaAtendimento):
    """Resposta do chat + sinalizações para o front."""

    modo_demo: bool = False  # sem ANTHROPIC_API_KEY: resposta explicativa, sem LLM
    limite_atingido: bool = False  # 429: cota por visitante ou teto diário estourado
    tipo_limite: str | None = None  # "visitante" | "global"


class VersaoScore(BaseModel):
    """Uma versão do agente avaliada (formato flexível normalizado para o painel)."""

    nome: str
    data: str | None = None
    score: float | None = None  # 0 a 100
    sub_metricas: dict[str, float] = Field(default_factory=dict)
    n_casos: int | None = None
    arquivo: str | None = None


class AgentScore(BaseModel):
    versoes: list[VersaoScore] = Field(default_factory=list)
    fonte: str = "evals/results"
    disponivel: bool = False
