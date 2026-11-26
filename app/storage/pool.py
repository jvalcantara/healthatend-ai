"""Pool asyncpg "preguiçoso", pensado para serverless (Vercel Functions) + Supabase.

Decisão (documentada também em COORDENACAO.md):
- Na Vercel cada instância da função pode ser congelada/reciclada a qualquer momento e o
  lifespan do FastAPI não é garantido (a app do legado, montada em `/legado`, nem tem
  lifespan próprio). Por isso o pool é criado **sob demanda**, na primeira query, e não
  no startup.
- Pool **pequeno** (`min_size=0`, `max_size` baixo) e conexões ociosas são fechadas rápido
  (`max_inactive_connection_lifetime`): muitas instâncias quentes x poucas conexões no
  plano grátis do Supabase. Quem multiplexa de verdade é o pooler do Supabase (Supavisor).
- `statement_cache_size=0`: obrigatório com pooler em *transaction mode* (porta 6543),
  onde a conexão física muda entre transações e prepared statements nomeados quebram.
- O pool fica preso ao event loop em que nasceu. Se o loop mudar (instância reaproveitada
  com loop novo, ou testes com um loop por teste), um pool novo é criado.
- Sem JSON codec registrado (evita introspecção extra por conexão): JSONB entra como
  texto (`$1::jsonb`) e sai via `json.loads`.
- UM pool por DSN (+schema) por instância: `pool_compartilhado(dsn)`. Repositório, store do
  legado e retriever do RAG usam o mesmo pool (antes eram até 3 pools por instância, cada um
  com várias conexões, o que esgota rápido o limite do Supabase grátis).
"""

from __future__ import annotations

import asyncio

import asyncpg


class PoolPreguicoso:
    def __init__(
        self,
        dsn: str,
        *,
        max_size: int = 3,
        schema: str | None = None,
        inativo_s: float = 30.0,
    ):
        self.dsn = dsn
        self.max_size = max_size
        self.schema = schema
        self.inativo_s = inativo_s
        self._pool: asyncpg.Pool | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None

    async def obter(self) -> asyncpg.Pool:
        loop = asyncio.get_running_loop()
        if self._pool is not None and self._loop is loop and not self._pool._closed:
            return self._pool
        if self._lock is None or self._loop is not loop:
            # pool de outro loop: abandona (não dá para fechar de um loop diferente)
            self._pool = None
            self._loop = loop
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._pool is None:
                settings = {"search_path": f"{self.schema},public"} if self.schema else None
                self._pool = await asyncpg.create_pool(
                    self.dsn,
                    min_size=0,
                    max_size=self.max_size,
                    statement_cache_size=0,
                    max_inactive_connection_lifetime=self.inativo_s,
                    server_settings=settings,
                    command_timeout=10,
                )
        return self._pool

    async def fechar(self) -> None:
        """Fecha o pool (testes/shutdown). Um pool compartilhado é recriado na próxima query."""
        if self._pool is not None and self._loop is asyncio.get_running_loop():
            await self._pool.close()
        self._pool = None


# --------------------------------------------------------------- pool compartilhado
MAX_CONEXOES_PADRAO = 3
_COMPARTILHADOS: dict[tuple[str, str | None], PoolPreguicoso] = {}


def pool_compartilhado(
    dsn: str, *, schema: str | None = None, max_size: int = MAX_CONEXOES_PADRAO
) -> PoolPreguicoso:
    """O MESMO `PoolPreguicoso` para todo mundo que usa este DSN (+schema) no processo.

    `max_size` só vale para quem cria a entrada (o primeiro a pedir). A proteção contra troca
    de event loop é do próprio `PoolPreguicoso` (recria o asyncpg.Pool no loop novo).
    """
    chave = (dsn, schema)
    pool = _COMPARTILHADOS.get(chave)
    if pool is None:
        pool = _COMPARTILHADOS[chave] = PoolPreguicoso(dsn, max_size=max_size, schema=schema)
    return pool
