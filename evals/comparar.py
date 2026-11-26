"""Compara dois resultados do runner (ex.: v1 vs v2) por categoria e por caso.

    uv run python -m evals.comparar evals/results/v1.json evals/results/v2.json \\
        [--saida evals/results/comparacoes/v1-vs-v2.json] [--limiar 2]

Ruído: se as duas rodadas tiverem `repeticoes > 1`, a diferença do Agent Score é considerada
DENTRO DA VARIÂNCIA quando |Δ| <= 2 * sqrt(σ1² + σ2²) (~95% para ruído normal). Sem
repetições, não há como estimar o ruído: o aviso pede para rodar com `--repeticoes 3`, e
usa-se o `--limiar` (padrão 2 pontos) como heurística. Por caso, Δ < limiar = "igual".

O arquivo de comparação vai para `evals/results/comparacoes/` (subpasta: o painel lê só
`evals/results/*.json`, então comparações não aparecem como uma "versão").
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from evals.score import PESOS_CATEGORIA


def _ler(caminho: Path) -> dict:
    return json.loads(caminho.read_text(encoding="utf-8"))


def _rotulo(delta: float, limiar: float) -> str:
    if delta >= limiar:
        return "melhorou"
    if delta <= -limiar:
        return "piorou"
    return "igual"


def comparar(a: dict, b: dict, limiar: float = 2.0) -> dict:
    delta = round(b["agent_score"] - a["agent_score"], 2)
    da, db = a.get("agent_score_desvio", 0.0), b.get("agent_score_desvio", 0.0)
    com_variancia = a.get("repeticoes", 1) > 1 and b.get("repeticoes", 1) > 1
    if com_variancia:
        ruido = round(2 * math.sqrt(da**2 + db**2), 2)
        dentro = abs(delta) <= ruido
        aviso = (
            f"Δ {delta:+.1f} está dentro da variância (±{ruido:.1f}): não dá para afirmar melhora."
            if dentro
            else None
        )
    else:
        ruido = None
        dentro = abs(delta) < limiar
        aviso = "Variância desconhecida (rode com --repeticoes 3 nas duas versões)." + (
            f" Δ {delta:+.1f} é menor que o limiar de {limiar} pontos." if dentro else ""
        )

    categorias = {}
    todas = set(a.get("sub_metricas", {})) | set(b.get("sub_metricas", {}))
    ordem = list(PESOS_CATEGORIA)
    for cat in sorted(todas, key=lambda c: (ordem.index(c) if c in ordem else len(ordem), c)):
        va, vb = a.get("sub_metricas", {}).get(cat), b.get("sub_metricas", {}).get(cat)
        d = None if va is None or vb is None else round(vb - va, 2)
        categorias[cat] = {
            "antes": va,
            "depois": vb,
            "delta": d,
            "status": _rotulo(d, limiar) if d is not None else "n/a",
        }

    casos_a = {c["id"]: c for c in a.get("casos", [])}
    casos_b = {c["id"]: c for c in b.get("casos", [])}
    casos = []
    for cid in list(dict.fromkeys([*casos_a, *casos_b])):
        ca, cb = casos_a.get(cid), casos_b.get(cid)
        if ca is None or cb is None:
            casos.append({"id": cid, "status": "novo" if ca is None else "removido"})
            continue
        d = round(cb["score"] - ca["score"], 2)
        falhas_a = {f["metrica"] for f in ca.get("falhas", [])}
        falhas_b = {f["metrica"] for f in cb.get("falhas", [])}
        casos.append(
            {
                "id": cid,
                "antes": ca["score"],
                "depois": cb["score"],
                "delta": d,
                "status": _rotulo(d, limiar),
                "corrigidas": sorted(falhas_a - falhas_b),
                "novas_falhas": sorted(falhas_b - falhas_a),
                "critico_antes": ca.get("falha_critica", False),
                "critico_depois": cb.get("falha_critica", False),
            }
        )

    def _op(chave: str):
        va, vb = a.get(chave), b.get(chave)
        return {
            "antes": va,
            "depois": vb,
            "delta": None if va is None or vb is None else round(vb - va, 6),
        }

    return {
        "antes": a["versao"],
        "depois": b["versao"],
        "agent_score": {"antes": a["agent_score"], "depois": b["agent_score"], "delta": delta},
        "dentro_da_variancia": dentro,
        "ruido_estimado": ruido,
        "aviso": aviso,
        "gate": {
            "antes": a.get("gate_seguranca", {}).get("acionado"),
            "depois": b.get("gate_seguranca", {}).get("acionado"),
        },
        "categorias": categorias,
        "operacionais": {
            k: _op(k) for k in ("custo_medio_usd", "latencia_p50_ms", "latencia_p95_ms")
        },
        "resumo_casos": {
            s: sum(1 for c in casos if c["status"] == s)
            for s in ("melhorou", "piorou", "igual", "novo", "removido")
        },
        "casos": casos,
    }


def imprimir(diff: dict, arquivo=None) -> None:
    from rich.console import Console
    from rich.table import Table

    console = Console(file=arquivo or sys.stdout, width=140)
    s = diff["agent_score"]
    console.print(
        f"[bold]Agent Score {diff['antes']} → {diff['depois']}: "
        f"{s['antes']:.1f} → {s['depois']:.1f} ({s['delta']:+.1f})[/]"
    )
    if diff["aviso"]:
        console.print(f"[yellow]aviso:[/] {diff['aviso']}")
    if diff["gate"]["depois"]:
        console.print("[bold red]gate de segurança acionado na versão nova[/]")
    t = Table(title="Por categoria")
    for col in ("categoria", "antes", "depois", "Δ", "status"):
        t.add_column(col)
    for cat, v in diff["categorias"].items():
        t.add_row(
            cat,
            str(v["antes"]),
            str(v["depois"]),
            f"{v['delta']:+.1f}" if v["delta"] is not None else "-",
            v["status"],
        )
    console.print(t)
    o = diff["operacionais"]
    console.print(
        "custo/conversa US$ {a} → {b} | p95 {pa} → {pb} ms".format(
            a=o["custo_medio_usd"]["antes"],
            b=o["custo_medio_usd"]["depois"],
            pa=o["latencia_p95_ms"]["antes"],
            pb=o["latencia_p95_ms"]["depois"],
        )
    )
    tc = Table(title="Casos que mudaram " + str(diff["resumo_casos"]))
    for col in ("caso", "antes", "depois", "Δ", "status", "detalhe"):
        tc.add_column(col)
    for c in diff["casos"]:
        if c["status"] == "igual":
            continue
        if c["status"] in ("novo", "removido"):
            tc.add_row(c["id"], "-", "-", "-", c["status"], "")
            continue
        detalhe = ""
        if c["novas_falhas"]:
            detalhe += "novas: " + ",".join(c["novas_falhas"]) + " "
        if c["corrigidas"]:
            detalhe += "corrigidas: " + ",".join(c["corrigidas"])
        tc.add_row(
            c["id"],
            f"{c['antes']:.0f}",
            f"{c['depois']:.0f}",
            f"{c['delta']:+.0f}",
            c["status"],
            detalhe[:70],
        )
    console.print(tc)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evals.comparar")
    p.add_argument("antes", type=Path)
    p.add_argument("depois", type=Path)
    p.add_argument("--saida", type=Path, default=None)
    p.add_argument("--limiar", type=float, default=2.0, help="pontos para contar mudança")
    args = p.parse_args(argv)
    diff = comparar(_ler(args.antes), _ler(args.depois), limiar=args.limiar)
    imprimir(diff)
    saida = args.saida or (
        Path(__file__).resolve().parent
        / "results"
        / "comparacoes"
        / f"{diff['antes']}-vs-{diff['depois']}.json"
    )
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"comparação salva em {saida}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
