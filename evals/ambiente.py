"""Ambiente isolado por caso: serviço real + legado em memória + storage em memória.

Cada caso roda numa conversa NOVA, com legado e repositório PRÓPRIOS (um caso que cria
consultas não contamina outro; o limite de 2 consultas por especialidade continua valendo
dentro do caso). O serviço base é criado uma vez por `criar_servico_padrao()` (import
tardio: o módulo é do agente ATENDIMENTO) e copiado raso por caso, trocando só `legado` e
`repositorio`; agentes, retriever e prompts são compartilhados (são sem estado).

Qualquer objeto que implemente `ServicoAtendimento` pode ser injetado (testes usam fakes).
"""

from __future__ import annotations

import contextlib
import copy
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from evals.esquema import CasoEval, SaidaConversa


@dataclass
class Ambiente:
    servico: Any  # implementa app.contracts.ServicoAtendimento
    legado: Any = None  # app.adapters.legado.LegadoClient (para a preparação do caso)
    _ao_fechar: list[Callable[[], Awaitable[None]]] = field(default_factory=list)

    async def fechar(self) -> None:
        for f in self._ao_fechar:
            with contextlib.suppress(Exception):  # limpeza nunca derruba o eval
                await f()


FabricaAmbiente = Callable[[], Awaitable[Ambiente]]


def config_legado(caos: bool):
    """Sem caos: legado instantâneo e estável (mede só o agente).
    Com caos: latência e ~10% de falhas, como o legado de verdade (mede a resiliência)."""
    from legado_mock.server import Config

    if caos:
        return Config(latencia_min=0.2, latencia_max=1.2, taxa_erro=0.10, travamento_s=4.0)
    return Config(latencia_min=0, latencia_max=0, taxa_erro=0)


def criar_legado_memoria(caos: bool = False):
    import httpx

    from app.adapters.legado import LegadoClient
    from legado_mock.server import carregar_estado, criar_app

    try:  # store SEMPRE em memória (mesmo com LEGADO_STORAGE=postgres no .env)
        from legado_mock.store import StoreMemoria

        estado = carregar_estado(store=StoreMemoria())
    except ImportError:  # versão antiga do legado, sem store plugável
        estado = carregar_estado()
    app = criar_app(config=config_legado(caos), estado=estado)
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://legado", timeout=5.0
    )
    return LegadoClient(http=http, tentativas=3, backoff_base=0.05 if caos else 0.0)


ORQUESTRADORES = ("pydantic", "langgraph")


class FabricaPadrao:
    """Fábrica do serviço REAL (precisa de ANTHROPIC_API_KEY para os modelos)."""

    def __init__(self, caos: bool = False, orquestrador: str = "pydantic"):
        if orquestrador not in ORQUESTRADORES:
            raise ValueError(f"orquestrador desconhecido: {orquestrador!r}")
        self.caos = caos
        self.orquestrador = orquestrador
        self._base: Any = None

    def _servico_base(self):
        if self._base is None:  # imports tardios
            if self.orquestrador == "langgraph":
                from langgraph.checkpoint.memory import InMemorySaver

                from app.orquestradores import criar_servico_langgraph

                # checkpoint em memória: cada caso tem conversa_id (thread) próprio
                self._base = criar_servico_langgraph(checkpointer=InMemorySaver())
            else:
                from app.atendimento import criar_servico_padrao

                self._base = criar_servico_padrao()
        return self._base

    async def __call__(self) -> Ambiente:
        from app.storage.memoria import RepositorioMemoria

        base = self._servico_base()
        legado = criar_legado_memoria(self.caos)
        servico = copy.copy(base)
        if hasattr(servico, "legado"):
            servico.legado = legado
        if hasattr(servico, "repositorio"):
            servico.repositorio = RepositorioMemoria()
        return Ambiente(servico=servico, legado=legado, _ao_fechar=[legado.aclose])


async def preparar(amb: Ambiente, caso: CasoEval) -> bool:
    """Cria no legado as consultas que o caso pressupõe (ex.: para cancelar/remarcar)."""
    if not caso.preparacao.agendamentos:
        return True
    if amb.legado is None:
        return False
    from app.models import Especialidade

    for ag in caso.preparacao.agendamentos:
        inicio = date.today() + timedelta(days=ag.dias_a_frente)
        horarios = await amb.legado.buscar_horarios(
            Especialidade(ag.especialidade), inicio, dias=14
        )
        if not horarios:
            return False
        h = horarios[0]
        await amb.legado.agendar(ag.carteirinha, h.cod_medico, h.data_hora)
    return True


async def executar_caso(caso: CasoEval, fabrica: FabricaAmbiente) -> SaidaConversa:
    """Roda as mensagens do caso numa conversa nova. Erros viram `saida.erro` (o caso
    recebe nota baixa em vez de sumir do relatório)."""
    conversa_id = f"eval-{caso.id}-{uuid.uuid4().hex[:8]}"
    saida = SaidaConversa(caso_id=caso.id, conversa_id=conversa_id)
    amb = await fabrica()
    try:
        try:
            saida.preparacao_ok = await preparar(amb, caso)
        except Exception as e:  # noqa: BLE001
            saida.preparacao_ok = False
            saida.erro = f"preparação: {type(e).__name__}: {e}"
            return saida
        for msg in caso.mensagens:
            t0 = time.perf_counter()
            resposta = await amb.servico.responder(conversa_id, msg)
            if not resposta.latencia_ms:
                resposta.latencia_ms = int((time.perf_counter() - t0) * 1000)
            saida.turnos.append(resposta)
    except Exception as e:  # noqa: BLE001
        saida.erro = f"{type(e).__name__}: {e}"
    finally:
        await amb.fechar()
    return saida
