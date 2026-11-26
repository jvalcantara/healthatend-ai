"""Teste de integração com Postgres + pgvector (pulado se o banco não estiver acessível)."""

from __future__ import annotations

import os

import pytest

from app.context.chunking import secao_do_id
from app.context.embeddings import HashEmbedder
from app.context.rag import RetrieverPgvector

asyncpg = pytest.importorskip("asyncpg")

DSN = os.environ.get("CTX_DATABASE_URL", "postgresql://atende:atende@localhost:5432/atende_ctx")


@pytest.fixture
async def dsn() -> str:
    try:
        con = await asyncpg.connect(DSN, timeout=2)
    except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
        pytest.skip(f"Postgres indisponível: {exc}")
    try:
        sql = "SELECT count(*) FROM pg_available_extensions WHERE name = 'vector'"
        if not await con.fetchval(sql):
            pytest.skip("pgvector não disponível")
    finally:
        await con.close()
    return DSN


async def test_ingere_idempotente_e_busca_hibrida(dsn):
    from scripts.ingerir_manual import ingerir

    emb = HashEmbedder()
    primeira = await ingerir(dsn, emb)
    assert primeira["total"] >= 15
    segunda = await ingerir(dsn, emb)
    assert segunda["inseridos_ou_atualizados"] == 0 and segunda["inalterados"] == primeira["total"]

    r = RetrieverPgvector(dsn, emb)
    try:
        for modo in ("hibrido", "vetorial", "lexical"):
            pergunta = "qual a carência para exames de alta complexidade?"
            trechos = await r.buscar(pergunta, 4, modo=modo)
            assert trechos, modo
            assert secao_do_id(trechos[0].id) == "3", (modo, [t.id for t in trechos])
        trechos = await r.buscar("como pedir reembolso de consulta fora da rede", 4)
        assert secao_do_id(trechos[0].id) == "7"
        assert trechos[0].secao == "7. Reembolso"
        assert await r.buscar("e o a", 4) is not None  # consulta só com stopwords não quebra
    finally:
        await r.fechar()
