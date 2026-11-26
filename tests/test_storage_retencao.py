"""Retenção (LGPD), RLS, pool compartilhado e regra de produção da cifra do cofre."""

from datetime import timedelta

import asyncpg
import pytest

from app.config import get_settings
from app.contracts import Mensagem, Papel, TicketHumano
from app.relogio import agora
from app.storage import RepositorioMemoria, RepositorioPostgres, cripto
from app.storage.pool import pool_compartilhado
from legado_mock.store import StorePostgres
from tests.conftest import schema_temporario


@pytest.fixture(params=["memoria", "postgres"])
async def repo(request, postgres_disponivel):
    if request.param == "memoria":
        yield RepositorioMemoria(ttl_cofre_s=0)
        return
    if not postgres_disponivel:
        pytest.skip("Postgres indisponível")
    async with schema_temporario() as (dsn, schema):
        r = RepositorioPostgres(dsn, schema=schema, ttl_cofre_s=0)
        yield r
        await r.fechar()


async def test_aplicar_retencao(repo):
    velho = agora() - timedelta(days=40)
    for conversa, quando in [("antiga", velho), ("nova", agora())]:
        await repo.salvar_mensagem(
            Mensagem(conversa_id=conversa, papel=Papel.USUARIO, texto="oi", criado_em=quando)
        )
        await repo.salvar_ticket(
            TicketHumano(
                id=f"T-{conversa}",
                conversa_id=conversa,
                motivo="m",
                prioridade="baixa",
                resumo="r",
                criado_em=quando,
            )
        )
    await repo.salvar_cofre("nova", {"[CPF_1]": "123"})  # ttl 0: já vencido

    r = await repo.aplicar_retencao(dias_mensagens=30)
    assert r == {"cofre": 1, "mensagens": 1, "tickets": 1}
    assert await repo.historico("antiga") == []
    assert len(await repo.historico("nova")) == 1
    assert await repo.carregar_cofre("nova") == {}
    # idempotente
    assert await repo.aplicar_retencao(30) == {"cofre": 0, "mensagens": 0, "tickets": 0}


async def test_rls_ligado_em_todas_as_tabelas(postgres_disponivel):
    if not postgres_disponivel:
        pytest.skip("Postgres indisponível")
    async with schema_temporario() as (dsn, schema):
        conn = await asyncpg.connect(dsn)
        try:
            linhas = await conn.fetch(
                "SELECT relname, relrowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = $1 AND c.relkind = 'r'",
                schema,
            )
        finally:
            await conn.close()
    tabelas = {r["relname"]: r["relrowsecurity"] for r in linhas}
    assert {"mensagens", "eventos", "tickets", "cofre_pii", "legado_agendamentos"} <= set(tabelas)
    assert all(tabelas.values()), tabelas


def test_rls_no_002_rag():
    from scripts.migrar import DB_DIR

    sql = (DB_DIR / "002_rag.sql").read_text(encoding="utf-8")
    assert "ALTER TABLE rag_chunks ENABLE ROW LEVEL SECURITY" in sql


def test_pool_compartilhado_por_dsn():
    a = pool_compartilhado("postgresql://x/y")
    assert pool_compartilhado("postgresql://x/y") is a
    assert pool_compartilhado("postgresql://x/y", schema="s") is not a
    repo = RepositorioPostgres("postgresql://x/y")
    store = StorePostgres("postgresql://x/y")
    assert repo._pool is a and store._pool is a
    assert a.max_size <= 3


async def test_pool_compartilhado_sobrevive_a_fechar(postgres_disponivel):
    if not postgres_disponivel:
        pytest.skip("Postgres indisponível")
    async with schema_temporario() as (dsn, schema):
        repo = RepositorioPostgres(dsn, schema=schema)
        store = StorePostgres(dsn, schema=schema)
        assert await repo.contar_msgs() == 0
        await store.fechar()  # fecha o pool compartilhado...
        assert await repo.contar_msgs() == 0  # ...e ele é recriado sob demanda
        await repo.fechar()


@pytest.mark.parametrize(
    "env",
    [{"VERCEL_ENV": "production"}, {"AMBIENTE": "producao"}, {"AMBIENTE": "production"}],
)
def test_cripto_exige_chave_em_producao(monkeypatch, env):
    monkeypatch.delenv("PII_CHAVE", raising=False)
    monkeypatch.delenv("AMBIENTE", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    cripto.fernet.cache_clear()
    try:
        if get_settings().pii_chave:
            pytest.skip("PII_CHAVE definida no .env")
        with pytest.raises(RuntimeError, match="PII_CHAVE"):
            cripto.fernet()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
        cripto.fernet.cache_clear()


def test_cripto_preview_da_vercel_usa_fallback(monkeypatch):
    monkeypatch.delenv("PII_CHAVE", raising=False)
    monkeypatch.delenv("AMBIENTE", raising=False)
    monkeypatch.setenv("VERCEL_ENV", "preview")
    get_settings.cache_clear()
    cripto.fernet.cache_clear()
    try:
        if get_settings().pii_chave or get_settings().ambiente.lower() != "dev":
            pytest.skip(".env define chave/ambiente")
        assert cripto.decifrar(cripto.cifrar("x")) == "x"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
        cripto.fernet.cache_clear()
