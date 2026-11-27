"""Cadastro aberto (demonstração): qualquer carteirinha atende, cadastrados seguem estritos."""

from __future__ import annotations

import httpx
import pytest
from mcp import Client

from app.adapters.legado import BeneficiarioNaoEncontrado, LegadoClient
from app.ferramentas import Recursos
from app.guardrails.pii import CofrePII
from app.mcp_server import criar_servidor
from app.storage.memoria import RepositorioMemoria
from legado_mock.server import Config, carregar_estado, criar_app


def _legado(aberto: bool) -> LegadoClient:
    cfg = Config(latencia_min=0, latencia_max=0, taxa_erro=0, cadastro_aberto=aberto)
    app = criar_app(cfg, carregar_estado())
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://legado")
    return LegadoClient(http=http, backoff_base=0.0)


async def _chamar(c: Client, tool: str, **args) -> dict:
    r = await c.call_tool(tool, args)
    assert not r.is_error, r.content
    return r.structured_content


async def test_carteirinha_qualquer_identifica_e_agenda():
    legado = _legado(aberto=True)
    rec = Recursos(legado=legado, repositorio=RepositorioMemoria())
    ident = {"carteirinha": "VS-123456", "nascimento": "15/03/1992"}
    async with Client(criar_servidor(rec)) as c:
        pac = await _chamar(c, "identificar_paciente", **ident)
        assert pac["confirmado"] and pac["situacao"] == "ATIVO"
        h = (await _chamar(c, "buscar_horarios", especialidade="clinica geral"))["horarios"][0]
        prop = await _chamar(
            c, "propor_agendamento", **ident, cod_medico=h["cod_medico"], data_hora=h["data_hora"]
        )
        conf = await _chamar(c, "confirmar_agendamento", proposta_id=prop["proposta_id"])
        assert conf["ok"] and conf["numero"]
    await legado.aclose()


async def test_cadastrado_continua_exigindo_o_nascimento_certo():
    legado = _legado(aberto=True)
    rec = Recursos(legado=legado, repositorio=RepositorioMemoria())
    async with Client(criar_servidor(rec)) as c:
        r = await _chamar(
            c, "identificar_paciente", carteirinha="VS-410727955", nascimento="01/01/1990"
        )
        assert not r["confirmado"]
    await legado.aclose()


async def test_cadastro_fechado_nao_encontra():
    legado = _legado(aberto=False)
    with pytest.raises(BeneficiarioNaoEncontrado):
        await legado.consultar_beneficiario("VS-123456")
    await legado.aclose()


@pytest.mark.parametrize(
    "texto, real",
    [
        ("minha carteirinha é 123456", "VS-123456"),
        ("VS-55443", "VS-55443"),
        ("987654321", "VS-987654321"),
        ("vs 123456789012", "VS-123456789012"),
    ],
)
def test_mascara_carteirinhas_de_tamanhos_variados(texto, real):
    cofre = CofrePII()
    mascarado = cofre.mascarar(texto)
    assert "[CART_1]" in mascarado
    assert cofre.valor("[CART_1]") == real
