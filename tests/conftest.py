import asyncio
import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

import asyncpg
import httpx
import pytest

from app.adapters.legado import LegadoClient
from app.relogio import hoje
from legado_mock.server import Config, carregar_estado, criar_app
from legado_mock.store import StoreMemoria, StorePostgres
from scripts.migrar import aplicar

DATA = Path(__file__).resolve().parent.parent / "data"

# Banco do agente INFRA por padrão; sobrescreva com TEST_DATABASE_URL.
TEST_DSN = os.getenv("TEST_DATABASE_URL", "postgresql://atende:atende@localhost:5432/atende_infra")


# ------------------------------------------------------------------ Postgres de teste
@pytest.fixture(scope="session")
def postgres_disponivel() -> bool:
    async def _ping() -> bool:
        try:
            conn = await asyncpg.connect(TEST_DSN, timeout=3)
        except (OSError, asyncpg.PostgresError, TimeoutError):
            return False
        await conn.close()
        return True

    # roda num thread próprio: pode ser chamada de dentro de um event loop já ativo
    with ThreadPoolExecutor(1) as ex:
        return ex.submit(asyncio.run, _ping()).result()


@asynccontextmanager
async def schema_temporario():
    """Schema novo e migrado (001 + 003), removido no fim.

    Isola testes que rodam em paralelo (vários agentes / processos) no mesmo banco.
    """
    schema = f"teste_{uuid.uuid4().hex[:12]}"
    await aplicar(TEST_DSN, ["001", "003"], schema=schema)
    try:
        yield TEST_DSN, schema
    finally:
        conn = await asyncpg.connect(TEST_DSN)
        try:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            await conn.close()


@pytest.fixture
async def schema_pg(postgres_disponivel):
    if not postgres_disponivel:
        pytest.skip(f"Postgres indisponível em {TEST_DSN}")
    async with schema_temporario() as par:
        yield par


# ------------------------------------------------------------------ legado
@pytest.fixture(params=["memoria", "postgres"])
async def store_legado(request, postgres_disponivel):
    """Store do legado: a suíte do legado roda contra memória E Postgres."""
    if request.param == "memoria":
        yield StoreMemoria()
        return
    if not postgres_disponivel:
        pytest.skip(f"Postgres indisponível em {TEST_DSN}")
    async with schema_temporario() as (dsn, schema):
        store = StorePostgres(dsn, schema=schema)
        yield store
        await store.fechar()


@pytest.fixture
def pacientes() -> list[dict]:
    return json.loads((DATA / "pacientes.json").read_text(encoding="utf-8"))


@pytest.fixture
def paciente_ativo(pacientes) -> dict:
    return next(p for p in pacientes if p["situacao"] == "ATIVO")


@pytest.fixture
def paciente_suspenso(pacientes) -> dict:
    return next(p for p in pacientes if p["situacao"] == "SUSPENSO")


def _cliente(config: Config, store) -> tuple[LegadoClient, object]:
    app = criar_app(config=config, estado=carregar_estado(store=store))
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://legado")
    return LegadoClient(http=http, backoff_base=0.0, tentativas=4), app


@pytest.fixture
async def legado(store_legado):
    """Legado estável (sem latência nem falhas)."""
    cliente, app = _cliente(Config(latencia_min=0, latencia_max=0, taxa_erro=0), store_legado)
    yield cliente
    await cliente.aclose()


@pytest.fixture
async def legado_instavel(store_legado):
    """Devolve também o app, para o teste montar um transporte que injeta falhas controladas."""
    cliente, app = _cliente(Config(latencia_min=0, latencia_max=0, taxa_erro=0), store_legado)
    yield cliente, app
    await cliente.aclose()


@pytest.fixture
def proxima_semana() -> date:
    return hoje() + timedelta(days=1)
