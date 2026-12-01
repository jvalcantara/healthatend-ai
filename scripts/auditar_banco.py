"""Auditoria de segurança do banco (Supabase): falha se algo do schema `public` ficar
acessível pelos papéis da Data API (`anon` e `authenticated`).

Confere:
- toda tabela tem RLS ligado e nenhuma policy que libere anon/authenticated;
- nenhuma view/materialized view em `public` pode ser lida por anon/authenticated
  (view ignora RLS por padrão);
- nenhuma função em `public` (fora as de extensões, como as do pgvector) pode ser
  executada por anon/authenticated;
- nenhuma sequência em `public` pode ser usada por anon/authenticated.

Uso: DATABASE_URL=... uv run python -m scripts.auditar_banco
Roda pelo workflow "Auditar banco" (aba Actions), que usa o secret DATABASE_URL.
"""

from __future__ import annotations

import asyncio
import os
import sys

import asyncpg

PAPEIS = ("anon", "authenticated")


async def auditar(dsn: str) -> list[str]:
    con = await asyncpg.connect(dsn, statement_cache_size=0)
    problemas: list[str] = []
    try:
        papeis = {
            r["rolname"]
            for r in await con.fetch(
                "SELECT rolname FROM pg_roles WHERE rolname = ANY($1::text[])", list(PAPEIS)
            )
        }
        print(f"Papéis da Data API presentes: {sorted(papeis) or 'nenhum (não é Supabase)'}")

        tabelas = await con.fetch(
            """SELECT c.relname, c.relrowsecurity,
                      (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY 1"""
        )
        print(f"\nTabelas em public: {len(tabelas)}")
        for t in tabelas:
            estado = "RLS ligado" if t["relrowsecurity"] else "RLS DESLIGADO"
            print(f"  {t['relname']:<28} {estado}, {t['policies']} policies")
            if not t["relrowsecurity"]:
                problemas.append(f"tabela {t['relname']} sem RLS")

        for pol in await con.fetch(
            """SELECT c.relname, p.polname, p.polroles::regrole[]::text[] AS papeis
               FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'"""
        ):
            if {"public", *PAPEIS} & set(pol["papeis"]) or "-" in pol["papeis"]:
                problemas.append(
                    f"policy {pol['polname']} em {pol['relname']} libera {pol['papeis']}"
                )

        for papel in papeis:
            for v in await con.fetch(
                """SELECT c.relname, c.relkind FROM pg_class c
                   JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public'
                     AND CASE WHEN c.relkind IN ('v', 'm')
                              THEN has_table_privilege($1, c.oid, 'SELECT') END""",
                papel,
            ):
                problemas.append(f"view {v['relname']} legível por {papel}")
            for t in await con.fetch(
                """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                     AND has_table_privilege($1, c.oid, 'SELECT,INSERT,UPDATE,DELETE')""",
                papel,
            ):
                # Com RLS ligado e sem policy não vaza nada, mas não deveria haver privilégio.
                problemas.append(f"tabela {t['relname']} com privilégio para {papel}")
            for f in await con.fetch(
                """SELECT p.oid::regprocedure::text AS f FROM pg_proc p
                   JOIN pg_namespace n ON n.oid = p.pronamespace
                   WHERE n.nspname = 'public'
                     AND NOT EXISTS (SELECT 1 FROM pg_depend d
                                     WHERE d.objid = p.oid AND d.deptype = 'e')
                     AND has_function_privilege($1, p.oid, 'EXECUTE')""",
                papel,
            ):
                problemas.append(f"função {f['f']} executável por {papel}")
            for s in await con.fetch(
                """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public'
                     AND CASE WHEN c.relkind = 'S'
                              THEN has_sequence_privilege($1, c.oid, 'USAGE') END""",
                papel,
            ):
                problemas.append(f"sequência {s['relname']} utilizável por {papel}")
    finally:
        await con.close()
    return problemas


def main() -> int:
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        print("Defina DATABASE_URL.", file=sys.stderr)
        return 2
    problemas = asyncio.run(auditar(dsn))
    if problemas:
        print("\nPROBLEMAS:")
        for p in problemas:
            print(f"  - {p}")
        return 1
    print("\nOK: nada do schema public está acessível para anon/authenticated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
