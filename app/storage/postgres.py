"""Repositório Postgres (Supabase em produção, Docker/local em dev).

Implementa o Protocol `app.contracts.Repositorio` inteiro sobre o schema `db/001_core.sql`.

Conexões: `pool_compartilhado` (ver `app/storage/pool.py`): UM pool pequeno por DSN no
processo (o mesmo do legado e do RAG), criado na primeira query, `statement_cache_size=0`
(compatível com o pooler do Supabase em transaction mode, porta 6543). Use no DATABASE_URL
a connection string do *pooler* do Supabase.

Datas: colunas TIMESTAMPTZ. Datetimes ingênuos dos contratos são tratados como hora de
São Paulo (`app/relogio.py`); na leitura voltam com fuso.

Retenção (LGPD): `aplicar_retencao()` chama a função SQL de mesmo nome (`db/001_core.sql`):
cofre vencido + mensagens/tickets mais velhos que N dias. Agendada pelo cron da Vercel.
"""

from __future__ import annotations

import json
from datetime import datetime

from app.contracts import Evento, Mensagem, Metricas, Papel, TicketHumano, TipoEvento
from app.storage.base import DIAS_RETENCAO, TTL_COFRE_S, com_fuso
from app.storage.cripto import cifrar, decifrar
from app.storage.pool import MAX_CONEXOES_PADRAO, pool_compartilhado

_SQL_METRICAS = """
WITH conv AS (
    SELECT conversa_id, bool_or(tipo = 'handoff') AS teve_handoff
    FROM eventos GROUP BY conversa_id
),
resp AS (
    SELECT
        CASE WHEN jsonb_typeof(dados->'latencia_ms') = 'number'
             THEN (dados->>'latencia_ms')::float8 END AS latencia,
        CASE WHEN jsonb_typeof(dados->'custo_usd') = 'number'
             THEN (dados->>'custo_usd')::float8 END AS custo,
        CASE WHEN jsonb_typeof(dados->'legado_chamadas') = 'number'
             THEN (dados->>'legado_chamadas')::float8 END AS chamadas,
        CASE WHEN jsonb_typeof(dados->'legado_retries') = 'number'
             THEN (dados->>'legado_retries')::float8 END AS retries
    FROM eventos WHERE tipo = 'resposta_enviada'
)
SELECT
    (SELECT count(*) FROM conv)                                       AS conversas,
    (SELECT count(*) FROM conv WHERE NOT teve_handoff)                AS sem_humano,
    (SELECT count(*) FROM eventos WHERE tipo = 'mensagem_recebida')   AS mensagens,
    (SELECT count(*) FROM eventos WHERE tipo = 'handoff')             AS handoffs,
    (SELECT count(*) FROM eventos WHERE tipo = 'agendamento_criado')  AS agendamentos,
    (SELECT count(*) FROM eventos WHERE tipo = 'guardrail_acionado')  AS guardrails,
    (SELECT count(*) FROM eventos WHERE tipo = 'erro_legado')         AS falhas_legado,
    (SELECT avg(latencia) FROM resp)                                  AS lat_media,
    (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY latencia)
       FROM resp WHERE latencia IS NOT NULL)                          AS lat_p95,
    (SELECT avg(custo) FROM resp)                                     AS custo_medio,
    (SELECT coalesce(sum(chamadas), 0) FROM resp)                     AS legado_chamadas,
    (SELECT coalesce(sum(retries), 0) FROM resp)                      AS legado_retries
"""

_SQL_INTENCOES = """
SELECT dados->>'intencao' AS intencao, count(*) AS n
FROM eventos
WHERE tipo = 'intencao_detectada' AND dados->>'intencao' IS NOT NULL
GROUP BY 1
"""


class RepositorioPostgres:
    def __init__(
        self,
        dsn: str | None = None,
        *,
        schema: str | None = None,
        max_conexoes: int = MAX_CONEXOES_PADRAO,
        ttl_cofre_s: float = TTL_COFRE_S,
    ):
        if dsn is None:
            from app.config import get_settings

            dsn = get_settings().database_url
        self.ttl_cofre_s = ttl_cofre_s
        self._pool = pool_compartilhado(dsn, schema=schema, max_size=max_conexoes)

    async def fechar(self) -> None:
        await self._pool.fechar()

    # ---------------------------------------------------------------- conversa
    async def salvar_mensagem(self, msg: Mensagem) -> None:
        pool = await self._pool.obter()
        await pool.execute(
            "INSERT INTO mensagens (conversa_id, papel, texto, criado_em) VALUES ($1, $2, $3, $4)",
            msg.conversa_id,
            msg.papel.value,
            msg.texto,
            com_fuso(msg.criado_em),
        )

    async def historico(self, conversa_id: str, limite: int = 20) -> list[Mensagem]:
        """Últimas `limite` mensagens, em ordem cronológica (mais antiga primeiro)."""
        if limite <= 0:
            return []
        pool = await self._pool.obter()
        linhas = await pool.fetch(
            "SELECT conversa_id, papel, texto, criado_em FROM mensagens WHERE conversa_id = $1 "
            "ORDER BY criado_em DESC, id DESC LIMIT $2",
            conversa_id,
            limite,
        )
        return [
            Mensagem(
                conversa_id=r["conversa_id"],
                papel=Papel(r["papel"]),
                texto=r["texto"],
                criado_em=r["criado_em"],
            )
            for r in reversed(linhas)
        ]

    async def registrar_evento(self, evento: Evento) -> None:
        pool = await self._pool.obter()
        await pool.execute(
            "INSERT INTO eventos (conversa_id, tipo, dados, criado_em) "
            "VALUES ($1, $2, $3::jsonb, $4)",
            evento.conversa_id,
            evento.tipo.value,
            json.dumps(evento.dados, ensure_ascii=False, default=str),
            com_fuso(evento.criado_em),
        )

    async def salvar_ticket(self, ticket: TicketHumano) -> None:
        pool = await self._pool.obter()
        await pool.execute(
            "INSERT INTO tickets (id, conversa_id, motivo, prioridade, resumo, criado_em) "
            "VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (id) DO UPDATE SET "
            "motivo = EXCLUDED.motivo, prioridade = EXCLUDED.prioridade, resumo = EXCLUDED.resumo",
            ticket.id,
            ticket.conversa_id,
            ticket.motivo,
            ticket.prioridade,
            ticket.resumo,
            com_fuso(ticket.criado_em),
        )

    # ---------------------------------------------------------------- cofre PII
    async def salvar_cofre(self, conversa_id: str, tokens: dict[str, str]) -> None:
        """Mescla (upsert) os tokens, CIFRADOS com Fernet, e renova a expiração."""
        if not tokens:
            return
        pool = await self._pool.obter()
        await pool.executemany(
            "INSERT INTO cofre_pii (conversa_id, token, valor_cifrado, expira_em) "
            "VALUES ($1, $2, $3, now() + make_interval(secs => $4)) "
            "ON CONFLICT (conversa_id, token) DO UPDATE SET "
            "valor_cifrado = EXCLUDED.valor_cifrado, expira_em = EXCLUDED.expira_em",
            [(conversa_id, t, cifrar(v), float(self.ttl_cofre_s)) for t, v in tokens.items()],
        )

    async def carregar_cofre(self, conversa_id: str) -> dict[str, str]:
        pool = await self._pool.obter()
        linhas = await pool.fetch(
            "SELECT token, valor_cifrado FROM cofre_pii "
            "WHERE conversa_id = $1 AND expira_em > now()",
            conversa_id,
        )
        return {r["token"]: decifrar(r["valor_cifrado"]) for r in linhas}

    async def limpar_cofre_expirado(self) -> int:
        pool = await self._pool.obter()
        return await pool.fetchval("SELECT limpar_cofre_expirado()")

    async def aplicar_retencao(self, dias_mensagens: int = DIAS_RETENCAO) -> dict[str, int]:
        """Apaga cofre vencido e mensagens/tickets com mais de `dias_mensagens` dias.

        Devolve `{"cofre": n, "mensagens": n, "tickets": n}`. Eventos ficam (não têm PII:
        são a base do painel de métricas).
        """
        pool = await self._pool.obter()
        r = await pool.fetchrow("SELECT * FROM aplicar_retencao($1)", int(dias_mensagens))
        return {"cofre": r["cofre"], "mensagens": r["mensagens"], "tickets": r["tickets"]}

    # ---------------------------------------------------------------- métricas
    async def metricas(self) -> Metricas:
        """Calculada a partir dos eventos. Chaves de `dados` lidas: ver `app/storage/base.py`."""
        pool = await self._pool.obter()
        async with pool.acquire() as conn:
            r = await conn.fetchrow(_SQL_METRICAS)
            intencoes = await conn.fetch(_SQL_INTENCOES)
        conversas = r["conversas"]
        return Metricas(
            conversas=conversas,
            mensagens=r["mensagens"],
            resolvidas_sem_humano_pct=(100.0 * r["sem_humano"] / conversas if conversas else 0.0),
            handoffs=r["handoffs"],
            agendamentos=r["agendamentos"],
            guardrails_acionados=r["guardrails"],
            latencia_media_ms=r["lat_media"] or 0.0,
            latencia_p95_ms=r["lat_p95"] or 0.0,
            custo_medio_usd=r["custo_medio"] or 0.0,
            legado_chamadas=int(r["legado_chamadas"]),
            legado_retries=int(r["legado_retries"]),
            legado_falhas_para_usuario=r["falhas_legado"],
            intencoes={i["intencao"]: i["n"] for i in intencoes},
        )

    async def contar_msgs(self, visitante: str | None = None, desde: datetime | None = None) -> int:
        """Conta eventos MENSAGEM_RECEBIDA (filtro por `dados.visitante` e `criado_em >= desde`)."""
        pool = await self._pool.obter()
        return await pool.fetchval(
            "SELECT count(*) FROM eventos WHERE tipo = $1 "
            "AND ($2::text IS NULL OR dados->>'visitante' = $2) "
            "AND ($3::timestamptz IS NULL OR criado_em >= $3)",
            TipoEvento.MENSAGEM_RECEBIDA.value,
            visitante,
            com_fuso(desde) if desde else None,
        )
