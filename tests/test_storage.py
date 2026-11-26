"""A MESMA suíte roda contra RepositorioMemoria e RepositorioPostgres (pulado sem Postgres)."""

import asyncio
from datetime import timedelta

import asyncpg
import pytest

from app.contracts import (
    Evento,
    Mensagem,
    Metricas,
    Papel,
    Repositorio,
    TicketHumano,
    TipoEvento,
)
from app.relogio import FUSO, agora
from app.storage import RepositorioMemoria, RepositorioPostgres, get_repositorio
from app.storage.base import percentil
from app.storage.cripto import decifrar
from tests.conftest import schema_temporario


@pytest.fixture(params=["memoria", "postgres"])
async def repo(request, postgres_disponivel):
    if request.param == "memoria":
        yield RepositorioMemoria()
        return
    if not postgres_disponivel:
        pytest.skip("Postgres indisponível")
    async with schema_temporario() as (dsn, schema):
        r = RepositorioPostgres(dsn, schema=schema)
        yield r
        await r.fechar()


def ev(conversa: str, tipo_evento: TipoEvento, **dados) -> Evento:
    return Evento(conversa_id=conversa, tipo=tipo_evento, dados=dados)


async def test_implementa_protocolo(repo):
    assert isinstance(repo, RepositorioMemoria | RepositorioPostgres)
    r: Repositorio = repo  # checagem estática do Protocol
    assert r is repo


async def test_historico_ordem_e_limite(repo):
    base = agora() - timedelta(minutes=10)
    for i in range(5):
        await repo.salvar_mensagem(
            Mensagem(
                conversa_id="c1",
                papel=Papel.USUARIO if i % 2 == 0 else Papel.ASSISTENTE,
                texto=f"msg {i} [CPF_1]",
                criado_em=base + timedelta(seconds=i),
            )
        )
    await repo.salvar_mensagem(Mensagem(conversa_id="outra", papel=Papel.USUARIO, texto="x"))

    tudo = await repo.historico("c1")
    assert [m.texto for m in tudo] == [f"msg {i} [CPF_1]" for i in range(5)]
    assert tudo[1].papel == Papel.ASSISTENTE
    ultimas = await repo.historico("c1", limite=2)
    assert [m.texto for m in ultimas] == ["msg 3 [CPF_1]", "msg 4 [CPF_1]"]
    assert await repo.historico("nao-existe") == []
    assert await repo.historico("c1", limite=0) == []


async def test_ticket(repo):
    t = TicketHumano(id="T1", conversa_id="c1", motivo="pediu", prioridade="alta", resumo="r")
    await repo.salvar_ticket(t)
    await repo.salvar_ticket(t.model_copy(update={"resumo": "r2"}))  # upsert, sem erro


async def test_cofre_mescla_e_isola_conversas(repo):
    assert await repo.carregar_cofre("c1") == {}
    await repo.salvar_cofre("c1", {"[CPF_1]": "123.456.789-09"})
    await repo.salvar_cofre("c1", {"[CART_1]": "VS-123456789", "[CPF_1]": "123.456.789-09"})
    await repo.salvar_cofre("c2", {"[CPF_1]": "987.654.321-00"})
    await repo.salvar_cofre("c3", {})
    assert await repo.carregar_cofre("c1") == {
        "[CPF_1]": "123.456.789-09",
        "[CART_1]": "VS-123456789",
    }
    assert await repo.carregar_cofre("c2") == {"[CPF_1]": "987.654.321-00"}


async def test_cofre_expira(repo):
    repo.ttl_cofre_s = 0.2
    await repo.salvar_cofre("c1", {"[TEL_1]": "11987654321"})
    assert await repo.carregar_cofre("c1") == {"[TEL_1]": "11987654321"}
    await asyncio.sleep(0.3)
    assert await repo.carregar_cofre("c1") == {}
    assert await repo.limpar_cofre_expirado() == 1
    assert await repo.limpar_cofre_expirado() == 0


async def test_metricas_vazias(repo):
    assert await repo.metricas() == Metricas()


async def test_metricas(repo):
    # conversa A: agendou, sem humano; conversa B: handoff; conversa C: guardrail + erro legado
    eventos = [
        ev("A", TipoEvento.CONVERSA_INICIADA),
        ev("A", TipoEvento.MENSAGEM_RECEBIDA, visitante="v1"),
        ev("A", TipoEvento.INTENCAO_DETECTADA, intencao="agendar"),
        ev("A", TipoEvento.AGENDAMENTO_CRIADO),
        ev(
            "A",
            TipoEvento.RESPOSTA_ENVIADA,
            latencia_ms=100,
            custo_usd=0.01,
            legado_chamadas=3,
            legado_retries=1,
        ),
        ev("B", TipoEvento.MENSAGEM_RECEBIDA, visitante="v2"),
        ev("B", TipoEvento.INTENCAO_DETECTADA, intencao="falar_com_humano"),
        ev("B", TipoEvento.HANDOFF, motivo="pediu"),
        ev("B", TipoEvento.HANDOFF, motivo="de novo"),
        ev("B", TipoEvento.RESPOSTA_ENVIADA, latencia_ms=300, custo_usd=0.03),
        ev("C", TipoEvento.MENSAGEM_RECEBIDA, visitante="v1"),
        ev("C", TipoEvento.INTENCAO_DETECTADA, intencao="agendar"),
        ev("C", TipoEvento.GUARDRAIL_ACIONADO, tipo="prompt_injection"),
        ev("C", TipoEvento.ERRO_LEGADO, erro="indisponivel"),
        ev(
            "C", TipoEvento.RESPOSTA_ENVIADA, latencia_ms=200.5, legado_chamadas=2, legado_retries=2
        ),
        ev("C", TipoEvento.RESPOSTA_ENVIADA, latencia_ms="lixo", custo_usd=None),  # ignorado
        ev("C", TipoEvento.INTENCAO_DETECTADA),  # sem intencao: ignorado
    ]
    for e in eventos:
        await repo.registrar_evento(e)

    m = await repo.metricas()
    assert m.conversas == 3
    assert m.mensagens == 3
    assert m.handoffs == 2
    assert m.resolvidas_sem_humano_pct == pytest.approx(200 / 3)
    assert m.agendamentos == 1
    assert m.guardrails_acionados == 1
    assert m.latencia_media_ms == pytest.approx((100 + 300 + 200.5) / 3)
    assert m.latencia_p95_ms == pytest.approx(percentil([100, 200.5, 300], 0.95))
    assert m.latencia_p95_ms == pytest.approx(290.05)
    assert m.custo_medio_usd == pytest.approx(0.02)
    assert m.legado_chamadas == 5
    assert m.legado_retries == 3
    assert m.legado_falhas_para_usuario == 1
    assert m.intencoes == {"agendar": 2, "falar_com_humano": 1}


async def test_contar_msgs(repo):
    agora_ = agora()
    antigo = agora_ - timedelta(days=2)
    for visitante, quando in [("v1", antigo), ("v1", agora_), ("v1", agora_), ("v2", agora_)]:
        await repo.registrar_evento(
            Evento(
                conversa_id="c",
                tipo=TipoEvento.MENSAGEM_RECEBIDA,
                dados={"visitante": visitante},
                criado_em=quando,
            )
        )
    await repo.registrar_evento(ev("c", TipoEvento.RESPOSTA_ENVIADA, visitante="v1"))

    assert await repo.contar_msgs() == 4
    assert await repo.contar_msgs(visitante="v1") == 3
    assert await repo.contar_msgs(visitante="v1", desde=agora_ - timedelta(hours=1)) == 2
    assert await repo.contar_msgs(desde=agora_ - timedelta(hours=1)) == 3
    # datetime com fuso também funciona
    assert await repo.contar_msgs(desde=(agora_ - timedelta(hours=1)).replace(tzinfo=FUSO)) == 3
    assert await repo.contar_msgs(visitante="ninguem") == 0


async def test_cofre_postgres_guarda_cifrado(schema_pg):
    dsn, schema = schema_pg
    repo = RepositorioPostgres(dsn, schema=schema)
    await repo.salvar_cofre("c1", {"[CPF_1]": "123.456.789-09"})
    conn = await asyncpg.connect(dsn, server_settings={"search_path": schema})
    try:
        bruto = await conn.fetchval("SELECT valor_cifrado FROM cofre_pii")
    finally:
        await conn.close()
    assert b"123.456.789-09" not in bytes(bruto)
    assert decifrar(bruto) == "123.456.789-09"
    await repo.fechar()


def test_get_repositorio_por_settings(monkeypatch):
    from app.config import get_settings

    for valor, classe in [("memoria", RepositorioMemoria), ("postgres", RepositorioPostgres)]:
        monkeypatch.setenv("STORAGE", valor)
        get_settings.cache_clear()
        get_repositorio.cache_clear()
        assert isinstance(get_repositorio(), classe)
    monkeypatch.setenv("STORAGE", "nuvem")
    get_settings.cache_clear()
    get_repositorio.cache_clear()
    with pytest.raises(ValueError):
        get_repositorio()
    monkeypatch.undo()
    get_settings.cache_clear()
    get_repositorio.cache_clear()


def test_percentil():
    assert percentil([], 0.95) == 0.0
    assert percentil([7], 0.95) == 7
    assert percentil([1, 2, 3, 4], 0.5) == 2.5
