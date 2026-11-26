"""Fluxo de agendamento multi-turno com o `RepositorioPostgres` (e o legado em Postgres)
RECRIADOS a cada mensagem, com o pool fechado entre elas: prova que nada do atendimento
depende de memória do processo (serverless / Vercel). Pula sem Postgres.

Banco: `ATENDE_TEST_DSN` (padrão: banco do agente ATENDIMENTO), num schema temporário.
"""

from __future__ import annotations

import json
import os
import re
import uuid

import asyncpg
import httpx
import pytest

from app.adapters.legado import LegadoClient
from app.atendimento import CHAVE_ESTADO
from app.contracts import TipoEvento
from app.storage.postgres import RepositorioPostgres
from legado_mock.server import Config, carregar_estado, criar_app
from legado_mock.store import StorePostgres
from scripts.migrar import aplicar
from tests.test_atendimento import (
    CARTEIRINHA,
    CPF,
    NASCIMENTO,
    ROTEADOR,
    novo_servico,
    roteiro_com_cancelamento,
)
from tests.test_atendimento_fakes import LLMRoteirizado

DSN = os.getenv("ATENDE_TEST_DSN", "postgresql://atende:atende@localhost:5432/atende_atend")


@pytest.fixture
async def schema():
    try:
        conn = await asyncpg.connect(DSN, timeout=3)
    except (OSError, asyncpg.PostgresError, TimeoutError):
        pytest.skip(f"Postgres indisponível em {DSN}")
    await conn.close()
    nome = f"teste_atend_{uuid.uuid4().hex[:10]}"
    await aplicar(DSN, ["001", "003"], schema=nome)
    try:
        yield nome
    finally:
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{nome}" CASCADE')
        finally:
            await conn.close()


async def test_agendamento_multiturno_com_postgres_recriado_a_cada_mensagem(schema):
    llm = LLMRoteirizado(roteador=ROTEADOR, agendamento=roteiro_com_cancelamento)
    conversa = "c-pg-multiturno"
    respostas = []

    async def mensagem(texto: str):
        """Uma "invocação serverless": repositório, legado e serviço novos; tudo fechado no fim."""
        repo = RepositorioPostgres(DSN, schema=schema)
        store = StorePostgres(DSN, schema=schema)
        app_legado = criar_app(Config(0, 0, 0, 0), carregar_estado(store=store))
        legado = LegadoClient(
            http=httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_legado), base_url="http://legado"
            ),
            backoff_base=0.0,
        )
        try:
            r = await novo_servico(repo, legado, llm).responder(conversa, texto, visitante="v-pg")
            respostas.append(r)
            return r
        finally:
            await legado.aclose()
            await store.fechar()
            await repo.fechar()

    await mensagem("Quero marcar uma consulta de cardiologia")
    r = await mensagem(f"Minha carteirinha é vs 410727955, CPF {CPF}, nasci em {NASCIMENTO}")
    assert r.tools_chamadas == ["consultar_beneficiario", "buscar_horarios", "propor_agendamento"]
    r = await mensagem("sim")
    numero_1 = re.search(r"AG\d{7}", r.texto).group(0)
    r = await mensagem("sim, confirmo")  # idempotente: mesmo número
    assert re.search(r"AG\d{7}", r.texto).group(0) == numero_1
    r = await mensagem(f"quero cancelar a consulta {numero_1}")
    assert "cancelada" in r.texto
    await mensagem("quero marcar de novo o mesmo horário")
    r = await mensagem("sim")
    numero_2 = re.search(r"AG\d{7}", r.texto).group(0)
    assert numero_2 != numero_1

    # o roteador só rodou nas mensagens com pedido novo (3), nunca nas respostas curtas
    assert llm.chamadas["roteador"] == 3
    visto = llm.tudo_visto()
    for dado in ("410727955", CPF, NASCIMENTO):
        assert dado not in visto

    # tudo que importa ficou no banco
    repo = RepositorioPostgres(DSN, schema=schema)
    try:
        historico = await repo.historico(conversa, limite=100)
        assert len(historico) == 2 * len(respostas)
        assert all("410727955" not in m.texto and NASCIMENTO not in m.texto for m in historico)
        cofre = await repo.carregar_cofre(conversa)
        assert cofre["[CART_1]"] == CARTEIRINHA and cofre["[DATA_1]"] == NASCIMENTO
        estado = json.loads(cofre[CHAVE_ESTADO])
        assert estado["agendamentos_criados"] == [numero_2]
        assert estado["ciclo_agendamento"] == 1
        assert await repo.contar_msgs(visitante="v-pg") == len(respostas)
    finally:
        await repo.fechar()

    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute(f'SET search_path TO "{schema}"')
        tipos = [
            r["tipo"]
            for r in await conn.fetch("SELECT tipo FROM eventos WHERE conversa_id = $1", conversa)
        ]
        ativos = await conn.fetchval("SELECT count(*) FROM legado_agendamentos WHERE st = 'M'")
    finally:
        await conn.close()
    assert tipos.count(TipoEvento.AGENDAMENTO_CRIADO.value) == 2
    assert tipos.count(TipoEvento.AGENDAMENTO_CANCELADO.value) == 1
    assert tipos.count(TipoEvento.INTENCAO_DETECTADA.value) == 3
    assert ativos == 1
