"""Tools do especialista de AGENDAMENTO (legado SISAG via `LegadoClient`)."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta

from pydantic import BaseModel
from pydantic_ai import RunContext

from app.contracts import TipoEvento
from app.models import Especialidade, Situacao
from app.tools import rede
from app.tools._legado import FalhaLegado, chamar_legado
from app.tools.comum import MSG_SEM_IDENTIDADE, carteirinha_real
from app.tools.deps import DepsAtendimento, EstadoConversa, HorarioProposto

MAX_HORARIOS = 6
AVISO_OCORRENCIA = (
    "AVISO: faltam menos de 24h. O cancelamento vai gerar uma ocorrência no cadastro "
    "(3 ocorrências em 12 meses bloqueiam o agendamento digital por 60 dias). "
    "Pergunte se o paciente quer cancelar mesmo assim."
)


class HorarioOfertado(BaseModel):
    cod_medico: str
    medico: str
    unidade: str
    especialidade: str
    data_hora: datetime


def protocolo_idempotente(
    conversa_id: str, carteirinha: str, cod_medico: str, dt: datetime, ciclo: int = 0
) -> str:
    """Mesma conversa + mesmo paciente + mesmo horário + mesmo ciclo = mesmo protocolo.

    Se o paciente repetir "sim", ou se a resposta do legado se perder depois de gravar,
    a nova chamada devolve o MESMO agendamento em vez de criar outro. `ciclo` muda quando uma
    consulta desta conversa é cancelada: reagendar o mesmo horário depois disso é um pedido
    NOVO e precisa de protocolo novo (senão o legado devolveria o agendamento cancelado).
    """
    base = f"{conversa_id}|{carteirinha}|{cod_medico}|{dt:%Y%m%d%H%M}|{ciclo}"
    return "HA" + hashlib.sha256(base.encode()).hexdigest()[:30]


_DIAS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


def descrever_horario(data_hora: datetime, medico: str, unidade: str) -> str:
    """'12/03/2026 (qui) 09:00 | Dr(a). Fulano | Unidade Centro (Uberlândia)'."""
    dia = _DIAS[data_hora.weekday()]
    unid = rede.nome_unidade(unidade)
    return f"{data_hora:%d/%m/%Y} ({dia}) {data_hora:%H:%M} | {medico} | {unid}"


def menos_de_24h(data_hora: datetime | None, agora: datetime) -> bool:
    """Regra do plano: cancelar com menos de 24h gera ocorrência no cadastro."""
    return data_hora is not None and data_hora - agora < timedelta(hours=24)


def _fmt(h: HorarioOfertado | HorarioProposto) -> str:
    return descrever_horario(h.data_hora, h.medico, h.unidade)


async def listar_especialidades(ctx: RunContext[DepsAtendimento]) -> str:
    """Lista as especialidades atendidas pela rede (código e nome)."""
    ctx.deps.registrar_tool("listar_especialidades")
    return "; ".join(f"{c}: {n}" for c, n in rede.especialidades().items())


async def listar_unidades(ctx: RunContext[DepsAtendimento]) -> str:
    """Lista as unidades da rede com código, cidade e endereço."""
    ctx.deps.registrar_tool("listar_unidades")
    return "; ".join(
        f"{u['cod']}: {u['nome']}, {u['cidade']} ({u['endereco']})"
        for u in rede.unidades().values()
    )


async def buscar_horarios(
    ctx: RunContext[DepsAtendimento],
    especialidade: str,
    a_partir_de: date | None = None,
    unidade: str | None = None,
) -> str:
    """Busca horários livres na agenda (próximos 7 dias a partir da data).

    Args:
        especialidade: código (CLIN, CARD, PED, GIN, DERM, ORTO, ODON) ou nome da especialidade.
        a_partir_de: data inicial (AAAA-MM-DD). Se vazio, a partir de amanhã.
        unidade: código (U01, U02, U03) ou nome da unidade, se o paciente tiver preferência.
    """
    deps = ctx.deps
    deps.registrar_tool("buscar_horarios")
    cod = rede.resolver_especialidade(especialidade)
    if not cod:
        return "Especialidade não reconhecida. Opções: " + ", ".join(rede.especialidades())
    cod_unid = rede.resolver_unidade(unidade) if unidade else None
    inicio = a_partir_de or (deps.hoje.date() + timedelta(days=1))
    deps.estado.especialidade = cod
    try:
        horarios = await chamar_legado(
            deps,
            "buscar_horarios",
            deps.legado.buscar_horarios(Especialidade(cod), inicio, dias=7, unidade=cod_unid),
        )
    except FalhaLegado as f:
        return f.mensagem
    futuros = [h for h in horarios if h.data_hora > deps.hoje][:MAX_HORARIOS]
    ofertados = [
        HorarioOfertado(
            cod_medico=h.cod_medico,
            medico=h.medico,
            unidade=h.unidade,
            especialidade=cod,
            data_hora=h.data_hora,
        )
        for h in futuros
    ]
    deps.estado.ultimos_horarios = [o.model_dump(mode="json") for o in ofertados]
    if not ofertados:
        return "Nenhum horário livre nesse período. Ofereça outra data ou outra unidade."
    linhas = [
        f"{i}) {_fmt(o)} | cod_medico={o.cod_medico} data_hora={o.data_hora:%Y-%m-%dT%H:%M}"
        for i, o in enumerate(ofertados, 1)
    ]
    aviso = ""
    if cod == "ODON" and deps.estado.odonto is False:
        aviso = "\nATENÇÃO: o paciente não tem o adicional Odonto+ (sem cobertura odontológica)."
    return "Horários livres:\n" + "\n".join(linhas) + aviso


async def propor_agendamento(
    ctx: RunContext[DepsAtendimento], cod_medico: str, data_hora: datetime
) -> str:
    """Registra o horário escolhido e devolve o resumo para PEDIR CONFIRMAÇÃO ao paciente.

    Não agenda nada. O agendamento só pode ser efetivado com `agendar` numa mensagem
    POSTERIOR, depois que o paciente confirmar.

    Args:
        cod_medico: código do médico (ex.: M002), como veio em buscar_horarios.
        data_hora: data e hora do horário (AAAA-MM-DDTHH:MM), como veio em buscar_horarios.
    """
    deps = ctx.deps
    deps.registrar_tool("propor_agendamento")
    estado = deps.estado
    if not carteirinha_real(deps):
        return MSG_SEM_IDENTIDADE
    if estado.situacao and estado.situacao != Situacao.ATIVO.value:
        return f"Plano {estado.situacao}: não é possível agendar consulta eletiva."
    escolhido = next(
        (
            HorarioOfertado.model_validate(h)
            for h in estado.ultimos_horarios
            if h["cod_medico"] == cod_medico.strip().upper()
            and datetime.fromisoformat(h["data_hora"]) == data_hora.replace(tzinfo=None)
        ),
        None,
    )
    if escolhido is None:
        return (
            "Esse horário não está na última busca. Chame buscar_horarios e use um horário listado."
        )
    estado.horario_proposto = HorarioProposto(
        **escolhido.model_dump(), proposto_no_turno=estado.turno
    )
    aviso = ""
    if estado.carencia_consultas_ok is False:
        aviso = " Avise que a carência de 30 dias para consultas ainda não foi cumprida."
    return (
        f"Proposta registrada: {_fmt(escolhido)} "
        f"({rede.especialidades()[escolhido.especialidade]}). "
        "Agora pergunte ao paciente se confirma data, horário, médico e unidade. "
        "Só chame `agendar` depois da resposta dele." + aviso
    )


async def agendar(ctx: RunContext[DepsAtendimento]) -> str:
    """Efetiva o horário proposto. Use SOMENTE depois que o paciente confirmou explicitamente.

    Não recebe argumentos: usa o horário registrado em `propor_agendamento`.
    """
    deps = ctx.deps
    deps.registrar_tool("agendar")
    estado = deps.estado
    real = carteirinha_real(deps)
    if not real:
        return MSG_SEM_IDENTIDADE
    hp = estado.horario_proposto
    if hp is None:
        return "Nenhum horário proposto. Busque horários e chame propor_agendamento antes."
    if hp.proposto_no_turno >= estado.turno:
        # trava em código: proposta e efetivação nunca acontecem na mesma mensagem
        return (
            "O paciente ainda não confirmou. Apresente o resumo e aguarde a resposta dele "
            "antes de agendar."
        )
    protocolo = protocolo_idempotente(
        deps.conversa_id, real, hp.cod_medico, hp.data_hora, estado.ciclo_agendamento
    )
    try:
        ag = await chamar_legado(
            deps,
            "agendar",
            deps.legado.agendar(real, hp.cod_medico, hp.data_hora, protocolo=protocolo),
        )
    except FalhaLegado as f:
        if "ocupado" in f.mensagem:
            estado.horario_proposto = None
        return f.mensagem
    hp.numero_agendamento = ag.numero
    if ag.numero not in estado.agendamentos_criados:
        estado.agendamentos_criados.append(ag.numero)
        deps.eventos.emitir(TipoEvento.AGENDAMENTO_CRIADO, especialidade=hp.especialidade)
    return (
        f"Agendamento confirmado. Número {ag.numero}: {_fmt(hp)}. "
        "Lembre: cancelamento com menos de 24h gera ocorrência; "
        "chegar 15 min antes com a carteirinha."
    )


async def listar_agendamentos(ctx: RunContext[DepsAtendimento]) -> str:
    """Lista as consultas futuras do paciente identificado."""
    deps = ctx.deps
    deps.registrar_tool("listar_agendamentos")
    real = carteirinha_real(deps)
    if not real:
        return MSG_SEM_IDENTIDADE
    try:
        ags = await chamar_legado(
            deps, "listar_agendamentos", deps.legado.listar_agendamentos(real)
        )
    except FalhaLegado as f:
        return f.mensagem
    if not ags:
        return "O paciente não tem consultas futuras agendadas."
    return "Consultas agendadas:\n" + "\n".join(
        f"- {a.numero}: {a.data_hora:%d/%m/%Y %H:%M} | {a.medico} | "
        f"{rede.especialidades().get(a.especialidade.value if a.especialidade else '', '-')} | "
        f"{rede.nome_unidade(a.unidade or '')}"
        for a in ags
    )


async def cancelar(
    ctx: RunContext[DepsAtendimento], numero: str, ciente_da_ocorrencia: bool = False
) -> str:
    """Cancela uma consulta do paciente identificado.

    Se faltar menos de 24h, a primeira chamada NÃO cancela: devolve o aviso de ocorrência.
    Depois que o paciente disser que está ciente (em outra mensagem), chame de novo com
    ciente_da_ocorrencia=true.

    Args:
        numero: número do agendamento (ex.: AG0007001).
        ciente_da_ocorrencia: true só depois que o paciente aceitou a ocorrência.
    """
    deps = ctx.deps
    deps.registrar_tool("cancelar")
    estado = deps.estado
    real = carteirinha_real(deps)
    if not real:
        return MSG_SEM_IDENTIDADE
    numero = numero.strip().upper()
    try:
        ags = await chamar_legado(
            deps, "listar_agendamentos", deps.legado.listar_agendamentos(real)
        )
    except FalhaLegado as f:
        return f.mensagem
    alvo = next((a for a in ags if a.numero == numero), None)
    if alvo is None:
        # posse: nunca cancela consulta que não é do paciente identificado (regra 4)
        return "Esse número não está entre as consultas do paciente. Chame listar_agendamentos."
    if menos_de_24h(alvo.data_hora, deps.hoje):
        aceito = (
            ciente_da_ocorrencia
            and estado.cancelamento_pendente == numero
            and estado.cancelamento_pendente_turno is not None
            and estado.cancelamento_pendente_turno < estado.turno
        )
        if not aceito:
            estado.cancelamento_pendente = numero
            estado.cancelamento_pendente_turno = estado.turno
            return AVISO_OCORRENCIA
    try:
        canc = await chamar_legado(deps, "cancelar", deps.legado.cancelar(numero))
    except FalhaLegado as f:
        return f.mensagem
    estado.cancelamento_pendente = None
    estado.cancelamento_pendente_turno = None
    _esquecer_agendamento(estado, numero)
    deps.eventos.emitir(TipoEvento.AGENDAMENTO_CANCELADO, ocorrencia=canc.gerou_ocorrencia)
    extra = " Gerou ocorrência no cadastro." if canc.gerou_ocorrencia else " Sem ocorrência."
    return f"Consulta {numero} cancelada.{extra}"


def _esquecer_agendamento(estado: EstadoConversa, numero: str) -> None:
    """Depois de cancelar: o estado não pode continuar dizendo "JÁ AGENDADO"."""
    hp = estado.horario_proposto
    desta_conversa = numero in estado.agendamentos_criados or (
        hp is not None and hp.numero_agendamento == numero
    )
    if hp is not None and hp.numero_agendamento == numero:
        estado.horario_proposto = None
    if numero in estado.agendamentos_criados:
        estado.agendamentos_criados.remove(numero)
    if desta_conversa:
        estado.ciclo_agendamento += 1


TOOLS_AGENDAMENTO = [
    listar_especialidades,
    listar_unidades,
    buscar_horarios,
    propor_agendamento,
    agendar,
    listar_agendamentos,
    cancelar,
]
