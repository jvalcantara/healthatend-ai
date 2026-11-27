"""Núcleo único de ferramentas: o mesmo código de negócio para qualquer consumidor.

Consumidores: o servidor MCP (`app/mcp_server.py`) e o orquestrador LangGraph
(`app/orquestradores/langgraph_serena.py`). As tools do Pydantic AI (`app/tools/`) continuam
sendo a implementação de produção; este núcleo reusa as mesmas peças (adapter do legado,
catálogo da rede, protocolo idempotente do legado, regra das 24h, retriever, métricas).

Diferença de modelo: aqui não há sessão. Cada chamada que toca dados do paciente traz a
identidade (carteirinha + nascimento), e a confirmação de um agendamento usa uma proposta
guardada no `Repositorio` (cofre cifrado, com expiração): funciona em serverless e em stdio.
"""

from app.ferramentas.nucleo import (
    Agendamentos,
    Cancelamento,
    Confirmacao,
    Consulta,
    HorarioLivre,
    Horarios,
    Identificacao,
    Paciente,
    Proposta,
    Recursos,
    RespostaManual,
    TrechoManual,
    buscar_horarios,
    cancelar_agendamento,
    confirmar_agendamento,
    consultar_manual,
    identificar_paciente,
    listar_agendamentos,
    metricas,
    propor_agendamento,
)

__all__ = [
    "Agendamentos",
    "Cancelamento",
    "Confirmacao",
    "Consulta",
    "HorarioLivre",
    "Horarios",
    "Identificacao",
    "Paciente",
    "Proposta",
    "Recursos",
    "RespostaManual",
    "TrechoManual",
    "buscar_horarios",
    "cancelar_agendamento",
    "confirmar_agendamento",
    "consultar_manual",
    "identificar_paciente",
    "listar_agendamentos",
    "metricas",
    "propor_agendamento",
]
