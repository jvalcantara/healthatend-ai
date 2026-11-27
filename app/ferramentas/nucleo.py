"""Ferramentas do atendimento como funções async puras: entrada e saída em modelos Pydantic.

Travas (em código, iguais às das tools do Pydantic AI):
- identidade: carteirinha + nascimento conferidos no legado em TODA chamada com dado do
  paciente; após `MAX_FALHAS_IDENTIDADE` erros a carteirinha fica bloqueada por 24h (anti
  força bruta, já que aqui não há sessão para contar tentativas);
- agendar exige proposta prévia: `propor_agendamento` valida identidade, plano ativo e se o
  horário está livre de verdade; `confirmar_agendamento(proposta_id)` efetiva usando o
  `proposta_id` como protocolo idempotente do legado (repetir devolve o MESMO agendamento);
- cancelar com menos de 24h só avisa, a não ser com `ciente_ocorrencia=True`;
- posse: só cancela consulta que está na lista do paciente identificado.

Erros do legado nunca viram exceção para o consumidor: voltam como `ok=False` + `mensagem`.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field, field_validator

from app import relogio
from app.adapters.legado import (
    BeneficiarioNaoEncontrado,
    ErroLegado,
    LegadoClient,
    LegadoIndisponivel,
)
from app.contracts import Metricas, Repositorio, Retriever, TipoEvento
from app.models import Beneficiario, Especialidade, Situacao
from app.tools import rede
from app.tools._legado import MSG_INDISPONIVEL, mensagem_erro_legado
from app.tools.agendamento import (
    AVISO_OCORRENCIA,
    MAX_HORARIOS,
    descrever_horario,
    menos_de_24h,
)
from app.tools.cobertura import MAX_CHARS_TRECHO
from app.tools.comum import CARENCIA_CONSULTA_DIAS, _parse_data
from app.tools.deps import ColetorEventos

VALIDADE_PROPOSTA = timedelta(minutes=15)
MAX_FALHAS_IDENTIDADE = 5
MSG_NAO_CONFEREM = "Os dados não conferem. Confira carteirinha e data de nascimento."
MSG_BLOQUEADA = (
    "Muitas tentativas de identificação com esta carteirinha. Por segurança, o acesso digital "
    "está bloqueado por até 24h; o paciente pode falar com um atendente."
)
_CHAVE_PROPOSTA = "__proposta__"
_CHAVE_FALHAS = "__falhas__"
_CARTEIRINHA = re.compile(r"^(?:VS ?-? ?)?(\d{5,12})$", re.IGNORECASE)


# ==================================================================== modelos
class Identificacao(BaseModel):
    """Carteirinha + nascimento: exigidos em toda chamada que toca dados do paciente."""

    carteirinha: str = Field(description="Carteirinha (VS-000000000; 5 a 12 dígitos).")
    nascimento: date = Field(description="Data de nascimento (AAAA-MM-DD ou DD/MM/AAAA).")

    @field_validator("carteirinha")
    @classmethod
    def _normalizar_carteirinha(cls, v: str) -> str:
        m = _CARTEIRINHA.match(v.strip())
        if not m:
            raise ValueError("carteirinha deve ter de 5 a 12 dígitos (ex.: VS-000000000)")
        return f"VS-{m.group(1)}"

    @field_validator("nascimento", mode="before")
    @classmethod
    def _aceitar_formatos_br(cls, v: object) -> object:
        if isinstance(v, str) and (d := _parse_data(v)):
            return d
        return v


class Resultado(BaseModel):
    ok: bool = True
    mensagem: str = ""


class Paciente(Resultado):
    """Identidade confirmada, com o mínimo de dado pessoal (nome mascarado)."""

    confirmado: bool = False
    nome: str | None = Field(default=None, description='Nome mascarado, ex.: "Maria A."')
    plano: str | None = None
    situacao: str | None = None
    odonto: bool | None = None
    carencia_consultas_cumprida: bool | None = None


class HorarioLivre(BaseModel):
    cod_medico: str
    medico: str
    especialidade: str
    unidade: str
    unidade_nome: str
    data_hora: datetime


class Horarios(Resultado):
    especialidade: str | None = None
    horarios: list[HorarioLivre] = Field(default_factory=list)


class Proposta(Resultado):
    proposta_id: str | None = None
    resumo: str | None = None
    expira_em: datetime | None = None


class Confirmacao(Resultado):
    numero: str | None = None
    resumo: str | None = None
    repetida: bool = Field(default=False, description="True se a proposta já estava confirmada.")


class Consulta(BaseModel):
    numero: str
    data_hora: datetime | None
    medico: str | None
    especialidade: str | None
    unidade: str | None


class Agendamentos(Resultado):
    consultas: list[Consulta] = Field(default_factory=list)


class Cancelamento(Resultado):
    cancelado: bool = False
    precisa_ciencia: bool = False
    gerou_ocorrencia: bool | None = None


class TrechoManual(BaseModel):
    id: str
    secao: str
    texto: str


class RespostaManual(Resultado):
    trechos: list[TrechoManual] = Field(default_factory=list)
    fontes: list[str] = Field(default_factory=list)


# ==================================================================== recursos
@dataclass
class Recursos:
    """Dependências injetadas. `eventos` é opcional: o orquestrador passa o coletor do turno
    (eventos vão para o painel); o servidor MCP não emite eventos de conversa."""

    legado: LegadoClient
    repositorio: Repositorio
    retriever: Retriever | None = None
    eventos: ColetorEventos | None = None
    relogio: Callable[[], datetime] = relogio.agora
    validade_proposta: timedelta = VALIDADE_PROPOSTA

    def com_eventos(self, eventos: ColetorEventos) -> Recursos:
        return replace(self, eventos=eventos)

    def emitir(self, tipo: TipoEvento, **dados: object) -> None:
        if self.eventos is not None:
            self.eventos.emitir(tipo, **dados)


class _Falha(Exception):
    def __init__(self, mensagem: str):
        super().__init__(mensagem)
        self.mensagem = mensagem


async def _legado[T](rec: Recursos, operacao: str, chamada: Awaitable[T]) -> T:
    try:
        return await chamada
    except LegadoIndisponivel as e:
        rec.emitir(TipoEvento.ERRO_LEGADO, operacao=operacao)
        raise _Falha(MSG_INDISPONIVEL) from e
    except ErroLegado as e:
        raise _Falha(mensagem_erro_legado(e)) from e


def _chave_identidade(carteirinha: str) -> str:
    # a carteirinha não vai em texto claro para a coluna conversa_id do cofre
    return "id:" + hashlib.sha256(carteirinha.encode()).hexdigest()[:24]


async def _conferir(rec: Recursos, ident: Identificacao) -> Beneficiario:
    """Beneficiário se carteirinha + nascimento conferem; senão `_Falha` (sem dizer qual)."""
    chave = _chave_identidade(ident.carteirinha)
    falhas = int((await rec.repositorio.carregar_cofre(chave)).get(_CHAVE_FALHAS, "0"))
    if falhas >= MAX_FALHAS_IDENTIDADE:
        raise _Falha(MSG_BLOQUEADA)
    try:
        benef = await _legado(
            rec, "consultar_beneficiario", rec.legado.consultar_beneficiario(ident.carteirinha)
        )
    except _Falha as f:
        if not isinstance(f.__cause__, BeneficiarioNaoEncontrado):
            raise
        benef = None  # não revela se a carteirinha existe
    if benef is None or (not benef.demonstracao and benef.nascimento != ident.nascimento):
        await rec.repositorio.salvar_cofre(chave, {_CHAVE_FALHAS: str(falhas + 1)})
        raise _Falha(MSG_NAO_CONFEREM)
    return benef


def _nome_mascarado(nome: str) -> str:
    partes = nome.split()
    return f"{partes[0]} {partes[1][0]}." if len(partes) > 1 else partes[0]


def _resumo(dt: datetime, cod_medico: str, unidade: str, medico: str | None = None) -> str:
    med = rede.medico(cod_medico) or {}
    esp = rede.especialidades().get(med.get("especialidade", ""), "")
    texto = descrever_horario(dt, medico or med.get("nome", cod_medico), unidade)
    return f"{texto} ({esp})" if esp else texto


# ==================================================================== ferramentas
async def identificar_paciente(rec: Recursos, ident: Identificacao) -> Paciente:
    """Confirma a identidade e devolve plano/situação, sem PII além do nome mascarado."""
    try:
        b = await _conferir(rec, ident)
    except _Falha as f:
        return Paciente(ok=False, mensagem=f.mensagem)
    carencia_ok = b.dias_desde_adesao(rec.relogio().date()) >= CARENCIA_CONSULTA_DIAS
    avisos = []
    if b.situacao != Situacao.ATIVO:
        avisos.append(f"Plano {b.situacao.value}: não é possível agendar consulta eletiva.")
    if not carencia_ok:
        avisos.append("Carência de 30 dias para consultas ainda não cumprida.")
    return Paciente(
        confirmado=True,
        mensagem=" ".join(["Identidade confirmada.", *avisos]),
        nome=_nome_mascarado(b.nome),
        plano=b.plano.value,
        situacao=b.situacao.value,
        odonto=b.odonto,
        carencia_consultas_cumprida=carencia_ok,
    )


async def buscar_horarios(
    rec: Recursos,
    especialidade: str,
    a_partir_de: date | None = None,
    dias: int = 7,
    unidade: str | None = None,
) -> Horarios:
    """Horários livres (não exige identidade: a agenda não tem dado de paciente)."""
    cod = rede.resolver_especialidade(especialidade)
    if not cod:
        opcoes = ", ".join(f"{c} ({n})" for c, n in rede.especialidades().items())
        return Horarios(ok=False, mensagem=f"Especialidade não reconhecida. Opções: {opcoes}.")
    cod_unid = rede.resolver_unidade(unidade) if unidade else None
    if unidade and not cod_unid:
        return Horarios(ok=False, mensagem="Unidade não reconhecida (U01, U02 ou U03).")
    agora = rec.relogio()
    inicio = a_partir_de or (agora.date() + timedelta(days=1))
    try:
        livres = await _legado(
            rec,
            "buscar_horarios",
            rec.legado.buscar_horarios(
                Especialidade(cod), inicio, dias=max(1, min(dias, 14)), unidade=cod_unid
            ),
        )
    except _Falha as f:
        return Horarios(ok=False, mensagem=f.mensagem, especialidade=cod)
    horarios = [
        HorarioLivre(
            cod_medico=h.cod_medico,
            medico=h.medico,
            especialidade=cod,
            unidade=h.unidade,
            unidade_nome=rede.nome_unidade(h.unidade),
            data_hora=h.data_hora,
        )
        for h in livres
        if h.data_hora > agora
    ][:MAX_HORARIOS]
    msg = "" if horarios else "Nenhum horário livre nesse período: tente outra data ou unidade."
    return Horarios(especialidade=cod, horarios=horarios, mensagem=msg)


async def propor_agendamento(
    rec: Recursos, ident: Identificacao, cod_medico: str, data_hora: datetime
) -> Proposta:
    """Valida identidade + plano + horário livre e guarda a proposta (não agenda nada)."""
    try:
        benef = await _conferir(rec, ident)
    except _Falha as f:
        return Proposta(ok=False, mensagem=f.mensagem)
    if benef.situacao != Situacao.ATIVO:
        return Proposta(
            ok=False, mensagem=f"Plano {benef.situacao.value}: não agenda consulta eletiva."
        )
    med = rede.medico(cod_medico)
    data_hora = data_hora.replace(tzinfo=None, second=0, microsecond=0)
    if med is None:
        return Proposta(ok=False, mensagem="Médico não encontrado. Use um cod_medico da busca.")
    if data_hora <= rec.relogio():
        return Proposta(ok=False, mensagem="Esse horário já passou. Busque horários futuros.")
    try:
        livres = await _legado(
            rec,
            "buscar_horarios",
            rec.legado.buscar_horarios(
                Especialidade(med["especialidade"]), data_hora.date(), dias=1
            ),
        )
    except _Falha as f:
        return Proposta(ok=False, mensagem=f.mensagem)
    slot = next(
        (h for h in livres if h.cod_medico == med["cod"] and h.data_hora == data_hora), None
    )
    if slot is None:
        return Proposta(
            ok=False, mensagem="Esse horário não está livre. Chame buscar_horarios de novo."
        )
    proposta_id = "PR" + secrets.token_hex(15)  # 120 bits: vale como capacidade de confirmar
    expira = rec.relogio() + rec.validade_proposta
    resumo = _resumo(data_hora, med["cod"], slot.unidade, slot.medico)
    registro = {
        "carteirinha": ident.carteirinha,
        "cod_medico": med["cod"],
        "especialidade": med["especialidade"],
        "data_hora": data_hora.isoformat(),
        "resumo": resumo,
        "expira_em": expira.isoformat(),
        "numero": None,
    }
    await _salvar_proposta(rec, proposta_id, registro)
    aviso = ""
    if benef.dias_desde_adesao(rec.relogio().date()) < CARENCIA_CONSULTA_DIAS:
        aviso = " Atenção: a carência de 30 dias para consultas ainda não foi cumprida."
    return Proposta(
        proposta_id=proposta_id,
        resumo=resumo,
        expira_em=expira,
        mensagem="Proposta registrada: peça a confirmação do paciente antes de confirmar." + aviso,
    )


async def confirmar_agendamento(rec: Recursos, proposta_id: str) -> Confirmacao:
    """Efetiva a proposta. `proposta_id` é o protocolo idempotente: repetir não duplica."""
    registro = await _carregar_proposta(rec, proposta_id)
    if registro is None:
        return Confirmacao(ok=False, mensagem="Proposta não encontrada. Proponha de novo.")
    if registro["numero"]:
        return Confirmacao(
            numero=registro["numero"],
            resumo=registro["resumo"],
            repetida=True,
            mensagem=f"Esse agendamento já estava confirmado (nº {registro['numero']}).",
        )
    if datetime.fromisoformat(registro["expira_em"]) < rec.relogio():
        return Confirmacao(ok=False, mensagem="A proposta expirou. Busque e proponha de novo.")
    try:
        ag = await _legado(
            rec,
            "agendar",
            rec.legado.agendar(
                registro["carteirinha"],
                registro["cod_medico"],
                datetime.fromisoformat(registro["data_hora"]),
                protocolo=proposta_id,
            ),
        )
    except _Falha as f:
        return Confirmacao(ok=False, mensagem=f.mensagem)
    registro["numero"] = ag.numero
    await _salvar_proposta(rec, proposta_id, registro)
    rec.emitir(TipoEvento.AGENDAMENTO_CRIADO, especialidade=registro["especialidade"])
    return Confirmacao(
        numero=ag.numero,
        resumo=registro["resumo"],
        mensagem=(
            f"Agendamento confirmado, nº {ag.numero}. Cancelamento com menos de 24h gera "
            "ocorrência; chegar 15 min antes com a carteirinha."
        ),
    )


async def listar_agendamentos(rec: Recursos, ident: Identificacao) -> Agendamentos:
    try:
        await _conferir(rec, ident)
        ags = await _legado(
            rec, "listar_agendamentos", rec.legado.listar_agendamentos(ident.carteirinha)
        )
    except _Falha as f:
        return Agendamentos(ok=False, mensagem=f.mensagem)
    consultas = [
        Consulta(
            numero=a.numero,
            data_hora=a.data_hora,
            medico=a.medico,
            especialidade=rede.especialidades().get(a.especialidade.value)
            if a.especialidade
            else None,
            unidade=rede.nome_unidade(a.unidade) if a.unidade else None,
        )
        for a in ags
    ]
    return Agendamentos(
        consultas=consultas, mensagem="" if consultas else "Nenhuma consulta futura agendada."
    )


async def cancelar_agendamento(
    rec: Recursos, ident: Identificacao, numero: str, ciente_ocorrencia: bool = False
) -> Cancelamento:
    """Cancela uma consulta DO paciente. Com menos de 24h, sem ciência, só avisa."""
    numero = numero.strip().upper()
    try:
        await _conferir(rec, ident)
        ags = await _legado(
            rec, "listar_agendamentos", rec.legado.listar_agendamentos(ident.carteirinha)
        )
    except _Falha as f:
        return Cancelamento(ok=False, mensagem=f.mensagem)
    alvo = next((a for a in ags if a.numero == numero), None)
    if alvo is None:
        return Cancelamento(ok=False, mensagem="Esse número não está entre as consultas.")
    if menos_de_24h(alvo.data_hora, rec.relogio()) and not ciente_ocorrencia:
        return Cancelamento(precisa_ciencia=True, mensagem=AVISO_OCORRENCIA)
    try:
        canc = await _legado(rec, "cancelar", rec.legado.cancelar(numero))
    except _Falha as f:
        return Cancelamento(ok=False, mensagem=f.mensagem)
    rec.emitir(TipoEvento.AGENDAMENTO_CANCELADO, ocorrencia=canc.gerou_ocorrencia)
    extra = "Gerou ocorrência no cadastro." if canc.gerou_ocorrencia else "Sem ocorrência."
    return Cancelamento(
        cancelado=True,
        gerou_ocorrencia=canc.gerou_ocorrencia,
        mensagem=f"Consulta {numero} cancelada. {extra}",
    )


async def consultar_manual(rec: Recursos, pergunta: str, k: int = 4) -> RespostaManual:
    """Trechos do Manual do Beneficiário (RAG híbrido) com os ids para citar."""
    if rec.retriever is None:
        return RespostaManual(ok=False, mensagem="Busca no manual indisponível agora.")
    trechos = await rec.retriever.buscar(pergunta, k=max(1, min(k, 8)))
    saida = [
        TrechoManual(id=t.id, secao=t.secao, texto=t.texto[:MAX_CHARS_TRECHO]) for t in trechos
    ]
    return RespostaManual(
        trechos=saida,
        fontes=[t.id for t in saida],
        mensagem="" if saida else "Nenhum trecho encontrado: diga que não sabe.",
    )


async def metricas(rec: Recursos) -> Metricas:
    """Métricas agregadas do painel (sem nenhum dado pessoal)."""
    return await rec.repositorio.metricas()


# ==================================================================== propostas
def _chave_proposta(proposta_id: str) -> str:
    return f"proposta:{proposta_id}"


async def _salvar_proposta(rec: Recursos, proposta_id: str, registro: dict) -> None:
    # cofre: cifrado (a proposta tem a carteirinha) e com TTL; vale em memória e Postgres
    await rec.repositorio.salvar_cofre(
        _chave_proposta(proposta_id), {_CHAVE_PROPOSTA: json.dumps(registro)}
    )


async def _carregar_proposta(rec: Recursos, proposta_id: str) -> dict | None:
    if not re.fullmatch(r"PR[0-9a-f]{30}", proposta_id.strip()):
        return None
    bruto = (await rec.repositorio.carregar_cofre(_chave_proposta(proposta_id.strip()))).get(
        _CHAVE_PROPOSTA
    )
    return json.loads(bruto) if bruto else None
