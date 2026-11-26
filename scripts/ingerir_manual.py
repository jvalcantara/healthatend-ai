"""Ingestão do manual no Postgres: chunk + embed + upsert idempotente.

Uso:
    uv run python -m scripts.ingerir_manual                 # embedder de settings (hash|voyage)
    uv run python -m scripts.ingerir_manual --embedder voyage --database-url postgresql://...

Idempotência: cada linha guarda `hash_conteudo` (sha256 do texto indexável + nome do embedder).
Reexecutar sem mudanças não reembeda nada (importante com embedder pago); chunks que sumiram do
manual são apagados (para aquele embedder). Pré-requisito: `db/002_rag.sql` aplicado
(`scripts/migrar.py`); se a tabela não existir, este script aplica o 002 sozinho.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
from pathlib import Path

import asyncpg

from app.config import get_settings
from app.context.chunking import CAMINHO_MANUAL, Chunk, chunk_manual
from app.context.embeddings import Embedder, get_embedder
from app.context.rag import CONFIG_PADRAO, ConfigBusca, texto_busca, vetor_literal

SQL_002 = Path(__file__).resolve().parents[1] / "db" / "002_rag.sql"


def hash_conteudo(chunk: Chunk, embedder: Embedder, config: ConfigBusca) -> str:
    base = f"{embedder.nome}\n{chunk.secao}\n{chunk.texto_indexavel(config.cabecalho_contextual)}"
    return hashlib.sha256(base.encode()).hexdigest()


async def ingerir(
    database_url: str,
    embedder: Embedder,
    *,
    caminho: Path = CAMINHO_MANUAL,
    config: ConfigBusca = CONFIG_PADRAO,
) -> dict[str, int]:
    chunks = chunk_manual(caminho)
    con = await asyncpg.connect(database_url, statement_cache_size=0)
    try:
        existe = await con.fetchval("SELECT to_regclass('public.rag_chunks') IS NOT NULL")
        if not existe:
            await con.execute(SQL_002.read_text(encoding="utf-8"))
        atuais = {
            r["id"]: r["hash_conteudo"]
            for r in await con.fetch(
                "SELECT id, hash_conteudo FROM rag_chunks WHERE embedder = $1", embedder.nome
            )
        }
        hashes = {c.id: hash_conteudo(c, embedder, config) for c in chunks}
        mudaram = [c for c in chunks if atuais.get(c.id) != hashes[c.id]]
        vetores = await embedder.embed_documentos(
            [c.texto_indexavel(config.cabecalho_contextual) for c in mudaram]
        )
        removidos = [i for i in atuais if i not in hashes]
        async with con.transaction():
            for c, v in zip(mudaram, vetores, strict=True):
                await con.execute(
                    """
                    INSERT INTO rag_chunks (embedder, id, secao, numero, cabecalho, texto,
                                            texto_busca, embedding, hash_conteudo)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8::vector, $9)
                    ON CONFLICT (embedder, id) DO UPDATE SET
                        secao = EXCLUDED.secao, numero = EXCLUDED.numero,
                        cabecalho = EXCLUDED.cabecalho, texto = EXCLUDED.texto,
                        texto_busca = EXCLUDED.texto_busca, embedding = EXCLUDED.embedding,
                        hash_conteudo = EXCLUDED.hash_conteudo, atualizado_em = now()
                    """,
                    embedder.nome,
                    c.id,
                    c.secao,
                    c.numero,
                    c.cabecalho,
                    c.texto,
                    texto_busca(c, config),
                    vetor_literal(v),
                    hashes[c.id],
                )
            if removidos:
                await con.execute(
                    "DELETE FROM rag_chunks WHERE embedder = $1 AND id = ANY($2::text[])",
                    embedder.nome,
                    removidos,
                )
    finally:
        await con.close()
    return {
        "total": len(chunks),
        "inseridos_ou_atualizados": len(mudaram),
        "inalterados": len(chunks) - len(mudaram),
        "removidos": len(removidos),
    }


def main() -> None:
    s = get_settings()
    p = argparse.ArgumentParser(description="Ingere o manual do beneficiário no pgvector.")
    p.add_argument("--embedder", choices=["hash", "voyage"], default=s.embedder)
    p.add_argument("--database-url", default=s.database_url)
    args = p.parse_args()
    embedder = get_embedder(s.model_copy(update={"embedder": args.embedder}))
    r = asyncio.run(ingerir(args.database_url, embedder))
    print(f"[{embedder.nome}] {r}")


if __name__ == "__main__":
    main()
