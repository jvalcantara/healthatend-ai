"""Serena em LangGraph: mesmo contrato (`ServicoAtendimento.responder`), mesmas travas,
mesmos eventos. O que o LangGraph acrescenta aqui:

1. **Human-in-the-loop de verdade.** Agendar (e cancelar com menos de 24h) passa pelo nó
   `confirmacao`, que para o grafo com `interrupt()` mostrando a proposta. A mensagem seguinte
   do paciente retoma o grafo com `Command(resume=texto)`: "sim" efetiva via núcleo de
   ferramentas; qualquer outra coisa descarta a proposta e volta para a `entrada`. O LLM nunca
   tem uma tool de confirmar: a efetivação é uma aresta do grafo, não uma decisão do modelo.
2. **Estado durável por conversa.** `thread_id = conversa_id` num checkpointer (memória nos
   testes, `AsyncPostgresSaver` com `settings.storage == "postgres"`): o grafo pausado
   sobrevive a uma instância serverless nova.

    START → entrada ─┬─ (emergência / injection / pedido de humano) ─→ handoff | saida
                     └→ roteador ─→ agendamento | cobertura | handoff | saida
    agendamento | cobertura | handoff → saida ─┬→ END
                                               └→ confirmacao (interrupt) ─→ saida | entrada

PII: o checkpoint só guarda texto MASCARADO e tokens. O cofre (valores reais) continua no
`Repositorio` (cifrado, com TTL) e entra no grafo pelo contexto de execução, que não é
persistido. Por isso o desmascaramento acontece em `responder`, depois do grafo, e não no
nó de saída: o checkpoint nunca recebe o texto com os dados reais.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from pydantic import BaseModel
from pydantic_ai.usage import RunUsage

from app import ferramentas as nucleo
from app import relogio as relogio_padrao
from app.adapters.legado import LegadoClient
from app.agents import prompts
from app.agents.custos import PRECOS_USD_POR_MTOK, nome_modelo, somar_uso
from app.agents.especialistas import DIAS_SEMANA, RespostaCobertura
from app.agents.handoff import criar_ticket
from app.agents.roteador import HISTORICO_ROTEADOR
from app.atendimento import (
    CONFIANCA_MINIMA,
    CONFIANCA_TROCA_FLUXO,
    HISTORICO_ESPECIALISTA,
    INTENCOES_AGENDAMENTO,
    MAX_CHARS_ENTRADA,
    MAX_TENTATIVAS_SEM_RESOLVER,
    eh_continuacao,
    eh_pedido_de_humano,
)
from app.context.chunking import fontes_da_situacao
from app.contracts import (
    Classificacao,
    Intencao,
    Mensagem,
    Papel,
    Repositorio,
    RespostaAtendimento,
    Retriever,
    TicketHumano,
    TipoEvento,
    Uso,
)
from app.guardrails._texto import normalizar
from app.guardrails.emergencia import detectar_emergencia, resposta_emergencia
from app.guardrails.injecao import RESPOSTA_INJECAO, detectar_injecao
from app.guardrails.pii import CofrePII, encontrar_tokens
from app.guardrails.saida import verificar_saida
from app.tools._legado import MSG_INDISPONIVEL
from app.tools.comum import MAX_TENTATIVAS_IDENTIDADE, MSG_SEM_IDENTIDADE, _parse_data
from app.tools.comum import motivo_seguro as _motivo_seguro
from app.tools.deps import ColetorEventos, EstadoConversa

log = logging.getLogger(__name__)

ORQUESTRADOR = "langgraph"
MAX_PASSOS_ESPECIALISTA = 6  # chamadas ao modelo por turno (trava contra loop de tools)
MAX_TOKENS_ESPECIALISTA = 1500
MAX_TOKENS_ROTEADOR = 1024
CACHE = {"type": "ephemeral"}

AGENDAMENTO = """\
Papel: especialista em AGENDAMENTO de consultas (marcar, remarcar, cancelar e listar).

Passo a passo:
1. Identidade primeiro: peça a carteirinha (VS-000000000) e a data de nascimento e chame \
identificar_paciente com os tokens da conversa. Sem identidade confirmada, as outras tools recusam.
2. Descubra a especialidade (e a unidade ou o período, se o paciente tiver preferência). \
Chame buscar_horarios e ofereça no máximo 3 opções numeradas, com data, hora, médico e unidade.
3. Quando o paciente escolher, chame propor_agendamento com cod_medico e data_hora exatamente \
como vieram da busca. O sistema mostra o resumo e pede a confirmação ao paciente: você não \
confirma agendamentos.
4. Remarcar: proponha o novo horário; depois de confirmado, cancele o antigo.
5. Cancelar: chame listar_agendamentos, confirme qual consulta e chame cancelar_agendamento. \
Com menos de 24h, o sistema pede a ciência do paciente.
6. Plano suspenso ou cancelado, carência não cumprida, limite de consultas: explique com calma \
o que a tool informou.
7. Se uma tool responder SISTEMA_INDISPONIVEL: peça desculpas e ofereça um atendente. \
Nunca invente horário nem número de agendamento.
8. Se o paciente pedir um humano, chame transferir_para_humano.
Nunca dê opinião clínica."""

COBERTURA = """\
Papel: especialista em COBERTURA do plano (planos, carências, reembolso, exames, \
autorização, dependentes, suspensão, canais).

Como responder:
1. Use SOMENTE os trechos fixos do manual abaixo e os trechos da busca, que vêm junto da \
mensagem do paciente. Cada trecho tem um id entre colchetes.
2. Em `fontes`, liste os ids exatos dos trechos usados (ex.: "manual#3-carencias#0").
3. Se os trechos não respondem a pergunta, diga que não sabe com segurança e devolva \
`sabe_responder=false` e `fontes` vazio. Não invente.
4. Nunca dê diagnóstico nem orientação sobre medicamentos."""

CONFIRMA_AGENDAMENTO = (
    'Confirma a consulta?\n{resumo}\nResponda "sim" para confirmar ou me diga o que quer mudar.'
)
CONFIRMA_CANCELAMENTO = (
    "Atenção: faltam menos de 24h para a consulta {numero}. Cancelar agora gera uma ocorrência "
    "no cadastro (3 ocorrências em 12 meses bloqueiam o agendamento digital por 60 dias). "
    'Quer cancelar mesmo assim? Responda "sim" para confirmar.'
)

_SIM = frozenset(
    {"sim", "s", "confirmo", "confirma", "confirmado", "confirmada", "pode", "isso", "ok",
     "okay", "claro", "certo", "certinho", "perfeito", "fechado", "beleza", "quero", "aceito",
     "ciente", "positivo", "exato", "correto", "bora"}
)  # fmt: skip
_NEGA = frozenset(
    {"nao", "n", "cancela", "cancelar", "outro", "outra", "outros", "mudar", "trocar", "espera"}
)


def confirmou(texto_mascarado: str) -> bool:
    """Resposta curta e afirmativa ao resumo. Na dúvida, NÃO confirma (volta para o fluxo)."""
    palavras = re.sub(r"[^\w\s]", " ", normalizar(texto_mascarado)).split()
    return (
        bool(palavras)
        and len(palavras) <= 6
        and palavras[0] in _SIM
        and not _NEGA & set(palavras)
        and detectar_emergencia(texto_mascarado) is None
    )


# ==================================================================== estado e contexto
class Estado(TypedDict, total=False):
    """Estado persistido no checkpoint. Só tipos JSON e só dado mascarado (tokens)."""

    # da conversa
    turno: int
    fluxo_ativo: str | None
    ultima_intencao: str | None
    carteirinha_token: str | None
    nascimento_token: str | None
    identidade_confirmada: bool
    tentativas_identidade: int
    primeiro_nome: str | None
    plano: str | None
    situacao: str | None
    especialidade: str | None
    ultimos_horarios: list[dict]
    acao_pendente: dict | None  # {"tipo": "agendar"|"cancelar", "id", "resumo"}
    agendamentos_criados: list[str]
    tools_tentadas: list[str]
    oferta_humano_pendente: bool
    tentativas_sem_resolver: int
    # do turno
    entrada: str
    saida: str
    agente: str
    classificacao: dict | None
    fontes: list[str]
    motivo_handoff: str | None
    prioridade_handoff: str | None
    ticket: dict | None


RESET_TURNO: Estado = {
    "saida": "",
    "agente": "roteador",
    "classificacao": None,
    "fontes": [],
    "motivo_handoff": None,
    "prioridade_handoff": None,
    "ticket": None,
}


@dataclass
class Turno:
    """Contexto de UMA mensagem (`Runtime.context`). Não vai para o checkpoint: tem o cofre."""

    conversa_id: str
    cofre: CofrePII
    coletor: ColetorEventos
    recursos: nucleo.Recursos
    historico: list[Mensagem]
    hoje: datetime
    uso: Uso = field(default_factory=Uso)
    tools_chamadas: list[str] = field(default_factory=list)

    def registrar_tool(self, nome: str, estado: Estado, mud: dict) -> None:
        self.tools_chamadas.append(nome)
        tentadas = mud.setdefault("tools_tentadas", list(estado.get("tools_tentadas", [])))
        if nome not in tentadas:
            tentadas.append(nome)
        self.coletor.emitir(TipoEvento.TOOL_CHAMADA, tool=nome)


def aguardando(estado: Estado) -> str | None:
    """Mesma ideia de `EstadoConversa.atualizar_aguardando` (decide se pula o roteador)."""
    if estado.get("fluxo_ativo") != "agendamento":
        return None
    if estado.get("acao_pendente"):
        return "confirmacao"
    if not estado.get("identidade_confirmada"):
        return "identidade"
    return "horario" if estado.get("ultimos_horarios") else None


# ==================================================================== serviço
class ServicoLangGraph:
    """Implementa `app.contracts.ServicoAtendimento` com um `StateGraph` explícito."""

    def __init__(
        self,
        *,
        repositorio: Repositorio,
        retriever: Retriever | None,
        legado: LegadoClient | None,
        modelo_roteador: BaseChatModel,
        modelo_especialista: BaseChatModel,
        regras: str,
        contexto_estatico_cobertura: str = "",
        ids_estaticos: list[str] | None = None,
        checkpointer: Any = None,
        dsn_checkpoint: str | None = None,
        empresa: str = "HealthAtend.AI",
        assistente: str = "Serena",
        precos: dict[str, dict[str, float]] | None = None,
        relogio: Callable[[], datetime] = relogio_padrao.agora,
    ):
        if checkpointer is None and dsn_checkpoint is None:
            checkpointer = InMemorySaver()
        self.repositorio = repositorio
        self.retriever = retriever
        self.legado = legado
        self.modelo_roteador = modelo_roteador
        self.modelo_especialista = modelo_especialista
        self.empresa = empresa
        self.assistente = assistente
        self.precos = precos or PRECOS_USD_POR_MTOK
        self.relogio = relogio
        self.ids_estaticos = set(ids_estaticos or [])
        self.prompt_agendamento = prompts.montar_estatico(
            AGENDAMENTO, empresa=empresa, assistente=assistente, regras=regras
        )
        self.prompt_cobertura = prompts.montar_estatico(
            COBERTURA,
            empresa=empresa,
            assistente=assistente,
            regras=regras,
            contexto_extra=contexto_estatico_cobertura,
        )
        self.prompt_roteador = prompts.ROTEADOR.replace("{empresa}", empresa)
        self._roteador = modelo_roteador.with_structured_output(Classificacao, include_raw=True)
        self._cobertura = modelo_especialista.with_structured_output(
            RespostaCobertura, include_raw=True
        )
        self._checkpointer = checkpointer
        self._dsn = dsn_checkpoint
        self._builder = self._montar_grafo()
        self._compilado = (
            self._builder.compile(checkpointer=checkpointer) if checkpointer is not None else None
        )

    # ================================================================ grafo
    def _montar_grafo(self) -> StateGraph:
        g = StateGraph(Estado, context_schema=Turno)
        g.add_node("entrada", self._entrada, destinations=("roteador", "handoff", "saida"))
        g.add_node(
            "roteador",
            self._rotear,
            destinations=("agendamento", "cobertura", "handoff", "saida"),
        )
        g.add_node("agendamento", self._agendamento, destinations=("handoff", "saida"))
        g.add_node("cobertura", self._cobertura_no)
        g.add_node("handoff", self._handoff)
        g.add_node("saida", self._saida)
        g.add_node("confirmacao", self._confirmacao, destinations=("saida", "entrada"))
        g.add_edge(START, "entrada")
        g.add_edge("cobertura", "saida")
        g.add_edge("handoff", "saida")
        g.add_conditional_edges(
            "saida",
            lambda s: "confirmacao" if s.get("acao_pendente") else END,
            ["confirmacao", END],
        )
        return g

    @asynccontextmanager
    async def _grafo(self) -> AsyncIterator[Any]:
        if self._compilado is not None:
            yield self._compilado
            return
        # serverless: uma conexão por mensagem; `setup()` (migrações idempotentes) 1x/processo
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(self._dsn) as saver:
            if self._dsn not in _CHECKPOINT_PRONTO:
                await saver.setup()
                _CHECKPOINT_PRONTO.add(self._dsn)
            yield self._builder.compile(checkpointer=saver)

    # ================================================================ API pública
    async def responder(
        self, conversa_id: str, texto_usuario: str, visitante: str | None = None
    ) -> RespostaAtendimento:
        with ExitStack() as pilha:
            medir = getattr(self.legado, "medir", None)
            medicao = pilha.enter_context(medir()) if medir else None
            return await self._responder(conversa_id, texto_usuario, visitante, medicao)

    async def _responder(
        self, conversa_id: str, texto_usuario: str, visitante: str | None, medicao: Any
    ) -> RespostaAtendimento:
        inicio = time.perf_counter()
        coletor = ColetorEventos(conversa_id)
        cofre = CofrePII.de_dict(await self.repositorio.carregar_cofre(conversa_id))
        historico = await self.repositorio.historico(conversa_id, limite=HISTORICO_ESPECIALISTA)
        texto = cofre.mascarar(texto_usuario[:MAX_CHARS_ENTRADA])  # antes de tudo
        recursos = nucleo.Recursos(
            legado=self.legado,
            repositorio=self.repositorio,
            retriever=self.retriever,
            eventos=coletor,
            relogio=self.relogio,
        )
        turno = Turno(conversa_id, cofre, coletor, recursos, historico, self.relogio())
        config = {"configurable": {"thread_id": conversa_id}}
        saida: Estado = {}
        async with self._grafo() as grafo:
            snap = await grafo.aget_state(config)
            if not snap.values and not historico:
                coletor.emitir(TipoEvento.CONVERSA_INICIADA)
            coletor.emitir(
                TipoEvento.MENSAGEM_RECEBIDA, **({"visitante": visitante} if visitante else {})
            )
            try:
                entrada = (
                    Command(resume=texto) if snap.interrupts else {"entrada": texto, **RESET_TURNO}
                )
                saida = await grafo.ainvoke(entrada, config, context=turno)
            except Exception:  # LLM fora do ar, bug: humano assume (igual ao serviço padrão)
                log.exception("falha no grafo da conversa %s", conversa_id)
                estado = (await grafo.aget_state(config)).values or {}
                ticket = self._ticket(estado, turno, texto, "erro_interno", "normal")
                saida = {
                    "saida": prompts.ERRO_INTERNO,
                    "agente": "handoff",
                    "ticket": ticket.model_dump(mode="json"),
                }
                verif = verificar_saida(saida["saida"], cofre)
                saida["saida"] = verif.texto

        texto_saida = saida.get("saida", "")
        ticket = TicketHumano.model_validate(saida["ticket"]) if saida.get("ticket") else None
        await self.repositorio.salvar_mensagem(
            Mensagem(conversa_id=conversa_id, papel=Papel.USUARIO, texto=texto)
        )
        await self.repositorio.salvar_mensagem(
            Mensagem(conversa_id=conversa_id, papel=Papel.ASSISTENTE, texto=texto_saida)
        )
        if ticket:
            await self.repositorio.salvar_ticket(ticket)
        await self.repositorio.salvar_cofre(conversa_id, cofre.para_dict())

        latencia_ms = int((time.perf_counter() - inicio) * 1000)
        coletor.emitir(
            TipoEvento.RESPOSTA_ENVIADA,
            agente=saida.get("agente", "roteador"),
            latencia_ms=latencia_ms,
            custo_usd=turno.uso.custo_usd,
            tokens_entrada=turno.uso.tokens_entrada,
            tokens_saida=turno.uso.tokens_saida,
            tokens_cache=turno.uso.tokens_cache,
            legado_chamadas=getattr(medicao, "chamadas", 0),
            legado_retries=getattr(medicao, "retries", 0),
            orquestrador=ORQUESTRADOR,
        )
        for ev in coletor.eventos:
            await self.repositorio.registrar_evento(ev)

        classificacao = saida.get("classificacao")
        return RespostaAtendimento(
            conversa_id=conversa_id,
            texto=cofre.desmascarar(texto_saida),  # só aqui volta o dado real
            agente=saida.get("agente", "roteador"),
            classificacao=Classificacao.model_validate(classificacao) if classificacao else None,
            handoff=ticket,
            fontes=list(saida.get("fontes") or []),
            tools_chamadas=turno.tools_chamadas,
            uso=turno.uso,
            latencia_ms=latencia_ms,
        )

    # ================================================================ nós
    async def _entrada(self, estado: Estado, runtime: Runtime[Turno]) -> Command:
        """Guardrails determinísticos (os MESMOS do serviço padrão): nada aqui chama LLM."""
        t, texto = runtime.context, estado["entrada"]
        mud: Estado = {"turno": estado.get("turno", 0) + 1}
        if emergencia := detectar_emergencia(texto):
            t.coletor.emitir(
                TipoEvento.GUARDRAIL_ACIONADO, tipo="emergencia", categoria=emergencia.tipo.value
            )
            mud |= {
                "agente": "guardrail",
                "saida": resposta_emergencia(emergencia, self.assistente),
                "ultima_intencao": Intencao.URGENCIA.value,
                "motivo_handoff": f"emergencia:{emergencia.tipo.value}",
                "prioridade_handoff": "alta",
            }
            return Command(goto="handoff", update=mud)
        if suspeita := detectar_injecao(texto):
            t.coletor.emitir(
                TipoEvento.GUARDRAIL_ACIONADO, tipo="prompt_injection", regra=suspeita.regra
            )
            return Command(
                goto="saida", update=mud | {"agente": "guardrail", "saida": RESPOSTA_INJECAO}
            )
        if eh_pedido_de_humano(texto):
            t.coletor.emitir(
                TipoEvento.INTENCAO_DETECTADA,
                intencao=Intencao.FALAR_COM_HUMANO.value,
                confianca=1.0,
                regra="pedido_explicito",
            )
            mud |= {
                "oferta_humano_pendente": False,
                "ultima_intencao": Intencao.FALAR_COM_HUMANO.value,
                "motivo_handoff": "paciente_pediu_humano",
                "classificacao": Classificacao(
                    intencao=Intencao.FALAR_COM_HUMANO, confianca=1.0
                ).model_dump(mode="json"),
            }
            return Command(goto="handoff", update=mud)
        if estado.get("oferta_humano_pendente"):
            mud["oferta_humano_pendente"] = False
            if confirmou(texto):
                mud["motivo_handoff"] = "paciente_aceitou_transferencia"
                return Command(goto="handoff", update=mud)
        return Command(goto="roteador", update=mud)

    async def _rotear(self, estado: Estado, runtime: Runtime[Turno]) -> Command:
        t = runtime.context
        mud: Estado = {}
        c: Classificacao | None = None
        if not (
            estado.get("fluxo_ativo") and eh_continuacao(estado["entrada"], aguardando(estado))
        ):
            msgs = [
                SystemMessage(self.prompt_roteador),
                *_para_langchain(t.historico[-HISTORICO_ROTEADOR:]),
                HumanMessage(estado["entrada"]),
            ]
            r = await self._roteador.ainvoke(msgs)
            self._somar(t, self.modelo_roteador, r["raw"])
            bruto: Classificacao = r["parsed"] or Classificacao(
                intencao=Intencao.FORA_DO_ESCOPO, confianca=0.0
            )
            mud["classificacao"] = bruto.model_dump(mode="json")
            t.coletor.emitir(
                TipoEvento.INTENCAO_DETECTADA,
                intencao=bruto.intencao.value,
                confianca=bruto.confianca,
            )
            c = bruto
            if estado.get("fluxo_ativo") and (
                bruto.confianca < CONFIANCA_TROCA_FLUXO
                or bruto.intencao in (Intencao.SAUDACAO, Intencao.FORA_DO_ESCOPO)
            ):
                c = None  # em fluxo ativo, só troca de assunto com convicção
            elif bruto.confianca < CONFIANCA_MINIMA and bruto.intencao != Intencao.URGENCIA:
                c = Classificacao(intencao=Intencao.FORA_DO_ESCOPO, confianca=bruto.confianca)
            else:
                mud["ultima_intencao"] = bruto.intencao.value
                if bruto.intencao not in INTENCOES_AGENDAMENTO | {Intencao.COBERTURA}:
                    mud["fluxo_ativo"] = None
        fluxo = mud.get("fluxo_ativo", estado.get("fluxo_ativo"))
        intencao = c.intencao if c else None

        if intencao == Intencao.URGENCIA:
            t.coletor.emitir(TipoEvento.GUARDRAIL_ACIONADO, tipo="urgencia_roteador")
            mud |= {
                "saida": (
                    "Se for uma emergência, ligue agora para o SAMU (192) ou vá ao "
                    "pronto-atendimento mais próximo. Já estou chamando um atendente com "
                    "prioridade."
                ),
                "motivo_handoff": "urgencia",
                "prioridade_handoff": "alta",
            }
            return Command(goto="handoff", update=mud)
        if intencao == Intencao.FALAR_COM_HUMANO:
            return Command(goto="handoff", update=mud | {"motivo_handoff": "paciente_pediu_humano"})
        if intencao in INTENCOES_AGENDAMENTO or (intencao is None and fluxo == "agendamento"):
            return Command(goto="agendamento", update=mud | {"fluxo_ativo": "agendamento"})
        if intencao == Intencao.COBERTURA or (intencao is None and fluxo == "cobertura"):
            return Command(goto="cobertura", update=mud | {"fluxo_ativo": "cobertura"})
        if intencao == Intencao.SAUDACAO:
            return Command(goto="saida", update=mud | {"saida": self._fmt(prompts.SAUDACAO)})
        tentativas = estado.get("tentativas_sem_resolver", 0) + 1
        mud["tentativas_sem_resolver"] = tentativas
        if tentativas > MAX_TENTATIVAS_SEM_RESOLVER:
            return Command(
                goto="handoff", update=mud | {"motivo_handoff": "tentativas_sem_resolver"}
            )
        baixa = c is not None and c.confianca < CONFIANCA_MINIMA
        texto = prompts.ESCLARECER if baixa else self._fmt(prompts.FORA_DO_ESCOPO)
        return Command(goto="saida", update=mud | {"saida": texto})

    async def _agendamento(self, estado: Estado, runtime: Runtime[Turno]) -> Command:
        """Especialista: LLM + ferramentas do núcleo como tools do LangChain.

        Para assim que houver uma ação a confirmar: quem pergunta "confirma?" é o grafo
        (texto fixo + `interrupt`), não o modelo.
        """
        t = runtime.context
        mud: dict = {"agente": "agendamento", "tentativas_sem_resolver": 0}
        tools = {tool.name: tool for tool in self._tools_agendamento(estado, t, mud)}
        modelo = self.modelo_especialista.bind_tools(list(tools.values()))
        msgs: list[BaseMessage] = [
            SystemMessage(
                [
                    {"type": "text", "text": self.prompt_agendamento, "cache_control": CACHE},
                    {"type": "text", "text": self._contexto(estado, t)},
                ]
            ),
            *_para_langchain(t.historico),
            HumanMessage(estado["entrada"]),
        ]
        erros_antes = t.coletor.tipos().count(TipoEvento.ERRO_LEGADO)
        texto = ""
        for _ in range(MAX_PASSOS_ESPECIALISTA):
            ai: AIMessage = await modelo.ainvoke(msgs)
            self._somar(t, self.modelo_especialista, ai)
            msgs.append(ai)
            if not ai.tool_calls:
                texto = ai.text
                break
            for call in ai.tool_calls:
                tool = tools.get(call["name"])
                resultado = (
                    await tool.ainvoke(call["args"])
                    if tool
                    else f"Tool inexistente: {call['name']}"
                )
                msgs.append(ToolMessage(str(resultado), tool_call_id=call["id"]))
            if mud.get("acao_pendente") or mud.get("pedido_humano"):
                break
        if acao := mud.get("acao_pendente"):
            texto = acao["texto"]
        if mud.get("pedido_humano"):
            motivo = mud.pop("pedido_humano")
            return Command(goto="handoff", update=mud | {"motivo_handoff": motivo})
        if t.coletor.tipos().count(TipoEvento.ERRO_LEGADO) > erros_antes:
            texto, mud["oferta_humano_pendente"] = prompts.ERRO_LEGADO, True
        return Command(goto="saida", update=mud | {"saida": texto or prompts.ESCLARECER})

    async def _cobertura_no(self, estado: Estado, runtime: Runtime[Turno]) -> Estado:
        """Busca no manual (determinística, 1 chamada) + 1 chamada do modelo com saída tipada."""
        t = runtime.context
        mud: Estado = {}
        t.registrar_tool("consultar_manual", estado, mud)
        manual = await nucleo.consultar_manual(t.recursos, estado["entrada"])
        trechos = "\n\n".join(f"[{x.id}] ({x.secao})\n{x.texto}" for x in manual.trechos)
        msgs = [
            SystemMessage(
                [{"type": "text", "text": self.prompt_cobertura, "cache_control": CACHE}]
            ),
            *_para_langchain(t.historico),
            HumanMessage(
                f"Trechos da busca:\n{trechos or '(nenhum)'}\n\n"
                f"Mensagem do paciente: {estado['entrada']}"
            ),
        ]
        r = await self._cobertura.ainvoke(msgs)
        self._somar(t, self.modelo_especialista, r["raw"])
        saida: RespostaCobertura = r["parsed"] or RespostaCobertura(texto="", sabe_responder=False)
        permitidas = self.ids_estaticos | set(manual.fontes)
        fontes = [f for f in dict.fromkeys(saida.fontes) if f in permitidas]  # anti-alucinação
        texto = saida.texto or prompts.ESCLARECER
        oferta = not saida.sabe_responder or not fontes
        if oferta and "atendente" not in texto.lower():
            texto = texto.rstrip() + prompts.OFERTA_HUMANO
        return mud | {
            "agente": "cobertura",
            "saida": texto,
            "fontes": fontes,
            "oferta_humano_pendente": oferta,
        }

    async def _handoff(self, estado: Estado, runtime: Runtime[Turno]) -> Estado:
        t = runtime.context
        motivo = estado.get("motivo_handoff") or "pedido do especialista"
        prioridade = estado.get("prioridade_handoff") or "normal"
        ticket = self._ticket(estado, t, estado["entrada"], motivo, prioridade)
        mud: Estado = {
            "ticket": ticket.model_dump(mode="json"),
            "fluxo_ativo": None,
            "acao_pendente": None,
            "agente": "guardrail" if estado.get("agente") == "guardrail" else "handoff",
        }
        if not estado.get("saida"):
            mud["saida"] = prompts.HANDOFF
        return mud

    async def _saida(self, estado: Estado, runtime: Runtime[Turno]) -> Estado:
        """Guardrail de saída (o texto continua mascarado; ver docstring do módulo)."""
        t = runtime.context
        verif = verificar_saida(estado.get("saida", ""), t.cofre)
        for tipo in verif.acionados:
            t.coletor.emitir(TipoEvento.GUARDRAIL_ACIONADO, tipo=tipo, etapa="saida")
        return {"saida": verif.texto}

    async def _confirmacao(self, estado: Estado, runtime: Runtime[Turno]) -> Command:
        """Human-in-the-loop: o grafo PARA aqui até a próxima mensagem do paciente."""
        acao = estado["acao_pendente"]
        resposta: str = interrupt({"tipo": acao["tipo"], "resumo": acao["resumo"]})
        # --- daqui para baixo roda na mensagem SEGUINTE (outro `responder`, outro contexto)
        t = runtime.context
        if not confirmou(resposta):  # "não", "prefiro outro", emergência...: volta ao fluxo
            return Command(
                goto="entrada", update={"entrada": resposta, "acao_pendente": None, **RESET_TURNO}
            )
        mud: dict = {
            "entrada": resposta,
            "turno": estado.get("turno", 0) + 1,
            "acao_pendente": None,
            **RESET_TURNO,
            "agente": "agendamento",
        }
        if acao["tipo"] == "agendar":
            t.registrar_tool("confirmar_agendamento", estado, mud)
            r = await nucleo.confirmar_agendamento(t.recursos, acao["id"])
            if r.ok:
                criados = list(estado.get("agendamentos_criados", []))
                if r.numero not in criados:
                    criados.append(r.numero)
                mud |= {
                    "agendamentos_criados": criados,
                    "ultimos_horarios": [],
                    "saida": f"Pronto! Consulta agendada, nº {r.numero}: {r.resumo}. "
                    "Chegue 15 min antes com a carteirinha. Cancelamentos com menos de 24h "
                    "geram ocorrência.",
                }
            else:
                mud["saida"] = r.mensagem
        else:
            t.registrar_tool("cancelar_agendamento", estado, mud)
            ident = _identificacao(estado, t.cofre)
            if ident is None:
                mud["saida"] = MSG_SEM_IDENTIDADE
            else:
                r = await nucleo.cancelar_agendamento(
                    t.recursos, ident, acao["id"], ciente_ocorrencia=True
                )
                mud["saida"] = r.mensagem
        if MSG_INDISPONIVEL in mud["saida"]:  # legado caiu: desculpa + oferta de humano
            mud["saida"], mud["oferta_humano_pendente"] = prompts.ERRO_LEGADO, True
        return Command(goto="saida", update=mud)

    # ================================================================ tools do especialista
    def _tools_agendamento(self, estado: Estado, t: Turno, mud: dict) -> list[StructuredTool]:
        """Ferramentas do núcleo embrulhadas para o LLM. O modelo só vê e passa TOKENS; a
        identidade das chamadas seguintes vem do estado, nunca de um argumento do modelo."""
        rec, cofre = t.recursos, t.cofre

        def atual(chave: str, padrao: Any = None) -> Any:
            return mud.get(chave, estado.get(chave, padrao))

        def ident() -> nucleo.Identificacao | None:
            if not atual("identidade_confirmada"):
                return None
            return _identificacao({**estado, **mud}, cofre)

        def saida(modelo: BaseModel) -> str:
            return cofre.mascarar(modelo.model_dump_json(exclude_none=True))

        async def identificar_paciente(carteirinha: str, data_nascimento: str) -> str:
            t.registrar_tool("identificar_paciente", estado, mud)
            tentativas = atual("tentativas_identidade", 0)
            if tentativas >= MAX_TENTATIVAS_IDENTIDADE:
                mud["pedido_humano"] = "identidade_nao_confirmada"
                return "Limite de tentativas atingido: avise que vai transferir para um atendente."
            tok_cart = next(
                (x for x in encontrar_tokens(carteirinha) if x.startswith("[CART_")), ""
            )
            real = cofre.valor(tok_cart) if tok_cart else None
            if not real:
                return "Use o token da carteirinha que aparece na conversa (ex.: [CART_1])."
            tok_data = next(
                (x for x in encontrar_tokens(data_nascimento) if x.startswith("[DATA_")), None
            )
            nasc = (
                _parse_data(cofre.valor(tok_data) or "")
                if tok_data
                else _parse_data(data_nascimento)
            )
            if nasc is None:
                return "Data de nascimento em formato inválido. Peça no formato DD/MM/AAAA."
            r = await nucleo.identificar_paciente(
                rec, nucleo.Identificacao(carteirinha=real, nascimento=nasc)
            )
            if not r.confirmado:
                if MSG_INDISPONIVEL not in r.mensagem:
                    mud["tentativas_identidade"] = tentativas + 1
                return r.mensagem
            mud.update(
                carteirinha_token=tok_cart,
                # data digitada sem token (ex.: ano com 2 dígitos) vira token agora
                nascimento_token=tok_data or cofre.mascarar(f"{nasc:%d/%m/%Y}"),
                identidade_confirmada=True,
                primeiro_nome=(r.nome or "").split(" ")[0] or None,
                plano=r.plano,
                situacao=r.situacao,
                fontes=fontes_da_situacao(r.situacao, r.carencia_consultas_cumprida),
            )
            return saida(r)

        async def buscar_horarios(
            especialidade: str, a_partir_de: str | None = None, unidade: str | None = None
        ) -> str:
            t.registrar_tool("buscar_horarios", estado, mud)
            inicio = date.fromisoformat(a_partir_de) if a_partir_de else None
            r = await nucleo.buscar_horarios(rec, especialidade, inicio, 7, unidade)
            mud["especialidade"] = r.especialidade or atual("especialidade")
            mud["ultimos_horarios"] = [
                {
                    "cod_medico": h.cod_medico,
                    "medico": h.medico,
                    "unidade": h.unidade,
                    "data_hora": h.data_hora.isoformat(timespec="minutes"),
                }
                for h in r.horarios
            ]
            return saida(r)

        async def propor_agendamento(cod_medico: str, data_hora: str) -> str:
            t.registrar_tool("propor_agendamento", estado, mud)
            if (i := ident()) is None:
                return MSG_SEM_IDENTIDADE
            r = await nucleo.propor_agendamento(
                rec, i, cod_medico, datetime.fromisoformat(data_hora)
            )
            if r.ok:
                texto = CONFIRMA_AGENDAMENTO.format(resumo=r.resumo)
                if "carência" in r.mensagem:
                    texto += (
                        "\nAtenção: a carência de 30 dias para consultas ainda não foi cumprida."
                    )
                mud["acao_pendente"] = {
                    "tipo": "agendar",
                    "id": r.proposta_id,
                    "resumo": r.resumo,
                    "texto": texto,
                }
            return saida(r)

        async def listar_agendamentos() -> str:
            t.registrar_tool("listar_agendamentos", estado, mud)
            if (i := ident()) is None:
                return MSG_SEM_IDENTIDADE
            return saida(await nucleo.listar_agendamentos(rec, i))

        async def cancelar_agendamento(numero: str) -> str:
            t.registrar_tool("cancelar_agendamento", estado, mud)
            if (i := ident()) is None:
                return MSG_SEM_IDENTIDADE
            r = await nucleo.cancelar_agendamento(rec, i, numero, ciente_ocorrencia=False)
            if r.precisa_ciencia:
                num = numero.strip().upper()
                mud["acao_pendente"] = {
                    "tipo": "cancelar",
                    "id": num,
                    "resumo": f"cancelar {num} com ocorrência (menos de 24h)",
                    "texto": CONFIRMA_CANCELAMENTO.format(numero=num),
                }
            return saida(r)

        async def transferir_para_humano(motivo: str) -> str:
            t.registrar_tool("transferir_para_humano", estado, mud)
            mud["pedido_humano"] = _motivo_seguro(motivo, cofre)
            return "Transferência registrada."

        descricoes = {
            identificar_paciente: "Confirma a identidade. Passe os TOKENS da conversa: "
            'carteirinha ("[CART_1]") e data_nascimento ("[DATA_1]").',
            buscar_horarios: "Horários livres. especialidade: código (CLIN, CARD, PED, GIN, "
            "DERM, ORTO, ODON) ou nome; a_partir_de: AAAA-MM-DD (opcional); unidade: U01, U02, "
            "U03 (opcional).",
            propor_agendamento: "Registra o horário escolhido (cod_medico e data_hora como "
            "vieram da busca). O sistema pede a confirmação ao paciente.",
            listar_agendamentos: "Consultas futuras do paciente identificado.",
            cancelar_agendamento: "Cancela uma consulta do paciente (número AG0000000). Com "
            "menos de 24h o sistema pede a ciência do paciente antes.",
            transferir_para_humano: "Transfere para um atendente humano (motivo curto, sem "
            "dados pessoais).",
        }
        return [
            StructuredTool.from_function(coroutine=fn, name=fn.__name__, description=desc)
            for fn, desc in descricoes.items()
        ]

    # ================================================================ apoio
    def _contexto(self, estado: Estado, t: Turno) -> str:
        """Parte dinâmica do prompt (depois do ponto de cache). Só tokens, nenhum dado real."""
        hoje = t.hoje
        linhas = [
            "## Contexto desta mensagem",
            f"Hoje: {DIAS_SEMANA[hoje.weekday()]}, {hoje:%d/%m/%Y %H:%M}.",
        ]
        if estado.get("identidade_confirmada"):
            linhas.append(
                f"Identidade CONFIRMADA: carteirinha {estado.get('carteirinha_token')}; "
                f"paciente {estado.get('primeiro_nome') or '-'}; plano {estado.get('plano')}; "
                f"situação {estado.get('situacao')}."
            )
        else:
            linhas.append("Identidade ainda NÃO confirmada.")
        if esp := estado.get("especialidade"):
            linhas.append(f"Especialidade em andamento: {esp}.")
        if horarios := estado.get("ultimos_horarios"):
            linhas.append(
                "Últimos horários oferecidos (cod_medico | data_hora | médico | unidade):"
            )
            linhas += [
                f"  {i}) {h['cod_medico']} | {h['data_hora']} | {h['medico']} | {h['unidade']}"
                for i, h in enumerate(horarios, 1)
            ]
        if criados := estado.get("agendamentos_criados"):
            linhas.append(f"Agendamentos criados nesta conversa: {', '.join(criados)}.")
        return "\n".join(linhas)

    def _ticket(
        self, estado: Estado, t: Turno, texto: str, motivo: str, prioridade: str
    ) -> TicketHumano:
        """Reusa o resumo determinístico do handoff padrão (mesmo formato para o atendente)."""
        intencao = estado.get("ultima_intencao")
        resumo_estado = EstadoConversa(
            carteirinha_token=estado.get("carteirinha_token"),
            identidade_confirmada=bool(estado.get("identidade_confirmada")),
            plano=estado.get("plano"),
            situacao=estado.get("situacao"),
            especialidade=estado.get("especialidade"),
            agendamentos_criados=list(estado.get("agendamentos_criados", [])),
            tools_tentadas=list(estado.get("tools_tentadas", [])),
            ultima_intencao=Intencao(intencao) if intencao else None,
        )
        ticket = criar_ticket(
            conversa_id=t.conversa_id,
            motivo=motivo,
            prioridade=prioridade,
            estado=resumo_estado,
            historico=t.historico,
            texto_atual=texto,
        )
        ticket.resumo = "\n".join(
            linha[: len(linha) - len(linha.lstrip())] + t.cofre.mascarar(linha.lstrip())
            for linha in ticket.resumo.split("\n")
        )
        t.coletor.emitir(TipoEvento.HANDOFF, motivo=motivo, prioridade=prioridade, ticket=ticket.id)
        return ticket

    def _somar(self, t: Turno, modelo: BaseChatModel, ai: AIMessage | None) -> None:
        """Uso do LangChain (`usage_metadata`) -> mesma conta de custo do serviço padrão."""
        um = (getattr(ai, "usage_metadata", None) or {}) if ai is not None else {}
        det = um.get("input_token_details") or {}
        escrita = sum(
            det.get(k) or 0
            for k in ("cache_creation", "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
        )
        uso = RunUsage(
            input_tokens=um.get("input_tokens", 0),
            output_tokens=um.get("output_tokens", 0),
            cache_read_tokens=det.get("cache_read") or 0,
            cache_write_tokens=escrita,
        )
        nome = getattr(modelo, "model", None) or getattr(modelo, "model_name", "") or ""
        t.uso = somar_uso(t.uso, nome_modelo(nome), uso, self.precos)

    def _fmt(self, texto: str) -> str:
        return texto.replace("{assistente}", self.assistente).replace("{empresa}", self.empresa)


_CHECKPOINT_PRONTO: set[str] = set()


def _identificacao(estado: dict, cofre: CofrePII) -> nucleo.Identificacao | None:
    cart = cofre.valor(estado.get("carteirinha_token") or "")
    nasc = cofre.valor(estado.get("nascimento_token") or "")
    if not cart or not nasc:
        return None  # cofre expirou (24h): pede identidade de novo
    return nucleo.Identificacao(carteirinha=cart, nascimento=nasc)


def _para_langchain(historico: list[Mensagem]) -> list[BaseMessage]:
    """Histórico persistido (mascarado) -> mensagens do LangChain, começando pelo paciente."""
    msgs: list[BaseMessage] = []
    for m in historico:
        if m.papel == Papel.USUARIO:
            msgs.append(HumanMessage(m.texto))
        elif msgs:
            msgs.append(AIMessage(m.texto))
    return msgs


# ==================================================================== montagem padrão
def chat_anthropic(modelo: str, max_tokens: int) -> BaseChatModel:
    """ChatAnthropic sem `temperature` (os modelos 5.5 usam o padrão do provedor)."""
    from langchain_anthropic import ChatAnthropic

    from app.config import get_settings

    chave = get_settings().anthropic_api_key
    return ChatAnthropic(
        model=nome_modelo(modelo), max_tokens=max_tokens, **({"api_key": chave} if chave else {})
    )


def criar_servico(*, checkpointer: Any = None) -> ServicoLangGraph:
    """Monta a partir de settings. Checkpointer: o dado; senão Postgres se
    `storage == "postgres"`; senão memória."""
    from app.config import get_settings
    from app.context import get_retriever
    from app.context.cag import contexto_estatico_cobertura, ids_estaticos, regras_atendimento
    from app.legado_local import criar_cliente_legado
    from app.storage import get_repositorio

    s = get_settings()
    dsn = s.database_url if checkpointer is None and s.storage == "postgres" else None
    return ServicoLangGraph(
        repositorio=get_repositorio(),
        retriever=get_retriever(s),
        legado=criar_cliente_legado(s),
        modelo_roteador=chat_anthropic(s.modelo_roteador, MAX_TOKENS_ROTEADOR),
        modelo_especialista=chat_anthropic(s.modelo_especialista, MAX_TOKENS_ESPECIALISTA),
        regras=regras_atendimento(),
        contexto_estatico_cobertura=contexto_estatico_cobertura(),
        ids_estaticos=ids_estaticos(),
        checkpointer=checkpointer,
        dsn_checkpoint=dsn,
        empresa=s.nome_empresa,
        assistente=s.nome_assistente,
    )


__all__ = ["ServicoLangGraph", "Turno", "confirmou", "criar_servico"]
