"""Observabilidade com Logfire (OpenTelemetry): traces de agentes, HTTP e banco.

Uso:
    from app.observabilidade import configurar, instrumentar_fastapi
    configurar()                 # idempotente; chame no import da app (serverless-friendly)
    instrumentar_fastapi(app)    # o agente WEB chama depois de criar a FastAPI

Sem `LOGFIRE_TOKEN` nada é enviado (`send_to_logfire='if-token-present'`) e nada aparece no
console: os testes e o dev local ficam silenciosos.

Proteção de dados pessoais nos traces (defesa em profundidade):
1. Os textos que circulam já vêm MASCARADOS (`app/guardrails/pii.py`): o LLM e os prompts
   só têm tokens como `[CPF_1]`.
2. `transform_string` do scrubbing do Logfire passa TODA string de span/log (inclusive
   mensagens do pydantic_ai e URLs do httpx, como `?NR_CART=VS-...` do legado) pelo mesmo
   mascarador, antes do envio.
3. Padrões extras de chave (`cpf`, `carteirinha`, `telefone`, `email`, `nascimento`,
   `pii`, `cofre`...) fazem o Logfire redigir o valor inteiro dessas chaves (ver `_decidir`).
4. asyncpg sem `capture_parameters` (valores das queries não vão ao trace) e httpx sem
   corpo nem headers.
"""

from __future__ import annotations

import re

import logfire
from fastapi import FastAPI
from logfire.types import StringValue

from app.config import get_settings
from app.guardrails.pii import CofrePII

PADROES_PII = [
    r"cpf",
    r"carteirinha",
    r"nr[._ -]?cart",
    r"telefone",
    r"celular",
    r"e[._ -]?mail",
    r"nascimento",
    r"dt[._ -]?nasc",
    r"\bpii\b",
    r"cofre",
    r"valor[._ -]?cifrado",
]

_RE_PII = re.compile("|".join(PADROES_PII), re.IGNORECASE)

_configurado = False
_apps_instrumentadas: set[int] = set()


def mascarar_texto(texto: str) -> str:
    """Mascara CPF, telefone, e-mail e carteirinha em qualquer string do trace."""
    if not texto or not any(c.isdigit() or c == "@" for c in texto):
        return texto  # caminho rápido: sem dígito nem @, não há o que mascarar
    return CofrePII().mascarar(texto)


def _transformar(valor: StringValue) -> str:
    return mascarar_texto(valor.value)


def _decidir(m: logfire.ScrubMatch):
    """Padrões de PII redigem o valor quando casam com a CHAVE (ex.: `cpf_paciente`).

    Quando só a palavra aparece DENTRO do texto ("qual o seu CPF?", "[EMAIL_1]",
    "?NR_CART=[CART_1]"), o valor já passou pelo mascarador (`transform_string`), então é
    mantido: senão todo prompt de atendimento sumiria do trace. Os padrões padrão do
    Logfire (password, api key, token...) continuam redigindo normalmente.
    """
    chave = str(m.path[-1]) if m.path else ""
    casou_na_chave = m.pattern_match.string == chave
    if not casou_na_chave and _RE_PII.fullmatch(m.pattern_match.group(0)):
        return m.value
    return None


def opcoes_scrubbing() -> logfire.ScrubbingOptions:
    return logfire.ScrubbingOptions(
        extra_patterns=PADROES_PII, transform_string=_transformar, callback=_decidir
    )


def configurar() -> None:
    """Configura o Logfire e instrumenta pydantic_ai, httpx e asyncpg. Idempotente."""
    global _configurado
    if _configurado:
        return
    settings = get_settings()
    logfire.configure(
        send_to_logfire="if-token-present",
        token=settings.logfire_token,
        service_name="healthatend",
        environment=settings.ambiente,
        console=False,
        scrubbing=opcoes_scrubbing(),
    )
    logfire.instrument_pydantic_ai()
    logfire.instrument_httpx(capture_headers=False)
    logfire.instrument_asyncpg(capture_parameters=False)
    _configurado = True


def instrumentar_fastapi(app: FastAPI) -> None:
    """Instrumenta a app FastAPI (chamada pelo agente WEB). Idempotente por app."""
    configurar()
    if id(app) in _apps_instrumentadas:
        return
    logfire.instrument_fastapi(app, capture_headers=False, excluded_urls="/healthz,/status")
    _apps_instrumentadas.add(id(app))
