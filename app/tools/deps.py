"""Dependências tipadas injetadas nas tools (via `RunContext.deps`) e estado da conversa."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app import relogio
from app.adapters.legado import LegadoClient
from app.contracts import Evento, Intencao, Retriever, TipoEvento, Trecho
from app.guardrails.pii import CofrePII

Fluxo = Literal["agendamento", "cobertura"]
# O que o fluxo espera do paciente na PRÓXIMA mensagem (decide se dá para pular o roteador).
Aguardando = Literal["identidade", "horario", "confirmacao"]


class HorarioProposto(BaseModel):
    cod_medico: str
    medico: str
    unidade: str
    especialidade: str
    data_hora: datetime
    proposto_no_turno: int
    numero_agendamento: str | None = None  # preenchido depois de efetivado


class EstadoConversa(BaseModel):
    """Estado de negócio da conversa, persistido entre mensagens (serverless).

    É o "contexto compacto": em vez de reenviar ao LLM toda a transcrição de tools dos
    turnos anteriores, o especialista recebe este resumo (só tokens, nenhum dado real).
    """

    turno: int = 0
    fluxo_ativo: Fluxo | None = None
    aguardando: Aguardando | None = None
    ultima_intencao: Intencao | None = None
    carteirinha_token: str | None = None
    identidade_confirmada: bool = False
    tentativas_identidade: int = 0
    primeiro_nome: str | None = None
    plano: str | None = None
    situacao: str | None = None
    odonto: bool | None = None
    carencia_consultas_ok: bool | None = None
    especialidade: str | None = None
    ultimos_horarios: list[dict] = Field(default_factory=list)  # última busca (máx. 6)
    horario_proposto: HorarioProposto | None = None
    agendamentos_criados: list[str] = Field(default_factory=list)
    # muda a cada cancelamento de consulta desta conversa: entra no protocolo idempotente para
    # que reagendar o MESMO horário depois de cancelar gere um agendamento novo
    ciclo_agendamento: int = 0
    cancelamento_pendente: str | None = None  # número aguardando ciência de ocorrência
    cancelamento_pendente_turno: int | None = None
    oferta_humano_pendente: bool = False
    tentativas_sem_resolver: int = 0
    tools_tentadas: list[str] = Field(default_factory=list)
    erros: list[str] = Field(default_factory=list)  # mensagens de erro de negócio (sem PII)

    def resumo_para_prompt(self) -> str:
        """Linhas curtas para o prompt do especialista (parte dinâmica, depois do cache)."""
        linhas = [f"Turno atual: {self.turno}."]
        if self.carteirinha_token:
            status = "CONFIRMADA" if self.identidade_confirmada else "NÃO confirmada"
            linhas.append(
                f"Carteirinha do paciente: {self.carteirinha_token} (identidade {status})."
            )
        if self.identidade_confirmada:
            linhas.append(
                f"Paciente: {self.primeiro_nome or '-'}; plano {self.plano}; "
                f"situação {self.situacao}; "
                f"odonto: {'sim' if self.odonto else 'não'}; "
                f"carência de consultas cumprida: {'sim' if self.carencia_consultas_ok else 'não'}."
            )
        if self.especialidade:
            linhas.append(f"Especialidade em andamento: {self.especialidade}.")
        if self.ultimos_horarios and not (
            self.horario_proposto and self.horario_proposto.numero_agendamento
        ):
            linhas.append("Últimos horários oferecidos (médico | data_hora):")
            linhas += [
                f"  {i}) {h['cod_medico']} | {h['data_hora']} | {h['medico']} | {h['unidade']}"
                for i, h in enumerate(self.ultimos_horarios, 1)
            ]
        if hp := self.horario_proposto:
            situacao = (
                f"JÁ AGENDADO (nº {hp.numero_agendamento})"
                if hp.numero_agendamento
                else "aguardando confirmação do paciente"
            )
            linhas.append(
                f"Horário proposto: {hp.data_hora:%d/%m/%Y %H:%M}, {hp.medico}, {hp.unidade} "
                f"({situacao})."
            )
        if self.agendamentos_criados:
            linhas.append(
                f"Agendamentos criados nesta conversa: {', '.join(self.agendamentos_criados)}."
            )
        if self.cancelamento_pendente:
            linhas.append(
                f"Cancelamento de {self.cancelamento_pendente} aguardando o paciente "
                "aceitar a ocorrência."
            )
        return "\n".join(linhas)

    def atualizar_aguardando(self) -> None:
        """Deriva, do estado de negócio, o dado que o fluxo espera na próxima mensagem.

        None = só respostas curtas ("sim", "o segundo") continuam o fluxo sem o roteador.
        """
        if self.fluxo_ativo != "agendamento":
            self.aguardando = None
        elif self.cancelamento_pendente or (
            self.horario_proposto and not self.horario_proposto.numero_agendamento
        ):
            self.aguardando = "confirmacao"
        elif not self.identidade_confirmada:
            self.aguardando = "identidade"
        elif self.ultimos_horarios:
            self.aguardando = "horario"
        else:
            self.aguardando = None


@dataclass
class ColetorEventos:
    """Junta os eventos de uma mensagem; o serviço grava todos no Repositorio no fim."""

    conversa_id: str
    eventos: list[Evento] = field(default_factory=list)

    def emitir(self, tipo_evento: TipoEvento, /, **dados: object) -> Evento:
        ev = Evento(conversa_id=self.conversa_id, tipo=tipo_evento, dados=dados)
        self.eventos.append(ev)
        return ev

    def tipos(self) -> list[TipoEvento]:
        return [e.tipo for e in self.eventos]


@dataclass
class DepsAtendimento:
    conversa_id: str
    cofre: CofrePII
    estado: EstadoConversa
    eventos: ColetorEventos
    legado: LegadoClient | None = None
    retriever: Retriever | None = None
    hoje: datetime = field(default_factory=relogio.agora)
    # efeitos colaterais do turno, lidos pelo serviço depois da execução do agente
    tools_chamadas: list[str] = field(default_factory=list)
    trechos_vistos: dict[str, Trecho] = field(default_factory=dict)
    legado_indisponivel: bool = False
    pedido_humano: str | None = None  # motivo, se o especialista pediu transferência
    fontes: list[str] = field(default_factory=list)  # trechos do manual que fundamentam a regra
    # contexto dinâmico calculado UMA vez por execução do agente: se mudasse entre as chamadas
    # do mesmo turno (o estado muda depois de cada tool), o prefixo do prompt deixaria de ser
    # estável e o prompt caching nunca seria aproveitado.
    contexto_congelado: str | None = None

    def registrar_tool(self, nome: str) -> None:
        self.tools_chamadas.append(nome)
        if nome not in self.estado.tools_tentadas:
            self.estado.tools_tentadas.append(nome)
        self.eventos.emitir(TipoEvento.TOOL_CHAMADA, tool=nome)
