"""HANDOFF: passagem para humano com resumo estruturado (determinístico, sem LLM).

O atendente recebe motivo, intenção, dados já coletados (em TOKENS, nunca o valor real:
o painel do atendente desmascara com o cofre se tiver permissão), o que foi tentado e as
últimas mensagens. Assim ele não precisa perguntar tudo de novo. Gerar o resumo em código
em vez de pedir a um LLM: custo zero, latência zero e nunca "esquece" um campo.
"""

from __future__ import annotations

import uuid

from app import relogio
from app.contracts import Mensagem, Papel, TicketHumano
from app.tools.deps import EstadoConversa

MAX_MSGS_RESUMO = 6
MAX_CHARS_MSG = 200


def criar_ticket(
    *,
    conversa_id: str,
    motivo: str,
    prioridade: str,
    estado: EstadoConversa,
    historico: list[Mensagem],
    texto_atual: str | None = None,
) -> TicketHumano:
    coletados: list[str] = []
    if estado.carteirinha_token:
        situacao = "confirmada" if estado.identidade_confirmada else "NÃO confirmada"
        coletados.append(f"carteirinha {estado.carteirinha_token} (identidade {situacao})")
    if estado.identidade_confirmada:
        coletados.append(f"plano {estado.plano}, situação {estado.situacao}")
    if estado.especialidade:
        coletados.append(f"especialidade {estado.especialidade}")
    if hp := estado.horario_proposto:
        status = (
            f"agendado nº {hp.numero_agendamento}" if hp.numero_agendamento else "não confirmado"
        )
        coletados.append(
            f"horário proposto {hp.data_hora:%d/%m/%Y %H:%M} {hp.cod_medico} "
            f"{hp.unidade} ({status})"
        )
    if estado.agendamentos_criados:
        coletados.append("agendamentos criados: " + ", ".join(estado.agendamentos_criados))

    msgs = list(historico[-MAX_MSGS_RESUMO:])
    linhas_msgs = [
        f"  {'Paciente' if m.papel == Papel.USUARIO else 'Serena'}: {m.texto[:MAX_CHARS_MSG]}"
        for m in msgs
    ]
    if texto_atual:
        linhas_msgs.append(f"  Paciente: {texto_atual[:MAX_CHARS_MSG]}")

    intencao = estado.ultima_intencao.value if estado.ultima_intencao else "não identificada"
    resumo = "\n".join(
        [
            f"Motivo: {motivo}",
            f"Prioridade: {prioridade}",
            f"Intenção: {intencao}",
            "Dados já coletados: " + ("; ".join(coletados) if coletados else "nenhum"),
            "Já tentado: "
            + (", ".join(estado.tools_tentadas) if estado.tools_tentadas else "nada")
            + (f" | erros: {', '.join(estado.erros[-3:])}" if estado.erros else ""),
            "Últimas mensagens (mascaradas):",
            *linhas_msgs,
        ]
    )
    return TicketHumano(
        id=f"TK-{uuid.uuid4().hex[:10].upper()}",
        conversa_id=conversa_id,
        motivo=motivo,
        prioridade=prioridade,
        resumo=resumo,
        criado_em=relogio.agora(),
    )
