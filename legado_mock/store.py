"""Onde o SISAG guarda agendamentos, protocolos de idempotência e a sequência de números.

Duas implementações plugáveis, escolhidas por `LEGADO_STORAGE=memoria|postgres`:
- `StoreMemoria`: dicionários no processo (dev, testes). Atômico porque nenhuma operação
  tem `await` entre checar e gravar.
- `StorePostgres`: tabelas `legado_*` de `db/003_legado.sql`. Necessário no deploy
  serverless (Vercel), onde nada sobrevive em memória entre requisições. Segurança sob
  concorrência:
    * idempotência: UNIQUE PARCIAL (nr_prot_cli) WHERE st='M' + `INSERT ... ON CONFLICT
      DO NOTHING`. O protocolo só "segura" enquanto o agendamento está ativo: depois de
      cancelado, o mesmo protocolo gera um agendamento NOVO (remarcar o mesmo horário)
    * dois pacientes no mesmo horário: UNIQUE parcial (cd_med, dt_hr) WHERE st='M'
    * limite por especialidade: `pg_advisory_xact_lock` por carteirinha na transação

Linhas de agendamento são dicts com as chaves do legado:
`NR_AGEND, NR_CART, CD_MED, DT_HR (datetime ingênuo), ST ('M'|'C')`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

import asyncpg

from app.storage.pool import MAX_CONEXOES_PADRAO, pool_compartilhado


@dataclass
class ResultadoMarcacao:
    cod: str  # "00" ok | "10" horário ocupado | "12" limite na especialidade
    nr: str | None = None
    ja_processado: bool = False  # protocolo repetido: devolve o agendamento ATIVO original


class StoreLegado(Protocol):
    async def por_protocolo(self, prot: str) -> str | None:
        """Número do agendamento ATIVO criado com esse protocolo (cancelado não conta)."""
        ...

    async def ocupados(
        self, cods_med: list[str], ini: datetime, fim: datetime
    ) -> set[tuple[str, datetime]]: ...
    async def marcar(
        self,
        *,
        nr_cart: str,
        cd_med: str,
        dt_hr: datetime,
        prot: str,
        cods_mesma_espec: list[str],
        agora: datetime,
        limite: int = 2,
    ) -> ResultadoMarcacao: ...
    async def cancelar(self, nr: str) -> dict | None:
        """Marca como 'C' e devolve a linha COMO ESTAVA ANTES (ou None se não existe)."""
        ...

    async def ativos_do_benef(self, nr_cart: str) -> list[dict]: ...


# ===================================================================== memória
@dataclass
class StoreMemoria:
    agendamentos: dict[str, dict] = field(default_factory=dict)
    # NR_PROT_CLI -> NR_AGEND (só vale enquanto o agendamento estiver ativo)
    protocolos: dict[str, str] = field(default_factory=dict)
    seq: int = 7000

    def _proximo_nr(self) -> str:
        self.seq += 1
        return f"AG{self.seq:07d}"

    def _ativo_do_protocolo(self, prot: str) -> str | None:
        nr = self.protocolos.get(prot) if prot else None
        if nr and self.agendamentos.get(nr, {}).get("ST") == "M":
            return nr
        return None

    async def por_protocolo(self, prot: str) -> str | None:
        return self._ativo_do_protocolo(prot)

    async def ocupados(self, cods_med, ini, fim):
        return {
            (a["CD_MED"], a["DT_HR"])
            for a in self.agendamentos.values()
            if a["ST"] == "M" and a["CD_MED"] in cods_med and ini <= a["DT_HR"] < fim
        }

    async def marcar(self, *, nr_cart, cd_med, dt_hr, prot, cods_mesma_espec, agora, limite=2):
        if nr := self._ativo_do_protocolo(prot):
            return ResultadoMarcacao("00", nr, ja_processado=True)
        ativos = [a for a in self.agendamentos.values() if a["ST"] == "M"]
        if any(a["CD_MED"] == cd_med and a["DT_HR"] == dt_hr for a in ativos):
            return ResultadoMarcacao("10")
        mesma_espec = [
            a
            for a in ativos
            if a["NR_CART"] == nr_cart and a["DT_HR"] > agora and a["CD_MED"] in cods_mesma_espec
        ]
        if len(mesma_espec) >= limite:
            return ResultadoMarcacao("12")
        nr = self._proximo_nr()
        self.agendamentos[nr] = {
            "NR_AGEND": nr,
            "NR_CART": nr_cart,
            "CD_MED": cd_med,
            "DT_HR": dt_hr,
            "ST": "M",
        }
        if prot:
            self.protocolos[prot] = nr
        return ResultadoMarcacao("00", nr)

    async def cancelar(self, nr):
        a = self.agendamentos.get(nr)
        if not a:
            return None
        antes = dict(a)
        a["ST"] = "C"
        return antes

    async def ativos_do_benef(self, nr_cart):
        ativos = [
            dict(a)
            for a in self.agendamentos.values()
            if a["NR_CART"] == nr_cart and a["ST"] == "M"
        ]
        return sorted(ativos, key=lambda a: (a["DT_HR"], a["NR_AGEND"]))


# ===================================================================== postgres
def _linha(r: asyncpg.Record) -> dict:
    return {
        "NR_AGEND": r["nr_agend"],
        "NR_CART": r["nr_cart"],
        "CD_MED": r["cd_med"],
        "DT_HR": r["dt_hr"],
        "ST": r["st"],
    }


class StorePostgres:
    """Estado do legado no Postgres (tabelas `legado_*`). Usa o pool compartilhado do processo."""

    def __init__(
        self, dsn: str, *, schema: str | None = None, max_conexoes: int = MAX_CONEXOES_PADRAO
    ):
        self._pool = pool_compartilhado(dsn, schema=schema, max_size=max_conexoes)

    async def fechar(self) -> None:
        await self._pool.fechar()

    async def por_protocolo(self, prot):
        if not prot:
            return None
        pool = await self._pool.obter()
        return await pool.fetchval(
            "SELECT nr_agend FROM legado_agendamentos WHERE nr_prot_cli = $1 AND st = 'M'", prot
        )

    async def ocupados(self, cods_med, ini, fim):
        pool = await self._pool.obter()
        linhas = await pool.fetch(
            "SELECT cd_med, dt_hr FROM legado_agendamentos "
            "WHERE st = 'M' AND cd_med = ANY($1::text[]) AND dt_hr >= $2 AND dt_hr < $3",
            list(cods_med),
            ini,
            fim,
        )
        return {(r["cd_med"], r["dt_hr"]) for r in linhas}

    async def marcar(self, *, nr_cart, cd_med, dt_hr, prot, cods_mesma_espec, agora, limite=2):
        pool = await self._pool.obter()
        async with pool.acquire() as conn:
            try:
                async with conn.transaction():
                    # serializa marcações do MESMO beneficiário (regra do limite)
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtext('legado:' || $1))", nr_cart
                    )
                    if prot and (
                        nr := await conn.fetchval(
                            "SELECT nr_agend FROM legado_agendamentos "
                            "WHERE nr_prot_cli = $1 AND st = 'M'",
                            prot,
                        )
                    ):
                        return ResultadoMarcacao("00", nr, ja_processado=True)
                    if await conn.fetchval(
                        "SELECT 1 FROM legado_agendamentos "
                        "WHERE cd_med = $1 AND dt_hr = $2 AND st = 'M'",
                        cd_med,
                        dt_hr,
                    ):
                        return ResultadoMarcacao("10")
                    n_espec = await conn.fetchval(
                        "SELECT count(*) FROM legado_agendamentos WHERE nr_cart = $1 "
                        "AND st = 'M' AND dt_hr > $2 AND cd_med = ANY($3::text[])",
                        nr_cart,
                        agora,
                        list(cods_mesma_espec),
                    )
                    if n_espec >= limite:
                        return ResultadoMarcacao("12")
                    nr = await conn.fetchval(
                        "INSERT INTO legado_agendamentos (nr_agend, nr_cart, cd_med, dt_hr, "
                        "nr_prot_cli) VALUES ('AG' || lpad(nextval('legado_seq_agend')::text, "
                        "7, '0'), $1, $2, $3, $4) "
                        "ON CONFLICT (nr_prot_cli) WHERE st = 'M' DO NOTHING RETURNING nr_agend",
                        nr_cart,
                        cd_med,
                        dt_hr,
                        prot or None,
                    )
                    if nr is None:  # outro request com o mesmo protocolo ganhou a corrida
                        nr = await conn.fetchval(
                            "SELECT nr_agend FROM legado_agendamentos "
                            "WHERE nr_prot_cli = $1 AND st = 'M'",
                            prot,
                        )
                        return ResultadoMarcacao("00", nr, ja_processado=True)
                    return ResultadoMarcacao("00", nr)
            except asyncpg.UniqueViolationError:
                # UNIQUE parcial (cd_med, dt_hr): horário pego por outro paciente
                return ResultadoMarcacao("10")

    async def cancelar(self, nr):
        pool = await self._pool.obter()
        r = await pool.fetchrow(
            "WITH antes AS (SELECT * FROM legado_agendamentos WHERE nr_agend = $1 FOR UPDATE) "
            "UPDATE legado_agendamentos l SET st = 'C' "
            "FROM antes WHERE l.nr_agend = antes.nr_agend "
            "RETURNING antes.nr_agend, antes.nr_cart, antes.cd_med, antes.dt_hr, antes.st",
            nr,
        )
        return _linha(r) if r else None

    async def ativos_do_benef(self, nr_cart):
        pool = await self._pool.obter()
        linhas = await pool.fetch(
            "SELECT * FROM legado_agendamentos WHERE nr_cart = $1 AND st = 'M' "
            "ORDER BY dt_hr, nr_agend",
            nr_cart,
        )
        return [_linha(r) for r in linhas]


def criar_store(tipo: str | None = None, dsn: str | None = None) -> StoreLegado:
    """Fábrica por env: LEGADO_STORAGE (memoria|postgres) e DATABASE_URL."""
    tipo = (tipo or os.getenv("LEGADO_STORAGE", "memoria")).lower()
    if tipo == "memoria":
        return StoreMemoria()
    if tipo == "postgres":
        dsn = dsn or os.getenv("DATABASE_URL")
        if not dsn:
            from app.config import get_settings

            dsn = get_settings().database_url
        return StorePostgres(dsn)
    raise ValueError(f"LEGADO_STORAGE desconhecido: {tipo!r} (use 'memoria' ou 'postgres')")
