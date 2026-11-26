"""RAG sobre o manual do beneficiário: busca HÍBRIDA (vetorial + lexical) com RRF.

Por que híbrida? Pergunta de paciente mistura dois tipos de sinal:
- termos exatos que o manual usa ("carência", "reembolso", "Odonto+", "VS-000000000"): a busca
  lexical (full-text 'portuguese' no Postgres / BM25 em memória) é imbatível aqui;
- paráfrase e linguagem coloquial ("ela pode internar?", "qto tempo demora"): a vetorial ajuda.
Reciprocal Rank Fusion (RRF) combina os dois rankings sem precisar calibrar escalas de score
diferentes (cosseno vs ts_rank): score(d) = soma 1 / (k + posição_d). Ver evals/retrieval/.

Implementações do Protocol `app.contracts.Retriever`:
- `RetrieverMemoria`: índice em memória (puro Python), carregado do manual na 1a busca e
  cacheado no módulo. Usado nos testes e no modo `storage=memoria`.
- `RetrieverPgvector`: Postgres + pgvector (Supabase em produção), uma única query SQL com CTEs.

Uso: `retriever = get_retriever(); trechos = await retriever.buscar("tem carência pra dentista?")`.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from app.config import Settings, get_settings
from app.context.chunking import Chunk, chunk_manual
from app.context.embeddings import Embedder, get_embedder
from app.context.texto import expandir_consulta, normalizar, radical, tokens
from app.contracts import Trecho

Modo = Literal["hibrido", "vetorial", "lexical"]


@dataclass(frozen=True)
class ConfigBusca:
    """Botões do pipeline de retrieval (os mesmos que a avaliação v1 -> v2 mexe)."""

    cabecalho_contextual: bool = True  # indexa "seção-mãe > seção" junto com o texto
    expandir_sinonimos: bool = True  # expande a consulta com o vocabulário do manual
    radical_lexical: bool = True  # BM25 em memória usa radicais (Postgres usa Snowball)
    rrf_k: int = 60  # constante do RRF (60 é o valor do artigo original)
    candidatos: int = 20  # top-N de cada ranking que entra na fusão


CONFIG_V1 = ConfigBusca(cabecalho_contextual=False, expandir_sinonimos=False, radical_lexical=False)
CONFIG_PADRAO = ConfigBusca()


def rrf(rankings: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion: recebe listas de ids ordenadas, devolve (id, score) ordenado."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for pos, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + pos)
    return sorted(scores.items(), key=lambda x: (-x[1], x[0]))


def texto_busca(chunk: Chunk, config: ConfigBusca) -> str:
    return normalizar(chunk.texto_indexavel(config.cabecalho_contextual))


def preparar_consulta(consulta: str, config: ConfigBusca) -> str:
    return expandir_consulta(consulta) if config.expandir_sinonimos else consulta


class _BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.2, b: float = 0.75) -> None:
        self.docs = [Counter(d) for d in docs]
        self.tamanhos = [len(d) for d in docs]
        self.media = sum(self.tamanhos) / max(len(docs), 1)
        n = len(docs)
        df = Counter(t for d in self.docs for t in d)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, consulta: list[str]) -> list[float]:
        saida = []
        for doc, tam in zip(self.docs, self.tamanhos, strict=True):
            s = 0.0
            for t in set(consulta):
                tf = doc.get(t, 0)
                if tf:
                    norm = self.k1 * (1 - self.b + self.b * tam / self.media)
                    s += self.idf[t] * tf * (self.k1 + 1) / (tf + norm)
            saida.append(s)
        return saida


class RetrieverMemoria:
    def __init__(
        self,
        chunks: list[Chunk] | None = None,
        embedder: Embedder | None = None,
        config: ConfigBusca = CONFIG_PADRAO,
        modo: Modo = "hibrido",
    ) -> None:
        self.chunks = chunks if chunks is not None else chunk_manual()
        self.embedder = embedder or get_embedder()
        self.config = config
        self.modo = modo
        self._vetores: list[list[float]] | None = None
        self._bm25 = _BM25([self._termos(texto_busca(c, config)) for c in self.chunks])

    def _termos(self, texto: str) -> list[str]:
        toks = tokens(texto)
        return [radical(t) for t in toks] if self.config.radical_lexical else toks

    async def _garantir_vetores(self) -> list[list[float]]:
        if self._vetores is None:
            textos = [c.texto_indexavel(self.config.cabecalho_contextual) for c in self.chunks]
            self._vetores = await self.embedder.embed_documentos(textos)
        return self._vetores

    async def ranking_vetorial(self, consulta: str) -> list[tuple[int, float]]:
        vetores = await self._garantir_vetores()
        q = await self.embedder.embed_consulta(preparar_consulta(consulta, self.config))
        sims = [(i, sum(a * b for a, b in zip(q, v, strict=True))) for i, v in enumerate(vetores)]
        return sorted(sims, key=lambda x: -x[1])[: self.config.candidatos]

    def ranking_lexical(self, consulta: str) -> list[tuple[int, float]]:
        termos = self._termos(preparar_consulta(consulta, self.config))
        scores = self._bm25.scores(termos)
        pares = [(i, s) for i, s in enumerate(scores) if s > 0]
        return sorted(pares, key=lambda x: -x[1])[: self.config.candidatos]

    async def buscar(self, consulta: str, k: int = 4, modo: Modo | None = None) -> list[Trecho]:
        modo = modo or self.modo
        if modo == "vetorial":
            resultado = await self.ranking_vetorial(consulta)
        elif modo == "lexical":
            resultado = self.ranking_lexical(consulta)
        else:
            vet = [self.chunks[i].id for i, _ in await self.ranking_vetorial(consulta)]
            lex = [self.chunks[i].id for i, _ in self.ranking_lexical(consulta)]
            pos = {c.id: i for i, c in enumerate(self.chunks)}
            resultado = [(pos[i], s) for i, s in rrf([vet, lex], self.config.rrf_k)]
        return [_trecho(self.chunks[i], s) for i, s in resultado[:k]]


def _trecho(chunk: Chunk, score: float) -> Trecho:
    return Trecho(id=chunk.id, secao=chunk.secao, texto=chunk.texto, score=round(score, 6))


# ---------------------------------------------------------------- Postgres + pgvector
_NOME_SEGURO = re.compile(r"^[a-z0-9.\-]+$")

_SQL_HIBRIDO = """
WITH vetorial AS (
    SELECT id, row_number() OVER (ORDER BY embedding::vector({dim}) <=> $1::vector({dim})) AS pos
    FROM rag_chunks
    WHERE embedder = '{embedder}'
    ORDER BY embedding::vector({dim}) <=> $1::vector({dim})
    LIMIT $3
),
lexical AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q) DESC, id) AS pos
    FROM rag_chunks, to_tsquery('portuguese', $2) AS q
    WHERE embedder = '{embedder}' AND tsv @@ q
    ORDER BY ts_rank_cd(tsv, q) DESC, id
    LIMIT $3
),
fusao AS (
    SELECT id,
           coalesce($4 * 1.0 / ($5 + v.pos), 0) + coalesce($6 * 1.0 / ($5 + l.pos), 0) AS score
    FROM vetorial v FULL OUTER JOIN lexical l USING (id)
)
SELECT c.id, c.secao, c.texto, f.score
FROM fusao f JOIN rag_chunks c ON c.embedder = '{embedder}' AND c.id = f.id
ORDER BY f.score DESC, c.id
LIMIT $7
"""


def tsquery_ou(consulta: str) -> str:
    """Termos normalizados unidos por OR (`|`): pergunta coloquial raramente tem TODOS os termos
    do manual, então AND (plainto/websearch_to_tsquery) zeraria quase tudo."""
    termos = dict.fromkeys(t for t in tokens(consulta) if len(t) > 1)
    return " | ".join(termos)


def vetor_literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


class RetrieverPgvector:
    def __init__(
        self,
        database_url: str,
        embedder: Embedder | None = None,
        config: ConfigBusca = CONFIG_PADRAO,
        modo: Modo = "hibrido",
    ) -> None:
        self.database_url = database_url
        self.embedder = embedder or get_embedder()
        if not _NOME_SEGURO.match(self.embedder.nome):
            raise ValueError(f"nome de embedder inválido: {self.embedder.nome!r}")
        self.config = config
        self.modo = modo
        self._pool = None

    async def _conexao(self):
        # Pool COMPARTILHADO do processo (INFRA, app/storage/pool.py): o mesmo do repositório
        # e do legado. Pequeno, preguiçoso, statement_cache_size=0 (pooler do Supabase em
        # transaction mode) e recriado se o event loop mudar.
        if self._pool is None:
            from app.storage.pool import pool_compartilhado

            self._pool = pool_compartilhado(self.database_url)
        return await self._pool.obter()

    async def fechar(self) -> None:
        if self._pool is not None:
            await self._pool.fechar()
            self._pool = None

    async def buscar(self, consulta: str, k: int = 4, modo: Modo | None = None) -> list[Trecho]:
        modo = modo or self.modo
        consulta_exp = preparar_consulta(consulta, self.config)
        q_vet = await self.embedder.embed_consulta(consulta_exp)
        q_lex = tsquery_ou(consulta_exp) or "zzzvazio"
        peso_vet = 0.0 if modo == "lexical" else 1.0
        peso_lex = 0.0 if modo == "vetorial" else 1.0
        sql = _SQL_HIBRIDO.format(dim=self.embedder.dimensao, embedder=self.embedder.nome)
        pool = await self._conexao()
        async with pool.acquire() as con:
            linhas = await con.fetch(
                sql,
                vetor_literal(q_vet),
                q_lex,
                self.config.candidatos,
                peso_vet,
                self.config.rrf_k,
                peso_lex,
                k,
            )
        return [
            Trecho(id=r["id"], secao=r["secao"], texto=r["texto"], score=float(r["score"]))
            for r in linhas
            if r["score"] > 0
        ]


# ---------------------------------------------------------------- fábrica
_CACHE_MEMORIA: dict[str, RetrieverMemoria] = {}
_CACHE_PG: dict[tuple[str, str], RetrieverPgvector] = {}


def get_retriever(settings: Settings | None = None) -> RetrieverMemoria | RetrieverPgvector:
    """Escolhe a implementação por `settings.storage` ("memoria" | "postgres").

    O índice em memória é construído uma vez por processo (cache de módulo): numa função
    serverless "quente" a 2a requisição em diante não recalcula nada.
    """
    s = settings or get_settings()
    embedder = get_embedder(s)
    if s.storage == "postgres":
        chave = (s.database_url, embedder.nome)
        if chave not in _CACHE_PG:
            _CACHE_PG[chave] = RetrieverPgvector(s.database_url, embedder)
        return _CACHE_PG[chave]
    if embedder.nome not in _CACHE_MEMORIA:
        _CACHE_MEMORIA[embedder.nome] = RetrieverMemoria(embedder=embedder)
    return _CACHE_MEMORIA[embedder.nome]
