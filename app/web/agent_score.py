"""Leitura tolerante dos resultados de avaliação (evals/results/*.json) para o painel.

O formato canônico é definido pelo agente EVALS; aqui aceitamos variações razoáveis:
- um objeto por arquivo: {"versao"|"nome", "data"|"criado_em", "agent_score"|"score",
  "metricas"|"sub_metricas"|"componentes": {...}, "n_casos"}
- ou uma lista de objetos assim, ou {"versoes": [...]}.
Formato canônico (EVALS, `schema: healthatend.evals.resultado/1`): `versao`, `data`,
`agent_score` (0-100), `sub_metricas` (0-100 por categoria), `n_casos`.
Filtro: só entram execuções "oficiais". Para o schema do EVALS isso exige `subset == "all"` e
`caos` falso (execuções ad-hoc como `dev`, `v1-caos` ou smoke de PR ficam de fora); formatos
sem `schema` só são descartados se declararem outro subset ou caos.
Ordem: cronológica por `data` (ISO; sem fuso = horário de São Paulo); empate ou sem data →
ordem natural do nome (`v2` antes de `v10`).
Escala: se o objeto declara `schema` ou tem algum valor > 1, tudo é lido como 0-100;
senão (formato antigo/alternativo, tudo em 0-1) é convertido para 0-100.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from app.relogio import FUSO
from app.web.schemas import AgentScore, VersaoScore

DIR_RESULTADOS = Path(__file__).resolve().parent.parent.parent / "evals" / "results"

_CHAVES_NOME = ("versao", "nome", "name", "version", "rotulo")
_CHAVES_DATA = ("data", "criado_em", "timestamp", "date", "quando")
_CHAVES_SCORE = ("agent_score", "score", "agentScore", "nota")
_CHAVES_SUB = ("sub_metricas", "metricas", "componentes", "submetricas", "metrics")
_CHAVES_N = ("n_casos", "casos", "total_casos", "n")


def _primeiro(d: dict, chaves: tuple[str, ...]):
    for c in chaves:
        if c in d and d[c] is not None:
            return d[c]
    return None


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v)


def _oficial(obj: dict) -> bool:
    """Execução comparável entre versões: dataset completo e legado sem caos."""
    subset, caos = obj.get("subset"), obj.get("caos")
    if "schema" in obj:
        return subset == "all" and not caos
    return subset in (None, "all") and not caos


def _instante(data: str | None) -> datetime | None:
    if not data:
        return None
    try:
        dt = datetime.fromisoformat(str(data).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=FUSO)


def _chave_natural(nome: str) -> list:
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", nome) if p]


def _ordem(v: VersaoScore) -> tuple:
    dt = _instante(v.data)
    # Sem data vai para o fim (não dá para saber se é anterior); desempate por nome natural.
    return (dt is None, dt.timestamp() if dt else 0.0, _chave_natural(v.nome))


def _normalizar(obj: dict, arquivo: str) -> VersaoScore | None:
    if not _oficial(obj):
        return None
    bruto = _primeiro(obj, _CHAVES_SCORE)
    if isinstance(bruto, dict):  # {"agent_score": {"valor": ..}}
        bruto = _primeiro(bruto, ("valor", "total", "score"))
    score = _num(bruto)
    sub_bruto = _primeiro(obj, _CHAVES_SUB) or {}
    sub: dict[str, float] = {}
    if isinstance(sub_bruto, dict):
        for k, v in sub_bruto.items():
            if isinstance(v, dict):
                v = _primeiro(v, ("valor", "score", "media", "value"))
            if (n := _num(v)) is not None:
                sub[str(k)] = n
    if score is None and not sub:
        return None
    valores = [v for v in (score, *sub.values()) if v is not None]
    fator = 1.0 if "schema" in obj or any(v > 1 for v in valores) else 100.0
    score = round(score * fator, 1) if score is not None else None
    sub = {k: round(v * fator, 1) for k, v in sub.items()}
    n = _primeiro(obj, _CHAVES_N)
    return VersaoScore(
        nome=str(_primeiro(obj, _CHAVES_NOME) or Path(arquivo).stem),
        data=str(d) if (d := _primeiro(obj, _CHAVES_DATA)) is not None else None,
        score=score,
        sub_metricas=sub,
        n_casos=n if isinstance(n, int) else None,
        arquivo=arquivo,
        custo_medio_usd=_numero(obj.get("custo_medio_usd")),
        latencia_p95_ms=_numero(obj.get("latencia_p95_ms")),
        modelos={str(k): str(v) for k, v in m.items()}
        if isinstance(m := obj.get("modelos"), dict)
        else {},
    )


def _numero(v: object) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def carregar_agent_score(diretorio: Path | None = None) -> AgentScore:
    diretorio = diretorio or DIR_RESULTADOS
    versoes: list[VersaoScore] = []
    if diretorio.is_dir():
        for arq in sorted(diretorio.glob("*.json")):
            try:
                conteudo = json.loads(arq.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(conteudo, dict) and isinstance(conteudo.get("versoes"), list):
                itens = conteudo["versoes"]
            elif isinstance(conteudo, list):
                itens = conteudo
            else:
                itens = [conteudo]
            for item in itens:
                if isinstance(item, dict) and (v := _normalizar(item, arq.name)):
                    versoes.append(v)
    versoes.sort(key=_ordem)
    return AgentScore(versoes=versoes, disponivel=bool(versoes))
