"""Avaliação de retrieval: recall@1, recall@4 e MRR para vetorial, lexical e híbrido.

Uso:
    uv run python -m evals.retrieval.run --embedder hash
    uv run python -m evals.retrieval.run --embedder hash --backend postgres   # requer banco
    uv run python -m evals.retrieval.run --embedder voyage                    # requer chave

Métricas (nível de SEÇÃO: um chunk é relevante se sua seção está em `esperado`):
- recall@k = |seções esperadas encontradas no top-k| / min(k, |esperado|)
- MRR      = média de 1 / posição do primeiro chunk relevante (0 se não aparece no top-10)

Configurações comparadas (ciclo v1 -> v2 medido):
- v1: texto cru do chunk, embedder só unigrama+bigrama, BM25 por palavra inteira, sem sinônimos.
- ablações: v1 + cada alavanca isolada, para saber QUAL mudança rendeu.
- v2: todas as alavancas (configuração padrão de produção, `CONFIG_PADRAO`).
Resultados por split (dev = usado para ajustar; holdout = nunca olhado durante o ajuste).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict, replace
from pathlib import Path

import yaml

from app.config import get_settings
from app.context.chunking import secao_do_id
from app.context.embeddings import Embedder, HashEmbedder, VoyageEmbedder
from app.context.rag import CONFIG_PADRAO, CONFIG_V1, ConfigBusca, RetrieverMemoria

DIR = Path(__file__).resolve().parent
DATASET = DIR / "dataset.yaml"
MODOS = ("vetorial", "lexical", "hibrido")


def carregar_dataset(caminho: Path = DATASET) -> list[dict]:
    return yaml.safe_load(caminho.read_text(encoding="utf-8"))["perguntas"]


def metricas_pergunta(ids: list[str], esperado: list[str]) -> dict[str, float]:
    secoes = [secao_do_id(i) for i in ids]
    esp = set(esperado)

    def recall(k: int) -> float:
        return len(esp & set(secoes[:k])) / min(k, len(esp))

    rr = next((1.0 / p for p, s in enumerate(secoes, start=1) if s in esp), 0.0)
    return {"recall@1": recall(1), "recall@4": recall(4), "mrr": rr}


def agregar(linhas: list[dict[str, float]]) -> dict[str, float]:
    if not linhas:
        return {}
    return {m: round(sum(x[m] for x in linhas) / len(linhas), 3) for m in linhas[0]}


async def avaliar(retriever, perguntas: list[dict]) -> dict:
    saida: dict = {}
    for modo in MODOS:
        por_split: dict[str, list] = {"dev": [], "holdout": []}
        falhas = []
        for p in perguntas:
            trechos = await retriever.buscar(p["pergunta"], k=10, modo=modo)
            m = metricas_pergunta([t.id for t in trechos], p["esperado"])
            por_split[p["split"]].append(m)
            if m["recall@4"] < 1:
                falhas.append({"id": p["id"], "top4": [secao_do_id(t.id) for t in trechos[:4]]})
        saida[modo] = {
            "todas": agregar(por_split["dev"] + por_split["holdout"]),
            "dev": agregar(por_split["dev"]),
            "holdout": agregar(por_split["holdout"]),
            "falhas_recall@4": falhas,
        }
    return saida


def variantes(embedder_nome: str, settings) -> list[tuple[str, Embedder, ConfigBusca]]:
    if embedder_nome == "voyage":
        emb = VoyageEmbedder(settings.voyage_api_key)
        return [("v1", emb, CONFIG_V1), ("v2", emb, CONFIG_PADRAO)]
    h1 = HashEmbedder(usar_radical=False, char_ngrams=False)
    h2 = HashEmbedder()
    return [
        ("v1", h1, CONFIG_V1),
        ("v1+cabecalho", h1, replace(CONFIG_V1, cabecalho_contextual=True)),
        ("v1+radical", HashEmbedder(char_ngrams=False), replace(CONFIG_V1, radical_lexical=True)),
        ("v1+char_ngrams", HashEmbedder(usar_radical=False), CONFIG_V1),
        ("v1+sinonimos", h1, replace(CONFIG_V1, expandir_sinonimos=True)),
        ("v2", h2, CONFIG_PADRAO),
    ]


async def principal(embedder_nome: str, backend: str, saida: Path | None) -> dict:
    s = get_settings()
    perguntas = carregar_dataset()
    resultado: dict = {"embedder": embedder_nome, "backend": backend, "n": len(perguntas)}
    for nome, emb, cfg in variantes(embedder_nome, s):
        if backend == "postgres":
            from app.context.rag import RetrieverPgvector
            from scripts.ingerir_manual import ingerir

            await ingerir(s.database_url, emb, config=cfg)
            r = RetrieverPgvector(s.database_url, emb, cfg)
        else:
            r = RetrieverMemoria(embedder=emb, config=cfg)
        metricas = await avaliar(r, perguntas)
        resultado[nome] = {"embedder": emb.nome, "config": asdict(cfg), **metricas}
        if backend == "postgres":
            await r.fechar()
    sufixo = "-pg" if backend == "postgres" else ""
    destino = saida or DIR / "resultados" / f"{embedder_nome}{sufixo}.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    return resultado


def imprimir(resultado: dict) -> None:
    print(f"embedder={resultado['embedder']} backend={resultado['backend']} n={resultado['n']}")
    print(f"{'variante':16} {'modo':9} | {'R@1':>5} {'R@4':>5} {'MRR':>5} | holdout R@1 R@4 MRR")
    for nome, v in resultado.items():
        if not isinstance(v, dict):
            continue
        for modo in MODOS:
            t, h = v[modo]["todas"], v[modo]["holdout"]
            print(
                f"{nome:16} {modo:9} | {t['recall@1']:5.3f} {t['recall@4']:5.3f} {t['mrr']:5.3f}"
                f" | {h['recall@1']:5.3f} {h['recall@4']:5.3f} {h['mrr']:5.3f}"
            )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--embedder", choices=["hash", "voyage"], default="hash")
    p.add_argument("--backend", choices=["memoria", "postgres"], default="memoria")
    p.add_argument("--saida", type=Path, default=None)
    a = p.parse_args()
    imprimir(asyncio.run(principal(a.embedder, a.backend, a.saida)))


if __name__ == "__main__":
    main()
