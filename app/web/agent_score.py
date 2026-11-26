"""Leitura tolerante dos resultados de avaliação (evals/results/*.json) para o painel.

O formato canônico é definido pelo agente EVALS; aqui aceitamos variações razoáveis:
- um objeto por arquivo: {"versao"|"nome", "data"|"criado_em", "agent_score"|"score",
  "metricas"|"sub_metricas"|"componentes": {...}, "n_casos"}
- ou uma lista de objetos assim, ou {"versoes": [...]}.
Formato canônico (EVALS, `schema: healthatend.evals.resultado/1`): `versao`, `data`,
`agent_score` (0-100), `sub_metricas` (0-100 por categoria), `n_casos`.
Escala: se o objeto declara `schema` ou tem algum valor > 1, tudo é lido como 0-100;
senão (formato antigo/alternativo, tudo em 0-1) é convertido para 0-100.
"""

from __future__ import annotations

import json
from pathlib import Path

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


def _normalizar(obj: dict, arquivo: str) -> VersaoScore | None:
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
    )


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
    versoes.sort(key=lambda v: (v.nome, v.data or ""))
    return AgentScore(versoes=versoes, disponivel=bool(versoes))
