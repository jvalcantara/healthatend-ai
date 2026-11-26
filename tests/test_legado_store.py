"""Estado do legado plugável (memória e Postgres) e garantias sob concorrência."""

import asyncio
import random
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.adapters.legado import LegadoClient
from app.models import Especialidade
from app.relogio import agora, hoje
from legado_mock.server import Config, carregar_estado, criar_app
from legado_mock.store import StoreMemoria, StorePostgres, criar_store

SEM_CAOS = Config(latencia_min=0, latencia_max=0, taxa_erro=0)


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://legado")


async def _um_horario(store, esp=Especialidade.ORTO):
    app = criar_app(SEM_CAOS, carregar_estado(store=store))
    cliente = LegadoClient(http=_http(app), backoff_base=0.0)
    h = (await cliente.buscar_horarios(esp, agora().date() + timedelta(days=1), 14))[0]
    await cliente.aclose()
    return app, h


async def test_mesmo_protocolo_concorrente_nao_duplica(store_legado, paciente_ativo):
    app, h = await _um_horario(store_legado)
    form = {
        "NR_CART": paciente_ativo["carteirinha"],
        "CD_MED": h.cod_medico,
        "DT_HR": f"{h.data_hora:%Y%m%d%H%M}",
        "NR_PROT_CLI": "PROT-CONCORRENTE-1",
    }
    async with _http(app) as http:
        resps = await asyncio.gather(
            *(http.post("/cgi-bin/sisag/marcar", data=form) for _ in range(10))
        )
    numeros = {r.content.split(b"<NR_AGEND>")[1].split(b"<")[0] for r in resps}
    assert all(r.status_code == 200 for r in resps)
    assert len(numeros) == 1
    assert len(await store_legado.ativos_do_benef(paciente_ativo["carteirinha"])) == 1


async def test_mesmo_horario_dois_pacientes_concorrentes(store_legado, pacientes):
    ativos = [p for p in pacientes if p["situacao"] == "ATIVO"][:6]
    _, h = await _um_horario(store_legado, Especialidade.CLIN)
    resultados = await asyncio.gather(
        *(
            store_legado.marcar(
                nr_cart=p["carteirinha"],
                cd_med=h.cod_medico,
                dt_hr=h.data_hora,
                prot=f"P-{i}",
                cods_mesma_espec=[h.cod_medico],
                agora=agora(),
            )
            for i, p in enumerate(ativos)
        )
    )
    assert sorted(r.cod for r in resultados) == ["00"] + ["10"] * (len(ativos) - 1)


async def test_limite_por_especialidade(store_legado, paciente_ativo):
    cart = paciente_ativo["carteirinha"]
    base = agora().replace(second=0, microsecond=0) + timedelta(days=3)
    cods = ["M1", "M2"]
    r = [
        await store_legado.marcar(
            nr_cart=cart,
            cd_med=cods[i % 2],
            dt_hr=base + timedelta(hours=i),
            prot="",
            cods_mesma_espec=cods,
            agora=agora(),
        )
        for i in range(3)
    ]
    assert [x.cod for x in r] == ["00", "00", "12"]
    assert r[0].nr != r[1].nr and r[0].nr.startswith("AG")


async def test_cancelar_devolve_estado_anterior(store_legado, paciente_ativo):
    dt = agora().replace(second=0, microsecond=0) + timedelta(days=2)
    r = await store_legado.marcar(
        nr_cart=paciente_ativo["carteirinha"],
        cd_med="M1",
        dt_hr=dt,
        prot="X",
        cods_mesma_espec=["M1"],
        agora=agora(),
    )
    antes = await store_legado.cancelar(r.nr)
    assert antes["ST"] == "M" and antes["DT_HR"] == dt
    assert (await store_legado.cancelar(r.nr))["ST"] == "C"  # idempotente
    assert await store_legado.cancelar("AG9999999") is None
    assert await store_legado.ativos_do_benef(paciente_ativo["carteirinha"]) == []
    # horário liberado pode ser marcado de novo (UNIQUE parcial só vale para st='M')
    r2 = await store_legado.marcar(
        nr_cart=paciente_ativo["carteirinha"],
        cd_med="M1",
        dt_hr=dt,
        prot="Y",
        cods_mesma_espec=["M1"],
        agora=agora(),
    )
    assert r2.cod == "00"
    # protocolo de agendamento CANCELADO não é mais "já processado"
    assert await store_legado.por_protocolo("X") is None
    assert await store_legado.por_protocolo("Y") == r2.nr


async def test_remarcar_mesmo_protocolo_apos_cancelar(store_legado, paciente_ativo):
    """agendar -> cancelar -> agendar de novo com o MESMO protocolo = número NOVO e ativo."""
    app = criar_app(SEM_CAOS, carregar_estado(store=store_legado))
    cliente = LegadoClient(http=_http(app), backoff_base=0.0)
    h = (await cliente.buscar_horarios(Especialidade.CLIN, hoje() + timedelta(days=2), 14))[0]
    cart = paciente_ativo["carteirinha"]
    a = await cliente.agendar(cart, h.cod_medico, h.data_hora, protocolo="P-REMARCA")
    # repetir com o agendamento ATIVO é idempotente: mesmo número
    assert (
        await cliente.agendar(cart, h.cod_medico, h.data_hora, protocolo="P-REMARCA")
    ).numero == a.numero
    await cliente.cancelar(a.numero)
    b = await cliente.agendar(cart, h.cod_medico, h.data_hora, protocolo="P-REMARCA")
    assert b.numero != a.numero
    assert [x.numero for x in await cliente.listar_agendamentos(cart)] == [b.numero]
    # e de novo idempotente sobre o novo ativo
    assert (
        await cliente.agendar(cart, h.cod_medico, h.data_hora, protocolo="P-REMARCA")
    ).numero == b.numero
    await cliente.aclose()


async def test_grava_antes_de_falhar_e_retry_recupera(store_legado, paciente_ativo, monkeypatch):
    app, h = await _um_horario(store_legado)
    app.state.config = Config(latencia_min=0, latencia_max=0, taxa_erro=1.0)
    form = {
        "NR_CART": paciente_ativo["carteirinha"],
        "CD_MED": h.cod_medico,
        "DT_HR": f"{h.data_hora:%Y%m%d%H%M}",
        "NR_PROT_CLI": "PROT-502",
    }
    async with _http(app) as http:
        monkeypatch.setattr(random, "random", lambda: 0.0)  # efetiva e devolve 502
        r1 = await http.post("/cgi-bin/sisag/marcar", data=form)
        assert r1.status_code == 502
        monkeypatch.undo()
        r2 = await http.post("/cgi-bin/sisag/marcar", data=form)
    assert r2.status_code == 200
    assert b"PROTOCOLO JA PROCESSADO" in r2.content
    assert len(await store_legado.ativos_do_benef(paciente_ativo["carteirinha"])) == 1


async def test_montado_em_subcaminho(store_legado, paciente_ativo):
    """O WEB monta o legado em /legado dentro da app principal."""
    principal = FastAPI()
    principal.mount("/legado", criar_app(SEM_CAOS, carregar_estado(store=store_legado)))
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=principal), base_url="http://api/legado"
    )
    cliente = LegadoClient(http=http, backoff_base=0.0)
    b = await cliente.consultar_beneficiario(paciente_ativo["carteirinha"])
    assert b.carteirinha == paciente_ativo["carteirinha"]
    await cliente.aclose()


async def test_estado_persiste_entre_instancias_postgres(schema_pg, paciente_ativo):
    """Serverless: cada requisição pode cair numa instância nova; o estado fica no banco."""
    dsn, schema = schema_pg
    s1 = StorePostgres(dsn, schema=schema)
    _, h = await _um_horario(s1)
    r = await s1.marcar(
        nr_cart=paciente_ativo["carteirinha"],
        cd_med=h.cod_medico,
        dt_hr=h.data_hora,
        prot="PERSISTE",
        cods_mesma_espec=[h.cod_medico],
        agora=agora(),
    )
    await s1.fechar()
    s2 = StorePostgres(dsn, schema=schema)
    assert await s2.por_protocolo("PERSISTE") == r.nr
    assert [a["NR_AGEND"] for a in await s2.ativos_do_benef(paciente_ativo["carteirinha"])] == [
        r.nr
    ]
    await s2.fechar()


def test_criar_store_por_env(monkeypatch):
    monkeypatch.setenv("LEGADO_STORAGE", "memoria")
    assert isinstance(criar_store(), StoreMemoria)
    monkeypatch.setenv("LEGADO_STORAGE", "postgres")
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:y@localhost:1/z")
    s = criar_store()
    assert isinstance(s, StorePostgres)  # nada conecta até a 1ª query
    with pytest.raises(ValueError):
        criar_store("redis")
