import json
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from app.adapters.legado import LegadoClient
from legado_mock.server import Config, carregar_estado, criar_app

DATA = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture
def pacientes() -> list[dict]:
    return json.loads((DATA / "pacientes.json").read_text(encoding="utf-8"))


@pytest.fixture
def paciente_ativo(pacientes) -> dict:
    return next(p for p in pacientes if p["situacao"] == "ATIVO")


@pytest.fixture
def paciente_suspenso(pacientes) -> dict:
    return next(p for p in pacientes if p["situacao"] == "SUSPENSO")


def _cliente(config: Config) -> tuple[LegadoClient, object]:
    app = criar_app(config=config, estado=carregar_estado())
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://legado")
    return LegadoClient(http=http, backoff_base=0.0, tentativas=4), app


@pytest.fixture
async def legado():
    """Legado estável (sem latência nem falhas)."""
    cliente, app = _cliente(Config(latencia_min=0, latencia_max=0, taxa_erro=0))
    yield cliente
    await cliente.aclose()


@pytest.fixture
async def legado_instavel():
    """Devolve também o app, para o teste montar um transporte que injeta falhas controladas."""
    cliente, app = _cliente(Config(latencia_min=0, latencia_max=0, taxa_erro=0))
    yield cliente, app
    await cliente.aclose()


@pytest.fixture
def proxima_semana() -> date:
    return date.today() + timedelta(days=1)
