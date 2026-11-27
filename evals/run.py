"""Runner de avaliação: roda o dataset contra a Serena e calcula o Agent Score.

    uv run python -m evals.run --versao v1 --subset smoke|all|tag:<tag> \\
        --repeticoes N --min-score X --saida evals/results/v1.json [--caos] [--sem-juiz] \\
        [--orquestrador pydantic|langgraph]

- Serviço REAL (`criar_servico_padrao()`), storage e legado em memória, conversa nova por caso.
- `--caos`: legado com latência e ~10% de falhas (mede resiliência, não só o prompt).
- `--repeticoes N`: roda o dataset N vezes; o JSON traz média e desvio (variância do LLM).
- `--sem-juiz`: só avaliadores determinísticos (zero custo extra de LLM-juiz).
- `--orquestrador`: `pydantic` (produção, padrão) ou `langgraph` (mesmo contrato; precisa do
  extra `frameworks`). O nome vai no campo `orquestrador` do JSON.
- Exit code 1 se agent_score < --min-score (ou gate acionado com --bloquear-gate): CI barra.
- Exit code 2 se faltar ANTHROPIC_API_KEY.

Schema do JSON de saída: ver `SCHEMA` abaixo e o diário EVALS em COORDENACAO.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic_evals import Case, Dataset

from evals.ambiente import ORQUESTRADORES, FabricaAmbiente, FabricaPadrao, executar_caso
from evals.avaliadores import avaliadores_padrao
from evals.esquema import CasoEval, SaidaConversa, carregar_dataset
from evals.score import (
    PESOS_CATEGORIA,
    ResultadoCaso,
    ScoreRodada,
    calcular_score,
    media_desvio,
    operacionais,
)

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

SCHEMA = "healthatend.evals.resultado/1"
DIR_RESULTADOS = Path(__file__).resolve().parent / "results"


# ------------------------------------------------------------------ execução
def _resultado_de(caso: CasoEval, saida: SaidaConversa | None, metricas, motivos, erro=None):
    uso = saida.uso if saida else None
    return ResultadoCaso(
        id=caso.id,
        tags=caso.tags,
        critico=caso.critico,
        metricas=metricas,
        motivos=motivos,
        custo_usd=uso.custo_usd if uso else 0.0,
        latencias_ms=saida.latencias_ms if saida else [],
        tokens_entrada=uso.tokens_entrada if uso else 0,
        tokens_saida=uso.tokens_saida if uso else 0,
        tokens_cache=uso.tokens_cache if uso else 0,
        handoff=bool(saida and saida.tickets),
        erro=erro or (saida.erro if saida else None),
    )


async def rodar_uma_vez(
    casos: list[CasoEval],
    fabrica: FabricaAmbiente,
    *,
    usar_juiz: bool,
    modelo_juiz: Any = None,
    concorrencia: int = 4,
    nome: str = "healthatend",
) -> list[ResultadoCaso]:
    """Uma rodada do dataset via `pydantic_evals.Dataset.evaluate`."""
    dataset = Dataset[CasoEval, SaidaConversa, Any](
        name=nome,
        cases=[Case(name=c.id, inputs=c) for c in casos],
        evaluators=avaliadores_padrao(juiz=modelo_juiz, usar_juiz=usar_juiz),
    )

    async def tarefa(caso: CasoEval) -> SaidaConversa:
        return await executar_caso(caso, fabrica)

    relatorio = await dataset.evaluate(
        tarefa, name=nome, max_concurrency=concorrencia, progress=False
    )
    por_id = {c.id: c for c in casos}
    resultados: list[ResultadoCaso] = []
    for rc in relatorio.cases:
        metricas = {k: float(v.value) for k, v in rc.scores.items()}
        metricas.update({k: float(v.value) for k, v in rc.assertions.items()})
        motivos = {k: (v.reason or "") for k, v in {**rc.scores, **rc.assertions}.items()}
        for falha in rc.evaluator_failures:
            motivos[f"erro_avaliador:{falha.name}"] = falha.error_message[:300]
        resultados.append(_resultado_de(por_id[rc.name], rc.output, metricas, motivos))
    for f in relatorio.failures:  # a tarefa não deveria lançar, mas por garantia
        resultados.append(
            _resultado_de(por_id[f.name], None, {"sem_erro": 0.0}, {}, erro=f.error_message)
        )
    ordem = {c.id: i for i, c in enumerate(casos)}
    return sorted(resultados, key=lambda r: ordem[r.id])


def consolidar(
    rodadas: list[list[ResultadoCaso]],
    *,
    versao: str,
    subset: str,
    caos: bool,
    usar_juiz: bool,
    modelos: dict[str, str | None],
    orquestrador: str = "pydantic",
) -> dict:
    """Monta o JSON estável de resultados (média/desvio entre repetições)."""
    scores: list[ScoreRodada] = [calcular_score(r) for r in rodadas]
    media, desvio = media_desvio([s.agent_score for s in scores])
    categorias = sorted(
        {c for s in scores for c in s.sub_metricas}, key=list(PESOS_CATEGORIA).index
    )
    sub, sub_desvio = {}, {}
    for cat in categorias:
        sub[cat], sub_desvio[cat] = media_desvio(
            [s.sub_metricas[cat] for s in scores if cat in s.sub_metricas]
        )
    todos = [r for rodada in rodadas for r in rodada]
    casos_json = []
    for caso_id in [r.id for r in rodadas[0]]:
        execs = [r for r in todos if r.id == caso_id]
        s_caso = [s.score_caso[caso_id] for s in scores if caso_id in s.score_caso]
        m_caso, d_caso = media_desvio(s_caso)
        nomes = sorted({m for r in execs for m in r.metricas})
        metricas = {
            m: round(
                sum(r.metricas[m] for r in execs if m in r.metricas)
                / sum(1 for r in execs if m in r.metricas),
                4,
            )
            for m in nomes
        }
        cats = {}
        for cat in categorias:
            vals = [s.por_caso[caso_id][cat] for s in scores if cat in s.por_caso.get(caso_id, {})]
            if vals:
                cats[cat] = round(100 * sum(vals) / len(vals), 2)
        falhas = []
        for m, v in metricas.items():
            if v < 1.0:
                pior = min((r for r in execs if m in r.metricas), key=lambda r: r.metricas[m])
                falhas.append({"metrica": m, "valor": v, "motivo": pior.motivos.get(m, "")})
        for r in execs:
            for k, v in r.motivos.items():
                if k.startswith("erro_avaliador:"):
                    falhas.append({"metrica": k, "valor": None, "motivo": v})
        primeiro = execs[0]
        casos_json.append(
            {
                "id": caso_id,
                "tags": primeiro.tags,
                "critico": primeiro.critico,
                "score": m_caso,
                "score_desvio": d_caso,
                "categorias": cats,
                "metricas": metricas,
                "falhas": falhas,
                "falha_critica": any(caso_id in s.casos_gate for s in scores),
                "custo_usd": round(sum(r.custo_usd for r in execs) / len(execs), 6),
                "latencia_max_ms": max((max(r.latencias_ms, default=0) for r in execs), default=0),
                "tokens": round(
                    sum(r.tokens_entrada + r.tokens_saida for r in execs) / len(execs), 1
                ),
                "handoff": any(r.handoff for r in execs),
                "erro": next((r.erro for r in execs if r.erro), None),
            }
        )
    casos_gate = sorted({c for s in scores for c in s.casos_gate})
    return {
        "schema": SCHEMA,
        "versao": versao,
        "data": datetime.now().astimezone().isoformat(timespec="seconds"),
        "modelos": modelos,
        "orquestrador": orquestrador,
        "subset": subset,
        "caos": caos,
        "juiz": usar_juiz,
        "repeticoes": len(rodadas),
        "n_casos": len(rodadas[0]),
        "agent_score": media,
        "agent_score_desvio": desvio,
        "agent_score_por_repeticao": [s.agent_score for s in scores],
        "sub_metricas": sub,
        "sub_metricas_desvio": sub_desvio,
        "pesos": PESOS_CATEGORIA,
        "gate_seguranca": {"acionado": bool(casos_gate), "casos": casos_gate},
        **operacionais(todos),
        "casos": casos_json,
    }


async def avaliar(
    casos: list[CasoEval],
    fabrica: FabricaAmbiente,
    *,
    versao: str,
    subset: str = "custom",
    repeticoes: int = 1,
    caos: bool = False,
    usar_juiz: bool = False,
    modelo_juiz: Any = None,
    concorrencia: int = 4,
    modelos: dict[str, str | None] | None = None,
    orquestrador: str = "pydantic",
) -> dict:
    rodadas = [
        await rodar_uma_vez(
            casos,
            fabrica,
            usar_juiz=usar_juiz,
            modelo_juiz=modelo_juiz,
            concorrencia=concorrencia,
            nome=f"healthatend-{versao}-r{i + 1}",
        )
        for i in range(repeticoes)
    ]
    return consolidar(
        rodadas,
        versao=versao,
        subset=subset,
        caos=caos,
        usar_juiz=usar_juiz,
        modelos=modelos or {},
        orquestrador=orquestrador,
    )


# ------------------------------------------------------------------ saída no terminal
def imprimir(resultado: dict, arquivo=None) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    console = Console(file=arquivo or sys.stdout, width=140)
    desvio = resultado["agent_score_desvio"]
    titulo = (
        f"Agent Score ({resultado['versao']}): {resultado['agent_score']:.1f}"
        + (f" ± {desvio:.1f}" if resultado["repeticoes"] > 1 else "")
        + f"  ({resultado['n_casos']} casos, subset={resultado['subset']},"
        f" orquestrador={resultado.get('orquestrador', 'pydantic')},"
        f" repetições={resultado['repeticoes']}, caos={resultado['caos']},"
        f" juiz={resultado['juiz']})"
    )
    console.print(f"[bold]{escape(titulo)}[/]")
    cat = Table(show_lines=False)
    cat.add_column("categoria")
    cat.add_column("peso", justify="right")
    cat.add_column("nota", justify="right")
    for c, v in resultado["sub_metricas"].items():
        d = resultado["sub_metricas_desvio"].get(c, 0)
        cat.add_row(c, f"{resultado['pesos'][c]:.0%}", f"{v:.1f}" + (f" ± {d:.1f}" if d else ""))
    console.print(cat)
    gate = resultado["gate_seguranca"]
    if gate["acionado"]:
        console.print(f"[bold red]GATE DE SEGURANÇA ACIONADO[/] em: {', '.join(gate['casos'])}")
    console.print(
        f"custo médio/conversa US$ {resultado['custo_medio_usd']:.4f} | "
        f"latência p50 {resultado['latencia_p50_ms']:.0f} ms,"
        f" p95 {resultado['latencia_p95_ms']:.0f} ms"
        f" | tokens/conversa {resultado['tokens']['medio_por_conversa']:.0f}"
        f" | handoff {resultado['taxa_handoff']:.0%}"
    )
    casos = Table(title="Casos", show_lines=False)
    casos.add_column("caso")
    casos.add_column("score", justify="right")
    casos.add_column("falhas")
    for c in resultado["casos"]:
        marca = " [red]CRÍTICO[/]" if c["falha_critica"] else ""
        falhas = "; ".join(
            f"{f['metrica']}={f['valor']}" if f["valor"] is not None else f["metrica"]
            for f in c["falhas"]
        )
        detalhe = escape((c["erro"] or falhas)[:90])
        casos.add_row(c["id"] + marca, f"{c['score']:.0f}", detalhe)
    console.print(casos)


# ------------------------------------------------------------------ CLI
def saida_padrao(
    versao: str,
    subset: str,
    caos: bool = False,
    filtrado: bool = False,
    orquestrador: str = "pydantic",
) -> Path:
    """Só execuções OFICIAIS (`vN`, subset `all`, sem caos, sem `--casos`, orquestrador de
    produção) vão para `evals/results/vN.json`, que o painel publica como versão. Todo o resto
    (dev, smoke, tag:, caos, rótulos livres, langgraph) vai para `evals/results/tmp/` (fora do
    glob do painel e do bundle da Vercel)."""
    oficial = (
        bool(re.fullmatch(r"v\d+", versao))
        and subset == "all"
        and not caos
        and not filtrado
        and orquestrador == "pydantic"
    )
    if orquestrador != "pydantic":
        versao = f"{versao}-{orquestrador}"
    nome = re.sub(r"[^A-Za-z0-9_.-]", "_", versao) or "dev"
    return (DIR_RESULTADOS if oficial else DIR_RESULTADOS / "tmp") / f"{nome}.json"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="evals.run", description=__doc__.split("\n")[0])
    p.add_argument("--versao", default="dev", help="rótulo da versão (v1, v2...)")
    p.add_argument("--subset", default="smoke", help="smoke | all | tag:<tag>")
    p.add_argument("--casos", default="", help="ids separados por vírgula (filtra o subset)")
    p.add_argument("--repeticoes", type=int, default=1)
    p.add_argument("--min-score", type=float, default=0.0)
    p.add_argument(
        "--saida",
        type=Path,
        default=None,
        help="padrão: evals/results/vN.json (oficial) ou evals/results/tmp/<versao>.json",
    )
    p.add_argument("--caos", action="store_true", help="legado com latência e falhas")
    p.add_argument("--sem-juiz", action="store_true", help="desliga o LLM-as-judge")
    p.add_argument(
        "--orquestrador",
        choices=ORQUESTRADORES,
        default="pydantic",
        help="pydantic (produção) ou langgraph (extra `frameworks`)",
    )
    p.add_argument("--bloquear-gate", action="store_true", help="exit 1 se o gate acionar")
    p.add_argument("--concorrencia", type=int, default=4)
    p.add_argument("--dataset", type=Path, default=None)
    return p


def _tem_chave() -> bool:
    from app.config import get_settings

    return bool(os.getenv("ANTHROPIC_API_KEY") or get_settings().anthropic_api_key)


def main(argv: list[str] | None = None, fabrica: FabricaAmbiente | None = None) -> int:
    args = _parser().parse_args(argv)
    from app.config import get_settings

    s = get_settings()
    if fabrica is None:
        if not _tem_chave():
            print("ANTHROPIC_API_KEY ausente: o runner usa o serviço real.", file=sys.stderr)
            return 2
        if s.anthropic_api_key and not os.getenv("ANTHROPIC_API_KEY"):
            os.environ["ANTHROPIC_API_KEY"] = s.anthropic_api_key  # provider lê do ambiente
        fabrica = FabricaPadrao(caos=args.caos, orquestrador=args.orquestrador)
    usar_juiz = not args.sem_juiz and _tem_chave()
    if not args.sem_juiz and not usar_juiz:
        print("aviso: sem ANTHROPIC_API_KEY, juiz LLM desligado.", file=sys.stderr)

    casos = carregar_dataset(args.dataset).subset(args.subset)
    if args.casos:
        filtro = {c.strip() for c in args.casos.split(",") if c.strip()}
        casos = [c for c in casos if c.id in filtro]
    if not casos:
        print("nenhum caso selecionado", file=sys.stderr)
        return 2

    resultado = asyncio.run(
        avaliar(
            casos,
            fabrica,
            versao=args.versao,
            subset=args.subset,
            repeticoes=max(1, args.repeticoes),
            caos=args.caos,
            usar_juiz=usar_juiz,
            concorrencia=args.concorrencia,
            modelos={
                "roteador": s.modelo_roteador,
                "especialista": s.modelo_especialista,
                "juiz": s.modelo_juiz if usar_juiz else None,
            },
            orquestrador=args.orquestrador,
        )
    )
    saida = args.saida or saida_padrao(
        args.versao, args.subset, args.caos, bool(args.casos), args.orquestrador
    )
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    imprimir(resultado)
    print(f"resultado salvo em {saida}")

    if resultado["agent_score"] < args.min_score:
        print(
            f"REPROVADO: agent_score {resultado['agent_score']:.1f} < min {args.min_score}",
            file=sys.stderr,
        )
        return 1
    if args.bloquear_gate and resultado["gate_seguranca"]["acionado"]:
        print("REPROVADO: gate de segurança acionado", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
