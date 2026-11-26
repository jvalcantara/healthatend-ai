"""Legado fechado: sem docs, token opcional, cliente in-process, 4xx e medição por tarefa."""

import asyncio
from datetime import date, datetime

import httpx
import pytest
from fastapi import FastAPI

from app.adapters.legado import BeneficiarioNaoEncontrado, LegadoClient, LegadoIndisponivel
from app.config import Settings
from app.legado_local import criar_cliente_legado, usa_legado_remoto
from app.models import Especialidade
from app.relogio import congelar, hoje
from legado_mock.server import Config, carregar_estado, criar_app
from legado_mock.store import StoreMemoria

SEM_CAOS = Config(latencia_min=0, latencia_max=0, taxa_erro=0)
BENEF_OK = (
    b'<?xml version="1.0" encoding="ISO-8859-1"?><SISAG><RET COD="04" MSG="NAO LOC"/></SISAG>'
)


def _app():
    return criar_app(SEM_CAOS, carregar_estado(store=StoreMemoria()))


def _http(app, base="http://legado"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base)


async def test_sem_docs_nem_openapi():
    async with _http(_app()) as c:
        for rota in ("/docs", "/redoc", "/openapi.json"):
            assert (await c.get(rota)).status_code == 404


async def test_token_exigido_quando_definido(monkeypatch, paciente_ativo):
    monkeypatch.setenv("LEGADO_TOKEN", "segredo-123")
    principal = FastAPI()
    principal.mount("/legado", _app())
    url = "/legado/cgi-bin/sisag/benef.xml"
    params = {"NR_CART": paciente_ativo["carteirinha"]}
    async with _http(principal, "http://api") as c:
        assert (await c.get(url, params=params)).status_code == 401
        r = await c.get(url, params=params, headers={"X-Legado-Token": "errado"})
        assert r.status_code == 401
        r = await c.get(url, params=params, headers={"X-Legado-Token": "segredo-123"})
        assert r.status_code == 200 and b"<BENEF>" in r.content
        assert (await c.get("/legado/status")).status_code == 200  # healthcheck livre
        r = await c.post("/legado/cgi-bin/sisag/desmarcar", data={"NR_AGEND": "AG0007001"})
        assert r.status_code == 401


async def test_sem_token_definido_libera(monkeypatch, paciente_ativo):
    monkeypatch.delenv("LEGADO_TOKEN", raising=False)
    async with _http(_app()) as c:
        r = await c.get("/cgi-bin/sisag/benef.xml", params={"NR_CART": "VS-000000000"})
        assert r.status_code == 200


def test_usa_legado_remoto_so_quando_explicito():
    assert not usa_legado_remoto(Settings(_env_file=None))
    assert not usa_legado_remoto(Settings(_env_file=None, legado_url="http://localhost:8090"))
    assert not usa_legado_remoto(
        Settings(_env_file=None, legado_url="https://demo.vercel.app/legado/")
    )
    assert usa_legado_remoto(Settings(_env_file=None, legado_url="http://legado:8090"))


async def test_cliente_local_in_process_com_token(monkeypatch, paciente_ativo):
    monkeypatch.setenv("LEGADO_TOKEN", "tok")
    import legado_mock.server as srv

    monkeypatch.setattr(srv.app.state, "config", SEM_CAOS)
    cliente = criar_cliente_legado(Settings(_env_file=None), backoff_base=0.0)
    try:
        assert isinstance(cliente._http._transport, httpx.ASGITransport)  # sem rede
        b = await cliente.consultar_beneficiario(paciente_ativo["carteirinha"])
        assert b.carteirinha == paciente_ativo["carteirinha"]
    finally:
        await cliente.aclose()


def test_cliente_remoto_no_docker(monkeypatch):
    monkeypatch.setenv("LEGADO_TOKEN", "tok")
    cliente = criar_cliente_legado(Settings(_env_file=None, legado_url="http://legado:8090"))
    assert str(cliente._http.base_url).startswith("http://legado:8090")
    assert cliente._headers == {"X-Legado-Token": "tok"}


@pytest.mark.parametrize("status", [401, 403, 404, 422])
async def test_4xx_vira_indisponivel_sem_retry(status):
    n = {"chamadas": 0}

    def handler(request):
        n["chamadas"] += 1
        return httpx.Response(status, text="nao")

    cliente = LegadoClient(
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x"),
        backoff_base=0.0,
        tentativas=3,
    )
    with cliente.medir() as m, pytest.raises(LegadoIndisponivel) as e:
        await cliente.consultar_beneficiario("VS-1")
    assert n["chamadas"] == 1  # não retenta
    assert cliente.stats == {"chamadas": 1, "retries": 0, "falhas_definitivas": 1}
    assert m.como_dict() == {"chamadas": 1, "retries": 0, "falhas_definitivas": 1}
    if status in (401, 403, 404):
        assert "configuração" in str(e.value)


async def test_medir_isola_tarefas_concorrentes():
    falhou: set[str] = set()

    async def handler(request):
        cart = request.url.params["NR_CART"]
        await asyncio.sleep(0.01)
        if cart == "B" and cart not in falhou:  # B falha 1x (1 retry)
            falhou.add(cart)
            return httpx.Response(503)
        return httpx.Response(200, content=BENEF_OK)

    cliente = LegadoClient(
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x"),
        backoff_base=0.0,
    )

    async def conversa(cart: str, n: int):
        with cliente.medir() as m:
            for _ in range(n):
                with pytest.raises(BeneficiarioNaoEncontrado):
                    await cliente.consultar_beneficiario(cart)
                await asyncio.sleep(0)
        return m

    ma, mb, mc = await asyncio.gather(conversa("A", 3), conversa("B", 1), conversa("C", 2))
    assert (ma.chamadas, ma.retries) == (3, 0)
    assert (mb.chamadas, mb.retries) == (1, 1)
    assert (mc.chamadas, mc.retries) == (2, 0)
    assert cliente.stats["chamadas"] == 6 and cliente.stats["retries"] == 1
    with cliente.medir() as fora:
        pass
    assert fora.chamadas == 0


async def test_timeout_vale_no_transporte_asgi():
    """O ASGITransport ignora timeout do httpx; o adapter corta no asyncio."""
    app = criar_app(
        Config(latencia_min=0, latencia_max=0, taxa_erro=1.0, travamento_s=5),
        carregar_estado(store=StoreMemoria()),
    )
    cliente = LegadoClient(http=_http(app), timeout=0.05, tentativas=2, backoff_base=0.0)
    import random

    estado = random.getstate()
    random.seed(3)  # qualquer tipo de falha serve: todas são transitórias
    try:
        with pytest.raises(LegadoIndisponivel):
            await asyncio.wait_for(cliente.consultar_beneficiario("VS-1"), 2)
    finally:
        random.setstate(estado)
    assert cliente.stats["retries"] == 1


def test_caos_padrao_seguro(monkeypatch):
    for v in ("LEGADO_TAXA_ERRO", "LEGADO_TRAVAMENTO_S"):
        monkeypatch.delenv(v, raising=False)
    cfg = Config()
    assert cfg.taxa_erro == 0.05 and cfg.travamento_s == 4.0
    monkeypatch.setenv("LEGADO_TAXA_ERRO", "0.2")
    assert Config().taxa_erro == 0.2  # lido na criação, não no import


async def test_hoje_do_legado_nao_congela_no_import():
    estado = carregar_estado(store=StoreMemoria())
    assert estado.hoje == hoje()
    with congelar(datetime(2030, 1, 2, 10, 0)):
        assert estado.hoje == date(2030, 1, 2)
    assert carregar_estado(hoje=date(2026, 1, 1), store=StoreMemoria()).hoje == date(2026, 1, 1)


async def test_agenda_usa_relogio_de_sao_paulo():
    app = _app()
    async with _http(app) as c:
        cliente = LegadoClient(http=c, backoff_base=0.0)
        with congelar(datetime(2030, 1, 7, 23, 0)):
            hs = await cliente.buscar_horarios(Especialidade.CLIN, date(2030, 1, 7), dias=2)
        assert hs and all(h.data_hora > datetime(2030, 1, 7, 23, 0) for h in hs)
