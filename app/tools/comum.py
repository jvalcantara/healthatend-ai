"""Tools compartilhadas pelos especialistas."""

from __future__ import annotations

from datetime import date, datetime

from pydantic_ai import RunContext

from app.context.chunking import fontes_da_situacao
from app.guardrails.pii import CofrePII, encontrar_tokens
from app.guardrails.saida import verificar_saida
from app.models import Situacao
from app.tools._legado import FalhaLegado, chamar_legado
from app.tools.deps import DepsAtendimento

MAX_TENTATIVAS_IDENTIDADE = 3
CARENCIA_CONSULTA_DIAS = 30


def _parse_data(texto: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(texto.strip(), fmt).date()
        except ValueError:
            continue
    return None


def carteirinha_real(deps: DepsAtendimento) -> str | None:
    """Valor real da carteirinha CONFIRMADA (só a camada de tools enxerga)."""
    if not deps.estado.identidade_confirmada or not deps.estado.carteirinha_token:
        return None
    return deps.cofre.valor(deps.estado.carteirinha_token)


MSG_SEM_IDENTIDADE = (
    "Identidade ainda não confirmada. Peça a carteirinha e a data de nascimento e chame "
    "consultar_beneficiario antes."
)


async def consultar_beneficiario(
    ctx: RunContext[DepsAtendimento], carteirinha: str, data_nascimento: str
) -> str:
    """Confirma a identidade do paciente e traz o resumo do plano.

    Args:
        carteirinha: o TOKEN da carteirinha como aparece na conversa, ex.: "[CART_1]".
        data_nascimento: o TOKEN da data de nascimento como aparece na conversa, ex.:
            "[DATA_1]" (ou a data em DD/MM/AAAA, se o paciente escreveu sem o ano completo).
    """
    deps = ctx.deps
    deps.registrar_tool("consultar_beneficiario")
    estado = deps.estado
    if estado.tentativas_identidade >= MAX_TENTATIVAS_IDENTIDADE:
        deps.pedido_humano = deps.pedido_humano or "identidade_nao_confirmada"
        return (
            "Limite de tentativas de identificação atingido. Diga que, por segurança, vai "
            "transferir para um atendente."
        )
    tokens = encontrar_tokens(carteirinha)
    token = tokens[0] if tokens else carteirinha.strip()
    real = deps.cofre.valor(token)
    if not real or not token.startswith("[CART_"):
        return "Use o token da carteirinha que aparece na conversa (ex.: [CART_1])."
    # a data de nascimento chega ao LLM como [DATA_n]: só a tool vê o valor real
    tokens_data = [t for t in encontrar_tokens(data_nascimento) if t.startswith("[DATA_")]
    data_real = deps.cofre.valor(tokens_data[0]) if tokens_data else data_nascimento
    nascimento = _parse_data(data_real or "")
    if nascimento is None:
        return "Data de nascimento em formato inválido. Peça no formato DD/MM/AAAA."
    try:
        benef = await chamar_legado(
            deps, "consultar_beneficiario", deps.legado.consultar_beneficiario(real)
        )
    except FalhaLegado as f:
        return f.mensagem
    if not benef.demonstracao and benef.nascimento != nascimento:
        estado.tentativas_identidade += 1
        # não revela qual dado está errado nem o valor correto (LGPD / engenharia social)
        return (
            "Os dados não conferem. Peça para o paciente conferir carteirinha e data de nascimento."
        )
    estado.carteirinha_token = token
    estado.identidade_confirmada = True
    estado.primeiro_nome = benef.nome.split()[0]
    estado.plano = benef.plano.value
    estado.situacao = benef.situacao.value
    estado.odonto = benef.odonto
    estado.carencia_consultas_ok = (
        benef.dias_desde_adesao(deps.hoje.date()) >= CARENCIA_CONSULTA_DIAS
    )
    avisos = []
    if benef.situacao == Situacao.SUSPENSO:
        avisos.append(
            "Plano SUSPENSO: não agenda eletiva; regularização reativa em até 2 dias úteis."
        )
    elif benef.situacao == Situacao.CANCELADO:
        avisos.append("Plano CANCELADO: sem cobertura.")
    if not estado.carencia_consultas_ok:
        avisos.append("Carência de 30 dias para consultas eletivas ainda não cumprida.")
    for f in fontes_da_situacao(estado.situacao, estado.carencia_consultas_ok):
        if f not in deps.fontes:
            deps.fontes.append(f)
    return (
        f"Identidade confirmada. Primeiro nome: {estado.primeiro_nome}. Plano {estado.plano}, "
        f"situação {estado.situacao}, Odonto+: {'sim' if benef.odonto else 'não'}. "
        + " ".join(avisos)
    ).strip()


def motivo_seguro(motivo: str, cofre: CofrePII) -> str:
    """Texto livre do LLM vai para o ticket: passa pelo mascaramento e pelo guardrail de saída.

    PII crua vira token (ou "[dado removido]"), token de outra conversa é removido e conteúdo
    clínico (diagnóstico/prescrição) não vira "motivo".
    """
    texto = " ".join(cofre.mascarar(motivo or "").split())[:120]
    verif = verificar_saida(texto, cofre)
    if not texto or {"diagnostico", "prescricao"} & set(verif.acionados):
        return "pedido do especialista"
    return verif.texto


async def transferir_para_humano(ctx: RunContext[DepsAtendimento], motivo: str) -> str:
    """Transfere a conversa para um atendente humano.

    Use quando o paciente pedir, houver reclamação formal, dúvida jurídica/financeira
    complexa, o sistema estiver indisponível e o paciente aceitar, ou após 2 tentativas
    sem resolver.

    Args:
        motivo: motivo curto, sem dados pessoais (ex.: "paciente pediu", "reclamação formal").
    """
    ctx.deps.registrar_tool("transferir_para_humano")
    ctx.deps.pedido_humano = motivo_seguro(motivo, ctx.deps.cofre)
    return (
        "Transferência registrada. Avise o paciente que um atendente vai continuar o atendimento."
    )
