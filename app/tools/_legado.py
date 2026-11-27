"""Tradução de erros do legado em mensagens úteis para o LLM (e para o paciente)."""

from __future__ import annotations

from collections.abc import Awaitable

from app.adapters.legado import (
    AgendamentoNaoEncontrado,
    BeneficiarioInativo,
    BeneficiarioNaoEncontrado,
    ErroLegado,
    HorarioIndisponivel,
    LegadoIndisponivel,
    LimiteAgendamentos,
)
from app.contracts import TipoEvento
from app.tools.deps import DepsAtendimento

MSG_INDISPONIVEL = (
    "SISTEMA_INDISPONIVEL: o sistema de agenda da clínica não respondeu, mesmo depois de "
    "novas tentativas. Peça desculpas, diga que não foi possível concluir agora e ofereça "
    "transferir para um atendente humano. Não chame outras tools de agenda nesta resposta."
)

_MENSAGENS: dict[type[ErroLegado], str] = {
    BeneficiarioNaoEncontrado: (
        "Carteirinha não encontrada. Peça para o paciente conferir o número (VS-000000000)."
    ),
    HorarioIndisponivel: (
        "Esse horário acabou de ser ocupado. Chame buscar_horarios e ofereça outras opções."
    ),
    BeneficiarioInativo: (
        "O plano do paciente não está ativo (suspenso ou cancelado): não é possível agendar "
        "consulta eletiva. Explique que a regularização reativa o plano em até 2 dias úteis "
        "e que urgências continuam atendidas (plano suspenso)."
    ),
    LimiteAgendamentos: (
        "O paciente já tem 2 consultas futuras nesta especialidade (limite do plano). "
        "Ofereça remarcar ou cancelar uma delas."
    ),
    AgendamentoNaoEncontrado: "Agendamento não encontrado. Confira o número com o paciente.",
}


def mensagem_erro_legado(e: ErroLegado) -> str:
    """Mensagem útil (para LLM ou cliente MCP) para um erro de negócio do legado."""
    return _MENSAGENS.get(type(e), f"O sistema recusou a operação ({e.mensagem.lower()}).")


class FalhaLegado(Exception):
    """Carrega a mensagem pronta para devolver ao LLM."""

    def __init__(self, mensagem: str):
        super().__init__(mensagem)
        self.mensagem = mensagem


async def chamar_legado[T](deps: DepsAtendimento, operacao: str, chamada: Awaitable[T]) -> T:
    """Executa a chamada; converte erro de negócio e indisponibilidade em `FalhaLegado`."""
    try:
        return await chamada
    except LegadoIndisponivel as e:
        deps.legado_indisponivel = True
        deps.eventos.emitir(TipoEvento.ERRO_LEGADO, operacao=operacao)
        raise FalhaLegado(MSG_INDISPONIVEL) from e
    except ErroLegado as e:
        msg = mensagem_erro_legado(e)
        deps.estado.erros.append(f"{operacao}: {type(e).__name__}")
        raise FalhaLegado(msg) from e
