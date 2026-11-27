"""Núcleo de ferramentas pelo cliente MCP em memória do SDK (`mcp.Client(servidor)`).

Sem LLM e sem rede: legado simulado no mesmo processo, repositório em memória.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
from mcp import Client

from app.adapters.legado import LegadoClient
from app.contracts import Trecho
from app.ferramentas import Recursos
from app.mcp_server import criar_servidor
from app.relogio import agora
from app.storage.memoria import RepositorioMemoria
from legado_mock.server import Config, carregar_estado, criar_app
from tests.test_atendimento_fakes import RetrieverFake

CART, NASC = "VS-410727955", "07/06/1974"  # Maria (ATIVO), fictícia
ID = {"carteirinha": CART, "nascimento": NASC}


@pytest.fixture
async def legado():
    app = criar_app(Config(latencia_min=0, latencia_max=0, taxa_erro=0), carregar_estado())
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://legado")
    cliente = LegadoClient(http=http, backoff_base=0.0)
    yield cliente
    await cliente.aclose()


@pytest.fixture
def recursos(legado) -> Recursos:
    trechos = [
        Trecho(id="manual#5-reembolso#0", secao="5. Reembolso", texto="reembolso em 30 dias")
    ]
    return Recursos(
        legado=legado, repositorio=RepositorioMemoria(), retriever=RetrieverFake(trechos)
    )


async def chamar(cliente: Client, tool: str, **args) -> dict:
    r = await cliente.call_tool(tool, args)
    assert not r.is_error, r.content
    return r.structured_content


async def test_lista_tools_e_resource_de_regras(recursos):
    async with Client(criar_servidor(recursos)) as c:
        nomes = {t.name for t in (await c.list_tools()).tools}
        assert nomes == {
            "buscar_horarios",
            "identificar_paciente",
            "propor_agendamento",
            "confirmar_agendamento",
            "listar_agendamentos",
            "cancelar_agendamento",
            "consultar_manual",
            "metricas",
        }
        regras = await c.read_resource("serena://regras-atendimento")
        assert "Regras" in regras.contents[0].text


async def test_identidade_errada_recusa_sem_dizer_qual_campo(recursos):
    async with Client(criar_servidor(recursos)) as c:
        ok = await chamar(c, "identificar_paciente", **ID)
        assert ok["confirmado"] and ok["nome"] == "Maria A." and ok["plano"] == "ESSENCIAL"
        assert CART not in str(ok) and "Silva" not in str(ok)

        errado = await chamar(c, "identificar_paciente", carteirinha=CART, nascimento="01/01/1990")
        assert not errado["ok"] and not errado["confirmado"]
        assert (
            errado["mensagem"] == "Os dados não conferem. Confira carteirinha e data de nascimento."
        )
        inexistente = await chamar(
            c, "identificar_paciente", carteirinha="VS-000000001", nascimento=NASC
        )
        assert inexistente["mensagem"] == errado["mensagem"]  # não revela se existe

        # toda ferramenta com dado do paciente confere identidade (servidor sem sessão)
        lista = await chamar(c, "listar_agendamentos", carteirinha=CART, nascimento="01/01/1990")
        assert not lista["ok"] and lista["consultas"] == []
        h = (await chamar(c, "buscar_horarios", especialidade="CARD"))["horarios"][0]
        errada = {"carteirinha": CART, "nascimento": "01/01/1990"}
        prop = await chamar(
            c, "propor_agendamento", **errada, cod_medico=h["cod_medico"], data_hora=h["data_hora"]
        )
        assert not prop["ok"] and prop["proposta_id"] is None


async def test_bloqueia_carteirinha_depois_de_varias_falhas(recursos):
    async with Client(criar_servidor(recursos)) as c:
        for _ in range(5):
            await chamar(c, "identificar_paciente", carteirinha=CART, nascimento="01/01/1990")
        certo = await chamar(c, "identificar_paciente", **ID)
        assert not certo["confirmado"] and "bloqueado" in certo["mensagem"]


async def test_propor_confirmar_duas_vezes_gera_um_agendamento(recursos, legado):
    async with Client(criar_servidor(recursos)) as c:
        h = (await chamar(c, "buscar_horarios", especialidade="cardiologia"))["horarios"][0]
        prop = await chamar(
            c, "propor_agendamento", **ID, cod_medico=h["cod_medico"], data_hora=h["data_hora"]
        )
        assert prop["ok"] and prop["proposta_id"].startswith("PR")
        assert await legado.listar_agendamentos(CART) == [], "propor não pode agendar"

        r1 = await chamar(c, "confirmar_agendamento", proposta_id=prop["proposta_id"])
        r2 = await chamar(c, "confirmar_agendamento", proposta_id=prop["proposta_id"])
        assert r1["ok"] and r1["numero"] and not r1["repetida"]
        assert r2["numero"] == r1["numero"] and r2["repetida"]
        assert [a.numero for a in await legado.listar_agendamentos(CART)] == [r1["numero"]]

        lista = await chamar(c, "listar_agendamentos", **ID)
        assert [x["numero"] for x in lista["consultas"]] == [r1["numero"]]


async def test_horario_inventado_e_proposta_inexistente_sao_recusados(recursos):
    async with Client(criar_servidor(recursos)) as c:
        amanha = (agora() + timedelta(days=1)).replace(hour=3, minute=17, second=0)
        prop = await chamar(
            c, "propor_agendamento", **ID, cod_medico="M002", data_hora=amanha.isoformat()
        )
        assert not prop["ok"] and "não está livre" in prop["mensagem"]
        conf = await chamar(c, "confirmar_agendamento", proposta_id="PR" + "0" * 30)
        assert not conf["ok"] and conf["numero"] is None


async def test_proposta_expira(recursos):
    async with Client(criar_servidor(recursos)) as c:
        h = (await chamar(c, "buscar_horarios", especialidade="CARD"))["horarios"][0]
        prop = await chamar(
            c, "propor_agendamento", **ID, cod_medico=h["cod_medico"], data_hora=h["data_hora"]
        )
    depois = Recursos(
        legado=recursos.legado,
        repositorio=recursos.repositorio,
        relogio=lambda: agora() + timedelta(minutes=16),
    )
    async with Client(criar_servidor(depois)) as c:
        conf = await chamar(c, "confirmar_agendamento", proposta_id=prop["proposta_id"])
        assert not conf["ok"] and "expirou" in conf["mensagem"]


async def test_cancelar_menos_de_24h_sem_ciencia_nao_cancela(recursos, legado):
    async with Client(criar_servidor(recursos)) as c:
        h = (await chamar(c, "buscar_horarios", especialidade="CARD"))["horarios"][0]
        prop = await chamar(
            c, "propor_agendamento", **ID, cod_medico=h["cod_medico"], data_hora=h["data_hora"]
        )
        numero = (await chamar(c, "confirmar_agendamento", proposta_id=prop["proposta_id"]))[
            "numero"
        ]

    # o relógio passa para 2h antes da consulta
    vespera = Recursos(
        legado=legado,
        repositorio=recursos.repositorio,
        relogio=lambda: datetime.fromisoformat(h["data_hora"]) - timedelta(hours=2),
    )
    async with Client(criar_servidor(vespera)) as c:
        aviso = await chamar(c, "cancelar_agendamento", **ID, numero=numero)
        assert aviso["precisa_ciencia"] and not aviso["cancelado"]
        assert [a.numero for a in await legado.listar_agendamentos(CART)] == [numero]

        outro = await chamar(c, "cancelar_agendamento", **ID, numero="AG9999999")
        assert not outro["ok"] and not outro["cancelado"]  # posse: só consulta do paciente

        feito = await chamar(c, "cancelar_agendamento", **ID, numero=numero, ciente_ocorrencia=True)
        assert feito["cancelado"]
        assert await legado.listar_agendamentos(CART) == []


async def test_consultar_manual_devolve_fontes_e_metricas(recursos):
    async with Client(criar_servidor(recursos)) as c:
        r = await chamar(c, "consultar_manual", pergunta="como funciona o reembolso")
        assert r["fontes"] == ["manual#5-reembolso#0"]
        m = await chamar(c, "metricas")
        assert "agendamentos" in m and "latencia_p95_ms" in m
