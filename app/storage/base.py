"""Peças comuns às implementações de `Repositorio` (memória e Postgres).

CHAVES DE `Evento.dados` LIDAS POR `metricas()` e `contar_msgs()`
(o agente ATENDIMENTO emite esses eventos; chaves ausentes ou não numéricas são ignoradas):

- qualquer evento           -> `conversas` = conversa_id distintos
- MENSAGEM_RECEBIDA          -> `mensagens` (contagem)
- MENSAGEM_RECEBIDA.visitante (str)       -> `contar_msgs(visitante=...)`
- HANDOFF                    -> `handoffs` (contagem) e `resolvidas_sem_humano_pct`
- AGENDAMENTO_CRIADO         -> `agendamentos` (contagem)
- GUARDRAIL_ACIONADO         -> `guardrails_acionados` (contagem)
- INTENCAO_DETECTADA.intencao (str, valor de Intencao) -> `intencoes[intencao]`
- RESPOSTA_ENVIADA.latencia_ms (número)   -> `latencia_media_ms`, `latencia_p95_ms`
- RESPOSTA_ENVIADA.custo_usd (número)     -> `custo_medio_usd` (média POR RESPOSTA)
- RESPOSTA_ENVIADA.legado_chamadas (int)  -> `legado_chamadas` (soma)
- RESPOSTA_ENVIADA.legado_retries (int)   -> `legado_retries` (soma)
- ERRO_LEGADO                -> `legado_falhas_para_usuario` (contagem)

Convenções:
- `resolvidas_sem_humano_pct` é PERCENTUAL 0-100:
  (conversas sem nenhum HANDOFF) / conversas * 100.
- `latencia_p95_ms` usa interpolação linear (igual a `percentile_cont(0.95)` do Postgres).
- Emita ERRO_LEGADO só quando a falha do legado CHEGA AO USUÁRIO (ex.: `LegadoIndisponivel`
  depois de todos os retries). Erros de negócio (horário indisponível etc.) não contam.
- `legado_chamadas`/`legado_retries` são o DELTA daquela resposta (não o acumulado do client).
"""

from __future__ import annotations

import math
from datetime import datetime

from app.relogio import FUSO

TTL_COFRE_S = 24 * 3600  # PII real some do cofre depois de 24 h
DIAS_RETENCAO = 30  # mensagens e tickets (mascarados) somem depois disso (LGPD)


def numero(v: object) -> float | None:
    """Valor numérico de JSON (bool não conta), ou None."""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return float(v)


def percentil(valores: list[float], q: float) -> float:
    """Percentil com interpolação linear (mesma definição de percentile_cont)."""
    if not valores:
        return 0.0
    ordenados = sorted(valores)
    pos = (len(ordenados) - 1) * q
    baixo = math.floor(pos)
    alto = math.ceil(pos)
    return ordenados[baixo] + (ordenados[alto] - ordenados[baixo]) * (pos - baixo)


def com_fuso(dt: datetime) -> datetime:
    """Datetime ingênuo vira hora de São Paulo com fuso (convenção de `app/relogio.py`).

    Antes usava o fuso do SERVIDOR (`astimezone()`), que na Vercel é UTC: `inicio_do_dia()`
    do relógio (meia-noite em SP) virava meia-noite UTC (3 h de diferença no teto diário).
    """
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=FUSO)
