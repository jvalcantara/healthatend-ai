"""Serviço de atendimento: implementa `app.contracts.ServicoAtendimento`.

Pipeline de cada mensagem (`responder`):

    texto do paciente
      → mascara PII (CofrePII restaurado do Repositorio)        nada real chega ao LLM
      → carrega histórico (mascarado) e estado da conversa
      → guardrails de ENTRADA (emergência, prompt injection)     determinísticos, sem LLM
      → roteador (Haiku, saída tipada) ou continuação do fluxo   multi-turno
      → especialista (agendamento | cobertura) ou resposta fixa / handoff
      → guardrail de SAÍDA (PII de outra conversa, diagnóstico)
      → persiste mensagens (mascaradas), cofre, estado e eventos
      → desmascara a saída para o paciente
      → mede latência, tokens e custo estimado

Dependências são injetadas (retriever, repositório, cliente do legado, modelos): os testes
usam fakes e `FunctionModel`; `criar_servico_padrao()` monta tudo a partir de settings.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import Model

from app import relogio as relogio_padrao
from app.adapters.legado import LegadoClient
from app.agents import prompts
from app.agents.custos import PRECOS_USD_POR_MTOK, somar_uso
from app.agents.especialistas import (
    RespostaCobertura,
    criar_agente_agendamento,
    criar_agente_cobertura,
)
from app.agents.handoff import criar_ticket
from app.agents.roteador import HISTORICO_ROTEADOR, criar_roteador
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
from app.tools.deps import ColetorEventos, DepsAtendimento, EstadoConversa

log = logging.getLogger(__name__)

CHAVE_ESTADO = "__estado__"  # guardado junto do cofre (cifrado, com TTL) no Repositorio
HISTORICO_ESPECIALISTA = 12  # mensagens: janela curta + estado compacto = menos tokens
MAX_CHARS_ENTRADA = 2000  # corta textão colado (custo e superfície de injection)
CONFIANCA_MINIMA = 0.5
CONFIANCA_TROCA_FLUXO = 0.7
MAX_TENTATIVAS_SEM_RESOLVER = 2  # regra 10: depois disso, humano

INTENCOES_AGENDAMENTO = {
    Intencao.AGENDAR,
    Intencao.REMARCAR,
    Intencao.CANCELAR,
    Intencao.CONSULTAR_AGENDAMENTOS,
}

# Continuação de fluxo (pula o roteador): só quando a mensagem INTEIRA é uma resposta curta
# (até 3 palavras deste vocabulário) ou é exatamente o dado que o fluxo espera. Qualquer
# frase com pedido novo ("quero marcar...", "quero falar com um atendente") passa pelo roteador.
_PALAVRAS_RESPOSTA_CURTA = (
    r"sim|s|nao|n|ok|okay|pode|ser|isso|mesmo|mesma|confirmo|confirmado|confirmada|claro|"
    r"beleza|certo|certinho|perfeito|esse|essa|este|esta|o|a|primeiro|primeira|segundo|segunda|"
    r"terceiro|terceira|quarto|quarta|quinto|quinta|sexto|sexta|ultimo|ultima|opcao|por|favor|"
    r"obrigado|obrigada|ciente|aceito|estou|quero|prefiro|exato|correto|positivo|negativo|"
    r"tudo|bem|bom|otimo|show|fechado|\d{1,2}"
)
_RESPOSTA_CURTA = re.compile(rf"^(?:(?:{_PALAVRAS_RESPOSTA_CURTA})(?: |$)){{1,3}}$")
_AFIRMATIVO = re.compile(
    r"^(sim|s|pode|pode sim|quero|quero sim|claro|ok|okay|isso|por favor|sim por favor|"
    r"aceito|pode ser|sim pode)$"
)
# Dado esperado. Aguardando identidade: tokens de carteirinha/data + palavras de ligação.
_PALAVRAS_IDENTIDADE = (
    r"minha|meu|a|o|e|é|eh|carteirinha|carteira|cart|numero|n|do|da|de|plano|cpf|nasci|"
    r"nascida|nascido|nascimento|data|em|dia|segue|aqui|esta|ta|sou"
)
_SO_IDENTIDADE = re.compile(rf"^(?:(?:{_PALAVRAS_IDENTIDADE}|tok)(?: |$))+$")
# Aguardando horário: data/hora/dia da semana + palavras de ligação.
_DATA_OU_HORA = re.compile(
    r"\b\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?\b|\b\d{1,2}h(?:\d{2})?\b|\b\d{1,2}:\d{2}\b"
    r"|\b(?:segunda|terca|quarta|quinta|sexta|sabado|amanha|manha|tarde)\b"
)
_PALAVRAS_HORARIO = (
    r"pode|ser|prefiro|quero|o|a|as|os|no|na|de|do|da|dia|para|pra|das|horario|hora|horas|"
    r"feira|depois|de|manha|tarde|segunda|terca|quarta|quinta|sexta|sabado|amanha|esse|essa|"
    r"mesmo|sim|isso|e|ou|com|marca|marcar|mesma|dh"
)
_SO_HORARIO = re.compile(rf"^(?:(?:{_PALAVRAS_HORARIO})(?: |$))+$")
# Pedido explícito de humano: SEMPRE handoff, em qualquer ponto da conversa.
_PEDIDO_HUMANO = re.compile(
    r"\b(?:quero|queria|gostaria|prefiro|preciso|pode|posso|me|chama|chame|chamar|falar|fala|"
    r"conversar|transfere|transferir|transfira|passa|passar|cade|tem)\b.{0,40}"
    r"\b(?:atendente|humano|humana|pessoa (?:real|de verdade)|alguem de verdade)\b"
    r"|^(?:um |o |uma )?(?:atendente|humano)(?: por favor)?$"
)


def _sem_pontuacao(norm: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s\[\]]", " ", norm)).strip()


def eh_continuacao(texto_mascarado: str, aguardando: str | None) -> bool:
    """A mensagem só responde ao que o fluxo perguntou? (então dispensa o roteador)."""
    limpo = _sem_pontuacao(normalizar(texto_mascarado))
    if _RESPOSTA_CURTA.match(limpo):
        return True
    if aguardando == "identidade" and encontrar_tokens(texto_mascarado):
        sem_tokens = re.sub(r"\[(?:cart|data|cpf|tel|email)_\d+\]", " tok ", limpo)
        return bool(_SO_IDENTIDADE.match(_sem_pontuacao(sem_tokens)))
    norm = normalizar(texto_mascarado)
    if aguardando == "horario" and _DATA_OU_HORA.search(norm):
        resto = _sem_pontuacao(re.sub(r"\d+", " ", _DATA_OU_HORA.sub(" ", norm)))
        return not resto or bool(_SO_HORARIO.match(resto))
    return False


def eh_pedido_de_humano(texto_mascarado: str) -> bool:
    return bool(_PEDIDO_HUMANO.search(_sem_pontuacao(normalizar(texto_mascarado))))


class ServicoAtendimentoPadrao:
    """Orquestrador multiagente. Implementa `ServicoAtendimento.responder`."""

    def __init__(
        self,
        *,
        repositorio: Repositorio,
        retriever: Retriever | None,
        legado: LegadoClient | None,
        modelo_roteador: Model | str,
        modelo_especialista: Model | str,
        regras: str,
        contexto_estatico_cobertura: str = "",
        ids_estaticos: list[str] | None = None,
        empresa: str = "HealthAtend.AI",
        assistente: str = "Serena",
        precos: dict[str, dict[str, float]] | None = None,
        relogio: Callable[[], datetime] = relogio_padrao.agora,
    ):
        self.repositorio = repositorio
        self.retriever = retriever
        self.legado = legado
        self.modelo_roteador = modelo_roteador
        self.modelo_especialista = modelo_especialista
        self.empresa = empresa
        self.assistente = assistente
        self.precos = precos or PRECOS_USD_POR_MTOK
        self.relogio = relogio
        self.roteador = criar_roteador(modelo_roteador, empresa=empresa)
        self.agendamento = criar_agente_agendamento(
            modelo_especialista, regras=regras, empresa=empresa, assistente=assistente
        )
        self.cobertura = criar_agente_cobertura(
            modelo_especialista,
            regras=regras,
            contexto_estatico=contexto_estatico_cobertura,
            ids_estaticos=ids_estaticos or [],
            empresa=empresa,
            assistente=assistente,
        )

    # ================================================================ API pública
    async def responder(
        self, conversa_id: str, texto_usuario: str, visitante: str | None = None
    ) -> RespostaAtendimento:
        with ExitStack() as pilha:
            # contadores do legado SÓ desta resposta (contextvars: conversas concorrentes no
            # mesmo client não se misturam); fallback para o delta de `stats`
            medir = getattr(self.legado, "medir", None)
            medicao = pilha.enter_context(medir()) if medir else None
            return await self._responder(conversa_id, texto_usuario, visitante, medicao)

    async def _responder(
        self, conversa_id: str, texto_usuario: str, visitante: str | None, medicao: object
    ) -> RespostaAtendimento:
        inicio = time.perf_counter()
        coletor = ColetorEventos(conversa_id)
        legado_antes = dict(getattr(self.legado, "stats", {}) or {})

        # 1. cofre + estado (serverless: tudo vem do Repositorio)
        bruto = await self.repositorio.carregar_cofre(conversa_id)
        cofre = CofrePII.de_dict(bruto)
        estado = _carregar_estado(bruto.get(CHAVE_ESTADO))
        estado.turno += 1
        historico = await self.repositorio.historico(conversa_id, limite=HISTORICO_ESPECIALISTA)
        if not historico and estado.turno == 1:
            coletor.emitir(TipoEvento.CONVERSA_INICIADA)

        # 2. mascara ANTES de qualquer outra coisa
        texto_mascarado = cofre.mascarar(texto_usuario[:MAX_CHARS_ENTRADA])
        dados_msg: dict[str, object] = {"visitante": visitante} if visitante else {}
        coletor.emitir(TipoEvento.MENSAGEM_RECEBIDA, **dados_msg)

        deps = DepsAtendimento(
            conversa_id=conversa_id,
            cofre=cofre,
            estado=estado,
            eventos=coletor,
            legado=self.legado,
            retriever=self.retriever,
            hoje=self.relogio(),
        )
        ctx = _Turno(texto=texto_mascarado, historico=historico, deps=deps)
        try:
            await self._pipeline(ctx)
        except Exception:  # falha inesperada (LLM fora do ar, bug): humano assume
            log.exception("falha no atendimento da conversa %s", conversa_id)
            ctx.agente = "handoff"
            ctx.texto_saida = prompts.ERRO_INTERNO
            ctx.handoff = self._abrir_handoff(ctx, motivo="erro_interno", prioridade="normal")
        estado.atualizar_aguardando()

        # 3. guardrail de saída (o texto ainda está mascarado aqui)
        verif = verificar_saida(ctx.texto_saida, cofre)
        for tipo in verif.acionados:
            coletor.emitir(TipoEvento.GUARDRAIL_ACIONADO, tipo=tipo, etapa="saida")
        texto_saida_mascarado = verif.texto

        # 4. persistência (mensagens SEMPRE mascaradas)
        await self.repositorio.salvar_mensagem(
            Mensagem(conversa_id=conversa_id, papel=Papel.USUARIO, texto=texto_mascarado)
        )
        await self.repositorio.salvar_mensagem(
            Mensagem(conversa_id=conversa_id, papel=Papel.ASSISTENTE, texto=texto_saida_mascarado)
        )
        if ctx.handoff:
            await self.repositorio.salvar_ticket(ctx.handoff)
        await self.repositorio.salvar_cofre(
            conversa_id, cofre.para_dict() | {CHAVE_ESTADO: estado.model_dump_json()}
        )

        # 5. métricas da resposta
        latencia_ms = int((time.perf_counter() - inicio) * 1000)
        if medicao is not None:
            legado_chamadas = getattr(medicao, "chamadas", 0)
            legado_retries = getattr(medicao, "retries", 0)
        else:
            legado_depois = getattr(self.legado, "stats", {}) or {}
            legado_chamadas = legado_depois.get("chamadas", 0) - legado_antes.get("chamadas", 0)
            legado_retries = legado_depois.get("retries", 0) - legado_antes.get("retries", 0)
        coletor.emitir(
            TipoEvento.RESPOSTA_ENVIADA,
            agente=ctx.agente,
            latencia_ms=latencia_ms,
            custo_usd=ctx.uso.custo_usd,
            tokens_entrada=ctx.uso.tokens_entrada,
            tokens_saida=ctx.uso.tokens_saida,
            tokens_cache=ctx.uso.tokens_cache,
            legado_chamadas=legado_chamadas,
            legado_retries=legado_retries,
        )
        for ev in coletor.eventos:
            await self.repositorio.registrar_evento(ev)

        # 6. só agora o texto volta a ter os dados reais (para o paciente ver)
        return RespostaAtendimento(
            conversa_id=conversa_id,
            texto=cofre.desmascarar(texto_saida_mascarado),
            agente=ctx.agente,
            classificacao=ctx.classificacao,
            handoff=ctx.handoff,
            fontes=ctx.fontes,
            tools_chamadas=list(deps.tools_chamadas),
            uso=ctx.uso,
            latencia_ms=latencia_ms,
        )

    # ================================================================ pipeline
    async def _pipeline(self, ctx: _Turno) -> None:
        estado, coletor = ctx.deps.estado, ctx.deps.eventos

        # guardrails de entrada: emergência vem antes de tudo e não chama LLM
        if emergencia := detectar_emergencia(ctx.texto):
            coletor.emitir(
                TipoEvento.GUARDRAIL_ACIONADO, tipo="emergencia", categoria=emergencia.tipo.value
            )
            estado.ultima_intencao = Intencao.URGENCIA
            ctx.agente = "guardrail"
            ctx.texto_saida = resposta_emergencia(emergencia, self.assistente)
            ctx.handoff = self._abrir_handoff(
                ctx, motivo=f"emergencia:{emergencia.tipo.value}", prioridade="alta"
            )
            return
        if suspeita := detectar_injecao(ctx.texto):
            coletor.emitir(
                TipoEvento.GUARDRAIL_ACIONADO, tipo="prompt_injection", regra=suspeita.regra
            )
            ctx.agente = "guardrail"
            ctx.texto_saida = RESPOSTA_INJECAO
            return

        # pedido explícito de humano: determinístico, nunca fica preso num especialista
        if eh_pedido_de_humano(ctx.texto):
            estado.oferta_humano_pendente = False
            coletor.emitir(
                TipoEvento.INTENCAO_DETECTADA,
                intencao=Intencao.FALAR_COM_HUMANO.value,
                confianca=1.0,
                regra="pedido_explicito",
            )
            estado.ultima_intencao = Intencao.FALAR_COM_HUMANO
            ctx.classificacao = Classificacao(intencao=Intencao.FALAR_COM_HUMANO, confianca=1.0)
            self._handoff_padrao(ctx, motivo="paciente_pediu_humano")
            return

        # oferta de humano feita no turno anterior e aceita agora
        if estado.oferta_humano_pendente:
            estado.oferta_humano_pendente = False
            if _AFIRMATIVO.match(_sem_pontuacao(normalizar(ctx.texto))):
                self._handoff_padrao(ctx, motivo="paciente_aceitou_transferencia")
                return

        classificacao = await self._classificar(ctx)
        intencao = classificacao.intencao if classificacao else None

        # despacho
        if intencao in (Intencao.URGENCIA,):
            coletor.emitir(TipoEvento.GUARDRAIL_ACIONADO, tipo="urgencia_roteador")
            ctx.agente = "handoff"
            ctx.texto_saida = (
                "Se for uma emergência, ligue agora para o SAMU (192) ou vá ao pronto-atendimento "
                "mais próximo. Já estou chamando um atendente com prioridade."
            )
            ctx.handoff = self._abrir_handoff(ctx, motivo="urgencia", prioridade="alta")
        elif intencao == Intencao.FALAR_COM_HUMANO:
            self._handoff_padrao(ctx, motivo="paciente_pediu_humano")
        elif intencao in INTENCOES_AGENDAMENTO or (
            intencao is None and estado.fluxo_ativo == "agendamento"
        ):
            estado.fluxo_ativo = "agendamento"
            await self._rodar_agendamento(ctx)
        elif intencao == Intencao.COBERTURA or (
            intencao is None and estado.fluxo_ativo == "cobertura"
        ):
            estado.fluxo_ativo = "cobertura"
            await self._rodar_cobertura(ctx)
        elif intencao == Intencao.SAUDACAO:
            ctx.agente = "roteador"
            ctx.texto_saida = self._fmt(prompts.SAUDACAO)
        else:  # fora do escopo ou confiança baixa
            estado.tentativas_sem_resolver += 1
            if estado.tentativas_sem_resolver > MAX_TENTATIVAS_SEM_RESOLVER:
                self._handoff_padrao(ctx, motivo="tentativas_sem_resolver")
                return
            ctx.agente = "roteador"
            baixa = classificacao is not None and classificacao.confianca < CONFIANCA_MINIMA
            ctx.texto_saida = prompts.ESCLARECER if baixa else self._fmt(prompts.FORA_DO_ESCOPO)

        # pedido de humano feito pelo especialista (tool transferir_para_humano)
        if ctx.deps.pedido_humano and not ctx.handoff:
            ctx.handoff = self._abrir_handoff(
                ctx, motivo=ctx.deps.pedido_humano, prioridade="normal"
            )
            if "atendente" not in ctx.texto_saida.lower():
                ctx.texto_saida = prompts.HANDOFF

    async def _classificar(self, ctx: _Turno) -> Classificacao | None:
        """Roteia. Em fluxo ativo, só a resposta ao que foi perguntado pula o roteador.

        INTENCAO_DETECTADA só é emitido quando o roteador classifica de fato (continuação
        não conta intenção de novo: as métricas contam intenções, não mensagens).
        """
        estado, coletor = ctx.deps.estado, ctx.deps.eventos
        if estado.fluxo_ativo and eh_continuacao(ctx.texto, estado.aguardando):
            return None

        historico = _para_model_messages(ctx.historico[-HISTORICO_ROTEADOR:])
        resultado = await self.roteador.run(ctx.texto, message_history=historico)
        ctx.uso = somar_uso(ctx.uso, self.modelo_roteador, resultado.usage, self.precos)
        c: Classificacao = resultado.output
        ctx.classificacao = c
        coletor.emitir(
            TipoEvento.INTENCAO_DETECTADA, intencao=c.intencao.value, confianca=c.confianca
        )

        # em fluxo ativo, só troca de assunto com convicção
        if estado.fluxo_ativo and (
            c.confianca < CONFIANCA_TROCA_FLUXO
            or c.intencao in (Intencao.SAUDACAO, Intencao.FORA_DO_ESCOPO)
        ):
            return None
        if c.confianca < CONFIANCA_MINIMA and c.intencao != Intencao.URGENCIA:
            return Classificacao(intencao=Intencao.FORA_DO_ESCOPO, confianca=c.confianca)
        estado.ultima_intencao = c.intencao
        if c.intencao not in INTENCOES_AGENDAMENTO | {Intencao.COBERTURA}:
            estado.fluxo_ativo = None
        return c

    async def _rodar_agendamento(self, ctx: _Turno) -> None:
        ctx.agente = "agendamento"
        resultado = await self.agendamento.run(
            ctx.texto, deps=ctx.deps, message_history=_para_model_messages(ctx.historico)
        )
        ctx.uso = somar_uso(ctx.uso, self.modelo_especialista, resultado.usage, self.precos)
        ctx.texto_saida = resultado.output
        ctx.fontes = list(dict.fromkeys(ctx.deps.fontes))
        self._pos_legado(ctx)
        ctx.deps.estado.tentativas_sem_resolver = 0

    async def _rodar_cobertura(self, ctx: _Turno) -> None:
        ctx.agente = "cobertura"
        resultado = await self.cobertura.run(
            ctx.texto, deps=ctx.deps, message_history=_para_model_messages(ctx.historico)
        )
        ctx.uso = somar_uso(ctx.uso, self.modelo_especialista, resultado.usage, self.precos)
        saida: RespostaCobertura = resultado.output
        ctx.texto_saida = saida.texto
        ctx.fontes = list(dict.fromkeys(saida.fontes))
        if not saida.sabe_responder:
            # regra 8: não sabe -> diz e oferece humano (a oferta fica pendente)
            ctx.deps.estado.oferta_humano_pendente = True
            if "atendente" not in saida.texto.lower():
                ctx.texto_saida = saida.texto.rstrip() + prompts.OFERTA_HUMANO
        self._pos_legado(ctx)

    def _pos_legado(self, ctx: _Turno) -> None:
        """Legado caiu no meio do turno: garante desculpa + oferta de humano."""
        if not ctx.deps.legado_indisponivel:
            return
        ctx.deps.estado.oferta_humano_pendente = True
        if "atendente" not in ctx.texto_saida.lower():
            ctx.texto_saida = prompts.ERRO_LEGADO

    # ================================================================ handoff
    def _handoff_padrao(self, ctx: _Turno, *, motivo: str) -> None:
        ctx.agente = "handoff"
        ctx.texto_saida = prompts.HANDOFF
        ctx.handoff = self._abrir_handoff(ctx, motivo=motivo, prioridade="normal")

    def _abrir_handoff(self, ctx: _Turno, *, motivo: str, prioridade: str) -> TicketHumano:
        cofre = ctx.deps.cofre
        ticket = criar_ticket(
            conversa_id=ctx.deps.conversa_id,
            motivo=motivo,
            prioridade=prioridade,
            estado=ctx.deps.estado,
            historico=ctx.historico,
            texto_atual=ctx.texto,
        )
        # defesa em profundidade: o resumo vai para pessoas e para o banco; tudo que ainda
        # parecer PII (ex.: nascimento digitado num formato novo) vira token do cofre
        ticket.resumo = "\n".join(
            linha[: len(linha) - len(linha.lstrip())] + cofre.mascarar(linha.lstrip())
            for linha in ticket.resumo.split("\n")
        )
        ctx.deps.eventos.emitir(
            TipoEvento.HANDOFF, motivo=motivo, prioridade=prioridade, ticket=ticket.id
        )
        ctx.deps.estado.fluxo_ativo = None
        return ticket

    def _fmt(self, texto: str) -> str:
        return texto.replace("{assistente}", self.assistente).replace("{empresa}", self.empresa)


# ==================================================================== apoio
class _Turno:
    """Estado mutável de UMA mensagem dentro do pipeline."""

    def __init__(self, *, texto: str, historico: list[Mensagem], deps: DepsAtendimento):
        self.texto = texto
        self.historico = historico
        self.deps = deps
        self.agente = "roteador"
        self.texto_saida = ""
        self.classificacao: Classificacao | None = None
        self.handoff: TicketHumano | None = None
        self.fontes: list[str] = []
        self.uso = Uso()


def _carregar_estado(bruto: str | None) -> EstadoConversa:
    if not bruto:
        return EstadoConversa()
    try:
        return EstadoConversa.model_validate(json.loads(bruto))
    except (ValueError, TypeError):
        log.warning("estado da conversa ilegível; recomeçando")
        return EstadoConversa()


def _para_model_messages(historico: list[Mensagem]) -> list[ModelMessage]:
    """Histórico persistido (texto mascarado) -> mensagens do Pydantic AI.

    Só texto: resultados de tools dos turnos anteriores não voltam (o essencial está no
    estado compacto do prompt dinâmico). Garante que começa por mensagem do paciente.
    """
    msgs: list[ModelMessage] = []
    for m in historico:
        if m.papel == Papel.USUARIO:
            msgs.append(ModelRequest(parts=[UserPromptPart(m.texto)]))
        elif msgs:
            msgs.append(ModelResponse(parts=[TextPart(m.texto)]))
    return msgs


# ==================================================================== montagem padrão
def criar_servico_padrao() -> ServicoAtendimentoPadrao:
    """Monta o serviço a partir de settings. Imports tardios: módulos de outros agentes."""
    from app.config import get_settings
    from app.context import get_retriever
    from app.context.cag import contexto_estatico_cobertura, ids_estaticos, regras_atendimento
    from app.legado_local import criar_cliente_legado
    from app.storage import get_repositorio

    s = get_settings()
    return ServicoAtendimentoPadrao(
        repositorio=get_repositorio(),
        retriever=get_retriever(s),
        legado=criar_cliente_legado(s),  # legado no mesmo processo (não exposto na API)
        modelo_roteador=s.modelo_roteador,
        modelo_especialista=s.modelo_especialista,
        regras=regras_atendimento(),
        contexto_estatico_cobertura=contexto_estatico_cobertura(),
        ids_estaticos=ids_estaticos(),
        empresa=s.nome_empresa,
        assistente=s.nome_assistente,
    )
