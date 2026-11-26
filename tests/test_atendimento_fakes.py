"""Fakes e roteiros de LLM usados pelos testes de atendimento/agentes (sem testes aqui)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.contracts import Evento, Mensagem, Metricas, TicketHumano, TipoEvento, Trecho


class RepositorioFake:
    """Implementa o Protocol Repositorio em memória (independente do app/storage)."""

    def __init__(self) -> None:
        self.mensagens: dict[str, list[Mensagem]] = {}
        self.eventos: list[Evento] = []
        self.tickets: list[TicketHumano] = []
        self.cofres: dict[str, dict[str, str]] = {}

    async def salvar_mensagem(self, msg: Mensagem) -> None:
        self.mensagens.setdefault(msg.conversa_id, []).append(msg)

    async def historico(self, conversa_id: str, limite: int = 20) -> list[Mensagem]:
        return list(self.mensagens.get(conversa_id, []))[-limite:]

    async def registrar_evento(self, evento: Evento) -> None:
        self.eventos.append(evento)

    async def salvar_ticket(self, ticket: TicketHumano) -> None:
        self.tickets.append(ticket)

    async def salvar_cofre(self, conversa_id: str, tokens: dict[str, str]) -> None:
        self.cofres.setdefault(conversa_id, {}).update(tokens)

    async def carregar_cofre(self, conversa_id: str) -> dict[str, str]:
        return dict(self.cofres.get(conversa_id, {}))

    async def metricas(self) -> Metricas:
        return Metricas()

    async def contar_msgs(self, visitante=None, desde=None) -> int:
        return sum(1 for e in self.eventos if e.tipo == TipoEvento.MENSAGEM_RECEBIDA)

    def eventos_do_tipo(self, tipo: TipoEvento) -> list[Evento]:
        return [e for e in self.eventos if e.tipo == tipo]


class RetrieverFake:
    def __init__(self, trechos: list[Trecho]):
        self.trechos = trechos
        self.consultas: list[str] = []

    async def buscar(self, consulta: str, k: int = 4) -> list[Trecho]:
        self.consultas.append(consulta)
        palavras = {p for p in consulta.lower().split() if len(p) > 3}
        achados = [t for t in self.trechos if palavras & set(t.texto.lower().split())]
        return achados[:k]


# ------------------------------------------------------------------ apoio ao FunctionModel
def turno_atual(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Mensagens desde o último prompt do usuário (o 'run' corrente)."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if isinstance(m, ModelRequest) and any(isinstance(p, UserPromptPart) for p in m.parts):
            return messages[i:]
    return messages


def ultimo_prompt(messages: list[ModelMessage]) -> str:
    for p in turno_atual(messages)[0].parts:
        if isinstance(p, UserPromptPart):
            return p.content if isinstance(p.content, str) else str(p.content)
    return ""


def retornos(messages: list[ModelMessage]) -> dict[str, str]:
    """tool_name -> conteúdo do último retorno no turno corrente."""
    saida: dict[str, str] = {}
    for m in turno_atual(messages):
        for p in m.parts:
            if isinstance(p, ToolReturnPart):
                saida[p.tool_name] = str(p.content)
            elif isinstance(p, RetryPromptPart) and p.tool_name:
                saida[p.tool_name] = "RETRY: " + str(p.content)
    return saida


def chamar(tool: str, **args) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool, args)])


def texto(t: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(t)])


def saida_estruturada(info: AgentInfo, **dados) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, dados)])


class LLMRoteirizado:
    """FunctionModel que despacha para roteiros por agente e grava TUDO o que o 'LLM' viu."""

    def __init__(
        self,
        roteador: Callable[[list[ModelMessage], AgentInfo], ModelResponse] | None = None,
        agendamento: Callable[[list[ModelMessage], AgentInfo], ModelResponse] | None = None,
        cobertura: Callable[[list[ModelMessage], AgentInfo], ModelResponse] | None = None,
    ):
        self.roteiros = {"roteador": roteador, "agendamento": agendamento, "cobertura": cobertura}
        self.chamadas: dict[str, int] = {"roteador": 0, "agendamento": 0, "cobertura": 0}
        self.vistos: list[str] = []  # serialização de tudo o que foi enviado ao "modelo"

    def _qual(self, info: AgentInfo) -> str:
        nomes = {t.name for t in info.function_tools}
        if "agendar" in nomes:
            return "agendamento"
        if "buscar_manual" in nomes:
            return "cobertura"
        return "roteador"

    def _gravar(self, messages: list[ModelMessage], info: AgentInfo) -> None:
        self.vistos.append(info.instructions or "")
        for m in messages:
            for p in m.parts:
                conteudo = getattr(p, "content", None)
                args = getattr(p, "args", None)
                self.vistos.append(str(conteudo) if conteudo is not None else "")
                if args is not None:
                    self.vistos.append(
                        json.dumps(args, default=str) if not isinstance(args, str) else args
                    )

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self._gravar(messages, info)
        qual = self._qual(info)
        self.chamadas[qual] += 1
        roteiro = self.roteiros[qual]
        if roteiro is None:
            raise AssertionError(f"agente {qual} não deveria ser chamado")
        return roteiro(messages, info)

    def modelo(self) -> FunctionModel:
        return FunctionModel(self)

    def tudo_visto(self) -> str:
        return "\n".join(self.vistos)


def roteador_por_palavras(regras: dict[str, str], padrao: str = "fora_do_escopo"):
    """Roteador fake: primeira palavra-chave encontrada no último prompt define a intenção."""

    def _f(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        msg = ultimo_prompt(messages).lower()
        intencao = next((i for chave, i in regras.items() if chave in msg), padrao)
        return saida_estruturada(
            info,
            intencao=intencao,
            urgente=intencao == "urgencia",
            confianca=0.95,
            justificativa="teste",
        )

    return _f


def dt_iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")
