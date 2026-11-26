"""Cliente do legado (SISAG) para a API: por padrão, NO MESMO PROCESSO, sem rede.

Por quê: o legado simulado não tem autenticação (como muitos sistemas internos reais). Montado
em `/legado` na app pública, qualquer pessoa podia ler cadastro e cancelar consultas de
outros pacientes. Agora a API conversa com ele por `httpx.ASGITransport` (a requisição nem
sai do processo; na Vercel não há invocação extra da função) e nada do legado é exposto.

Quando usa HTTP de verdade: só se `LEGADO_URL` for configurado explicitamente, diferente do
padrão (`http://localhost:8090`) e não apontar para o antigo mount `/legado` da própria app.
Esse é o caso do Docker (`LEGADO_URL=http://legado:8090`, legado em outro container).

Em ambos os casos, se `LEGADO_TOKEN` estiver definido, o cliente manda `X-Legado-Token`
(o legado exige o header quando a variável existe).

Uso (ATENDIMENTO, em `criar_servico_padrao`):

    from app.legado_local import criar_cliente_legado
    legado = criar_cliente_legado(settings)
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

import httpx

from app.adapters.legado import LegadoClient
from app.config import Settings, get_settings

LEGADO_URL_PADRAO = "http://localhost:8090"
BASE_URL_LOCAL = "http://legado"


def usa_legado_remoto(settings: Settings) -> bool:
    """True só para `LEGADO_URL` explícito, fora do padrão e que não seja o mount `/legado`."""
    if "legado_url" not in settings.model_fields_set:
        return False
    url = (settings.legado_url or "").strip().rstrip("/")
    if not url or url == LEGADO_URL_PADRAO:
        return False
    # deploys antigos tinham LEGADO_URL=https://<app>/legado: esse mount não existe mais em
    # produção, então tratar como local em vez de quebrar com 404.
    return not urlsplit(url).path.endswith("/legado")


def criar_cliente_legado(settings: Settings | None = None, **opcoes) -> LegadoClient:
    """`LegadoClient` pronto: in-process por padrão, HTTP só no caso explícito (Docker).

    `opcoes` vão para o `LegadoClient` (ex.: `timeout`, `tentativas`, `backoff_base`).
    """
    s = settings or get_settings()
    token = os.getenv("LEGADO_TOKEN") or None
    if usa_legado_remoto(s):
        return LegadoClient(s.legado_url, token=token, **opcoes)

    # import tardio: só carrega o legado (e cria o store dele) quando for usado
    from legado_mock.server import app as legado_app

    timeout = opcoes.get("timeout", 5.0)
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=legado_app), base_url=BASE_URL_LOCAL, timeout=timeout
    )
    return LegadoClient(http=http, token=token, **opcoes)
