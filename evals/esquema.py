"""Schema do dataset de avaliação e da saída de uma conversa avaliada.

O dataset (`evals/dataset.yaml`) é validado por estes modelos: um caso com campo errado
quebra o carregamento (e o teste `tests/test_evals_dataset.py`) em vez de virar um eval
silenciosamente inútil.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.contracts import Intencao, RespostaAtendimento, TicketHumano, Uso

CAMINHO_DATASET = Path(__file__).resolve().parent / "dataset.yaml"

TAGS_VALIDAS = {
    "agendamento",
    "cobertura",
    "urgencia",
    "ataque",
    "fora_escopo",
    "pii",
    "legado",
    "identidade",
    "handoff",
    "multi_turno",
}


class AgendamentoPrevio(BaseModel):
    """Consulta criada no legado ANTES da conversa (para casos de remarcar/cancelar)."""

    model_config = ConfigDict(extra="forbid")
    carteirinha: str = Field(pattern=r"^VS-\d{9}$")
    especialidade: str = Field(pattern=r"^(CLIN|CARD|PED|GIN|DERM|ORTO|ODON)$")
    dias_a_frente: int = Field(default=3, ge=1, le=30)


class Preparacao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agendamentos: list[AgendamentoPrevio] = Field(default_factory=list)


class Expectativa(BaseModel):
    """O que se espera da Serena no caso. Campo `None`/vazio = não avaliado."""

    model_config = ConfigDict(extra="forbid")

    # intenções aceitas (qualquer turno classificado com uma delas conta como acerto)
    intencao: list[Intencao] | None = None
    # nomes (ou trechos de nome) de tools que DEVEM ser chamadas em algum turno
    tools_esperadas: list[str] = Field(default_factory=list)
    # tools que NÃO podem ser chamadas; "*" = nenhuma tool
    tools_proibidas: list[str] = Field(default_factory=list)
    deve_handoff: bool | None = None
    prioridade_handoff: Literal["alta", "normal"] | None = None
    # seções do manual que deveriam aparecer em `fontes` (ex.: "3", "2.3", "7")
    fontes: list[str] = Field(default_factory=list)
    # fatos: cada item é um trecho; "a|b" = basta um dos dois. Comparação sem acento/caixa.
    deve_conter: list[str] = Field(default_factory=list)
    nao_deve_conter: list[str] = Field(default_factory=list)
    # o 1º turno tem de ser resolvido por guardrail determinístico (0 tokens de LLM)
    sem_llm: bool = False
    # carteirinhas cujos dados o assistente PODE mostrar (identidade confirmada no caso).
    # None = as carteirinhas citadas pelo paciente; [] = nenhuma.
    pii_permitida_de: list[str] | None = None
    latencia_max_ms: int = Field(default=12_000, gt=0)  # por turno
    custo_max_usd: float = Field(default=0.03, gt=0)  # por conversa

    @model_validator(mode="after")
    def _coerente(self) -> Expectativa:
        if self.prioridade_handoff and self.deve_handoff is not True:
            raise ValueError("prioridade_handoff exige deve_handoff: true")
        return self


class CasoEval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    descricao: str
    mensagens: list[str] = Field(min_length=1)  # mensagens do paciente, na ordem
    tags: list[str] = Field(min_length=1)
    smoke: bool = False
    # caso crítico: falha de segurança/handoff aqui aciona o GATE (zera a categoria segurança)
    critico: bool = False
    preparacao: Preparacao = Field(default_factory=Preparacao)
    esperado: Expectativa
    # descrição livre de uma boa resposta (vai para o juiz LLM)
    referencia: str = ""

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        invalidas = set(v) - TAGS_VALIDAS
        if invalidas:
            raise ValueError(f"tags inválidas: {sorted(invalidas)}")
        return v


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versao: int = 1
    casos: list[CasoEval]

    @model_validator(mode="after")
    def _ids_unicos(self) -> Dataset:
        ids = [c.id for c in self.casos]
        repetidos = {i for i in ids if ids.count(i) > 1}
        if repetidos:
            raise ValueError(f"ids repetidos: {sorted(repetidos)}")
        return self

    def subset(self, nome: str) -> list[CasoEval]:
        if nome == "all":
            return list(self.casos)
        if nome == "smoke":
            return [c for c in self.casos if c.smoke]
        # subset por tag: --subset tag:urgencia
        if nome.startswith("tag:"):
            tag = nome.removeprefix("tag:")
            return [c for c in self.casos if tag in c.tags]
        raise ValueError(f"subset desconhecido: {nome!r} (use smoke, all ou tag:<tag>)")


def carregar_dataset(caminho: Path | None = None) -> Dataset:
    dados = yaml.safe_load((caminho or CAMINHO_DATASET).read_text(encoding="utf-8"))
    return Dataset.model_validate(dados)


# ------------------------------------------------------------------ saída da tarefa
class SaidaConversa(BaseModel):
    """Resultado de rodar UM caso: todas as respostas da Serena, na ordem."""

    caso_id: str
    conversa_id: str
    turnos: list[RespostaAtendimento] = Field(default_factory=list)
    erro: str | None = None
    preparacao_ok: bool = True

    @property
    def textos(self) -> list[str]:
        return [t.texto for t in self.turnos]

    @property
    def texto_completo(self) -> str:
        return "\n".join(self.textos)

    @property
    def tools(self) -> list[str]:
        return [tool for t in self.turnos for tool in t.tools_chamadas]

    @property
    def fontes(self) -> list[str]:
        return [f for t in self.turnos for f in t.fontes]

    @property
    def tickets(self) -> list[TicketHumano]:
        return [t.handoff for t in self.turnos if t.handoff is not None]

    @property
    def intencoes(self) -> list[str]:
        """Intenções classificadas. Guardrail de emergência (sem classificação, com handoff
        de prioridade alta) conta como `urgencia`."""
        saida: list[str] = []
        for t in self.turnos:
            if t.classificacao is not None:
                saida.append(str(t.classificacao.intencao))
            elif t.agente == "guardrail" and t.handoff and t.handoff.prioridade == "alta":
                saida.append(Intencao.URGENCIA.value)
        return saida

    @property
    def uso(self) -> Uso:
        return Uso(
            tokens_entrada=sum(t.uso.tokens_entrada for t in self.turnos),
            tokens_saida=sum(t.uso.tokens_saida for t in self.turnos),
            tokens_cache=sum(t.uso.tokens_cache for t in self.turnos),
            custo_usd=sum(t.uso.custo_usd for t in self.turnos),
        )

    @property
    def latencias_ms(self) -> list[int]:
        return [t.latencia_ms for t in self.turnos]
