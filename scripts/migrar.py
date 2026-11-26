"""Aplica `db/*.sql` em ordem (001_core, 002_rag, 003_legado, ...) no DATABASE_URL.

Todos os arquivos são idempotentes (CREATE ... IF NOT EXISTS), então rodar de novo é seguro.

Uso:
    uv run python -m scripts.migrar                  # usa DATABASE_URL / settings
    uv run python -m scripts.migrar --dsn postgresql://...

No Supabase, prefira a conexão DIRETA (porta 5432) ou o pooler em *session mode* para
migrar; o *transaction mode* (6543) também funciona, pois cada arquivo é um único
`execute` sem parâmetros.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterable
from pathlib import Path

import asyncpg

DB_DIR = Path(__file__).resolve().parent.parent / "db"


def arquivos_sql(nomes: Iterable[str] | None = None) -> list[Path]:
    """Arquivos de migração em ordem. `nomes` filtra por prefixo (ex.: ["001", "003"])."""
    todos = sorted(DB_DIR.glob("*.sql"))
    if nomes is None:
        return todos
    prefixos = tuple(nomes)
    return [p for p in todos if p.name.startswith(prefixos)]


async def aplicar(
    dsn: str, nomes: Iterable[str] | None = None, *, schema: str | None = None
) -> list[str]:
    """Aplica as migrações; com `schema`, cria/usa esse schema (testes isolados)."""
    conn = await asyncpg.connect(dsn, statement_cache_size=0)
    aplicados: list[str] = []
    try:
        if schema:
            await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            await conn.execute(f'SET search_path TO "{schema}", public')
        for arq in arquivos_sql(nomes):
            async with conn.transaction():
                await conn.execute(arq.read_text(encoding="utf-8"))
            aplicados.append(arq.name)
    finally:
        await conn.close()
    return aplicados


def main() -> None:
    from app.config import get_settings

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dsn", default=None, help="padrão: DATABASE_URL")
    a = ap.parse_args()
    dsn = a.dsn or get_settings().database_url
    for nome in asyncio.run(aplicar(dsn)):
        print(f"aplicado: {nome}")


if __name__ == "__main__":
    main()
