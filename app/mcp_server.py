"""Servidor MCP da Serena: expõe o núcleo de ferramentas (`app/ferramentas/`) a qualquer
cliente MCP (Claude Desktop, Claude Code, outros agentes).

    uv run python -m app.mcp_server        # transporte stdio

Usa o SDK oficial `mcp` 2.x (`MCPServer`, o antigo FastMCP). Fica FORA do caminho de
produção: `mcp` é dependência opcional (extra `frameworks`) e a Vercel não a instala.
Detalhes e configuração do cliente: docs/MCP.md.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app import ferramentas as f
from app.contracts import Metricas

INSTRUCOES = (
    "Ferramentas de atendimento da HealthAtend.AI (rede de clínicas fictícia). Não há sessão: "
    "toda ferramenta com dado do paciente exige carteirinha (VS-000000000) e nascimento. "
    "Para marcar: buscar_horarios -> propor_agendamento -> mostre o resumo ao paciente -> "
    "só depois de um 'sim' explícito, confirmar_agendamento. Leia o resource "
    "serena://regras-atendimento antes de atender."
)

Carteirinha = Annotated[str, Field(description="Carteirinha do paciente, ex.: VS-410727955.")]
Nascimento = Annotated[
    str, Field(description="Data de nascimento do paciente (DD/MM/AAAA ou AAAA-MM-DD).")
]


def criar_servidor(recursos: f.Recursos | None = None) -> MCPServer:
    """Monta o servidor. `recursos=None`: legado, repositório e retriever a partir de settings
    (criados na primeira chamada). Os testes injetam fakes."""
    cache: dict[str, f.Recursos] = {}

    def rec() -> f.Recursos:
        if recursos is not None:
            return recursos
        if "padrao" not in cache:
            cache["padrao"] = _recursos_padrao()
        return cache["padrao"]

    def ident(carteirinha: str, nascimento: str) -> f.Identificacao:
        return f.Identificacao(carteirinha=carteirinha, nascimento=nascimento)

    # WARNING: o log INFO do httpx traria a URL do legado, com a carteirinha na query string
    mcp = MCPServer("serena-healthatend", instructions=INSTRUCOES, log_level="WARNING")

    @mcp.tool(title="Buscar horários livres")
    async def buscar_horarios(
        especialidade: Annotated[
            str,
            Field(description="Código (CLIN, CARD, PED, GIN, DERM, ORTO, ODON) ou nome."),
        ],
        a_partir_de: Annotated[
            date | None, Field(description="Data inicial; vazio = a partir de amanhã.")
        ] = None,
        dias: Annotated[int, Field(ge=1, le=14, description="Janela em dias.")] = 7,
        unidade: Annotated[
            str | None, Field(description="U01, U02, U03 ou nome da unidade.")
        ] = None,
    ) -> f.Horarios:
        """Lista horários livres na agenda da rede (não exige identificação)."""
        return await f.buscar_horarios(rec(), especialidade, a_partir_de, dias, unidade)

    @mcp.tool(title="Identificar paciente")
    async def identificar_paciente(carteirinha: Carteirinha, nascimento: Nascimento) -> f.Paciente:
        """Confirma a identidade e devolve plano e situação. Nome vem mascarado ("Maria A.").
        Dados errados não dizem qual campo falhou; várias falhas bloqueiam a carteirinha."""
        return await f.identificar_paciente(rec(), ident(carteirinha, nascimento))

    @mcp.tool(title="Propor agendamento")
    async def propor_agendamento(
        carteirinha: Carteirinha,
        nascimento: Nascimento,
        cod_medico: Annotated[str, Field(description="cod_medico vindo de buscar_horarios.")],
        data_hora: Annotated[datetime, Field(description="data_hora vinda de buscar_horarios.")],
    ) -> f.Proposta:
        """Valida identidade, plano ativo e se o horário está livre. NÃO agenda: devolve um
        proposta_id (vale 15 min) e o resumo para o paciente confirmar."""
        return await f.propor_agendamento(
            rec(), ident(carteirinha, nascimento), cod_medico, data_hora
        )

    @mcp.tool(title="Confirmar agendamento")
    async def confirmar_agendamento(
        proposta_id: Annotated[str, Field(description="proposta_id de propor_agendamento.")],
    ) -> f.Confirmacao:
        """Efetiva a proposta. Use SÓ depois do 'sim' explícito do paciente ao resumo.
        Idempotente: repetir com o mesmo proposta_id devolve o mesmo agendamento."""
        return await f.confirmar_agendamento(rec(), proposta_id)

    @mcp.tool(title="Listar agendamentos")
    async def listar_agendamentos(
        carteirinha: Carteirinha, nascimento: Nascimento
    ) -> f.Agendamentos:
        """Consultas futuras do paciente identificado."""
        return await f.listar_agendamentos(rec(), ident(carteirinha, nascimento))

    @mcp.tool(title="Cancelar agendamento")
    async def cancelar_agendamento(
        carteirinha: Carteirinha,
        nascimento: Nascimento,
        numero: Annotated[str, Field(description="Número do agendamento, ex.: AG0007001.")],
        ciente_ocorrencia: Annotated[
            bool,
            Field(description="true só depois que o paciente aceitou a ocorrência (<24h)."),
        ] = False,
    ) -> f.Cancelamento:
        """Cancela uma consulta do paciente. Com menos de 24h e sem ciência, NÃO cancela:
        devolve precisa_ciencia=true e o aviso para mostrar ao paciente."""
        return await f.cancelar_agendamento(
            rec(), ident(carteirinha, nascimento), numero, ciente_ocorrencia
        )

    @mcp.tool(title="Consultar o manual do plano")
    async def consultar_manual(
        pergunta: Annotated[str, Field(description="Dúvida objetiva, sem dados pessoais.")],
        k: Annotated[int, Field(ge=1, le=8, description="Quantos trechos.")] = 4,
    ) -> f.RespostaManual:
        """Busca híbrida no Manual do Beneficiário. Responda só com base nos trechos e cite
        os ids de `fontes`."""
        return await f.consultar_manual(rec(), pergunta, k)

    @mcp.tool(title="Métricas do atendimento")
    async def metricas() -> Metricas:
        """Métricas agregadas do painel (conversas, agendamentos, latência, custo), sem PII."""
        return await f.metricas(rec())

    @mcp.resource(
        "serena://regras-atendimento",
        name="regras-atendimento",
        title="Regras do atendimento digital",
        description="Regras de conduta (identidade, emergência, LGPD). Conteúdo CAG da Serena.",
        mime_type="text/markdown",
    )
    def regras() -> str:
        from app.context.cag import regras_atendimento

        return regras_atendimento()

    return mcp


def _recursos_padrao() -> f.Recursos:
    from app.config import get_settings
    from app.context import get_retriever
    from app.legado_local import criar_cliente_legado
    from app.storage import get_repositorio

    s = get_settings()
    return f.Recursos(
        legado=criar_cliente_legado(s),
        repositorio=get_repositorio(),
        retriever=get_retriever(s),
    )


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    criar_servidor().run("stdio")


if __name__ == "__main__":
    main()
