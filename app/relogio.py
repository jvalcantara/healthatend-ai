"""Relógio único do sistema, sempre no fuso de São Paulo.

Servidores (Vercel, CI) rodam em UTC. Regras de negócio ("cancelar com menos de 24h",
"hoje", teto diário de mensagens) precisam do horário local da rede de clínicas. Toda a base
usa `agora()` / `hoje()` daqui, nunca `datetime.now()` sem fuso.

Os datetimes retornados são *naive* em horário de Brasília (o legado e o banco trabalham com
horário local sem fuso, como sistemas antigos reais). Para testes, use `congelar()`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
_congelado: datetime | None = None


def agora() -> datetime:
    """Horário local de São Paulo, sem tzinfo."""
    if _congelado is not None:
        return _congelado
    return datetime.now(FUSO).replace(tzinfo=None)


def hoje() -> date:
    return agora().date()


def inicio_do_dia() -> datetime:
    return datetime.combine(hoje(), datetime.min.time())


@contextmanager
def congelar(momento: datetime) -> Iterator[None]:
    """Congela o relógio (só para testes)."""
    global _congelado
    anterior, _congelado = _congelado, momento
    try:
        yield
    finally:
        _congelado = anterior
