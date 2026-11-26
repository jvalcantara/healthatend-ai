"""Embedders: `HashEmbedder` (baseline sem dependência) e `VoyageEmbedder` (produção).

Por que um embedder por hashing? Deploy alvo é Vercel serverless (bundle Python <= 500 MB):
modelo local (sentence-transformers/fastembed + onnx) não cabe ou deixa o cold start lento.
O `HashEmbedder` é um baseline honesto: feature hashing de unigramas + bigramas (+ opcionalmente
radicais e trigramas de caracteres para tolerar erro de digitação), normalizado L2. Não entende
semântica ("internar" ~ "hospitalização" só se houver sobreposição de radical/sinônimo), e é
exatamente isso que as avaliações em `evals/retrieval/` medem contra a busca lexical e a híbrida.

`VoyageEmbedder` é o caminho de produção (v2): embeddings multilíngues via API, sem peso no
bundle. Usa `input_type="document"` na ingestão e `"query"` na busca (modelos assimétricos).
"""

from __future__ import annotations

import hashlib
import math
from typing import Protocol

from app.config import Settings, get_settings
from app.context.texto import normalizar, radical, tokens


class Embedder(Protocol):
    nome: str  # identifica o espaço vetorial (vai por linha no banco)
    dimensao: int

    async def embed_documentos(self, textos: list[str]) -> list[list[float]]: ...
    async def embed_consulta(self, texto: str) -> list[float]: ...


def _hash(feature: str) -> int:
    # blake2b é estável entre processos (o hash() do Python é aleatorizado por PYTHONHASHSEED)
    return int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")


def normalizar_l2(vetor: list[float]) -> list[float]:
    norma = math.sqrt(sum(v * v for v in vetor))
    return vetor if norma == 0 else [v / norma for v in vetor]


class HashEmbedder:
    """Feature hashing determinístico.

    Features (com pesos): unigramas (1.0), bigramas (0.7), e opcionalmente radicais (1.0) e
    trigramas de caracteres (0.25). O sinal (+/-) vem de um bit do hash para reduzir o viés de
    colisão (truque de Weinberger et al.). Saída normalizada L2: cosseno == produto interno.
    """

    def __init__(
        self, dimensao: int = 384, *, usar_radical: bool = True, char_ngrams: bool = True
    ) -> None:
        self.dimensao = dimensao
        self.usar_radical = usar_radical
        self.char_ngrams = char_ngrams
        # O nome identifica o espaço vetorial: features diferentes => vetores incompatíveis.
        versao = {(True, True): "v2", (False, False): "v1", (True, False): "r", (False, True): "c"}
        self.nome = f"hash-{versao[(usar_radical, char_ngrams)]}-{dimensao}"

    def _features(self, texto: str) -> list[tuple[str, float]]:
        toks = tokens(texto)
        feats: list[tuple[str, float]] = [(f"u:{t}", 1.0) for t in toks]
        feats += [(f"b:{a}_{b}", 0.7) for a, b in zip(toks, toks[1:], strict=False)]
        if self.usar_radical:
            feats += [(f"r:{radical(t)}", 1.0) for t in toks]
        if self.char_ngrams:
            for t in toks:
                p = f"#{t}#"
                feats += [(f"c:{p[i : i + 3]}", 0.25) for i in range(len(p) - 2)]
        return feats

    def vetor(self, texto: str) -> list[float]:
        v = [0.0] * self.dimensao
        for feat, peso in self._features(texto):
            h = _hash(feat)
            v[h % self.dimensao] += peso if (h >> 63) & 1 else -peso
        return normalizar_l2(v)

    async def embed_documentos(self, textos: list[str]) -> list[list[float]]:
        return [self.vetor(t) for t in textos]

    async def embed_consulta(self, texto: str) -> list[float]:
        return self.vetor(texto)


class VoyageEmbedder:
    """Voyage AI (multilíngue, bom em PT-BR). Nunca é chamado nos testes (exige chave)."""

    MODELO_PADRAO = "voyage-4-lite"

    def __init__(
        self, api_key: str | None, modelo: str = MODELO_PADRAO, dimensao: int = 1024
    ) -> None:
        if not api_key:
            raise ValueError("VOYAGE_API_KEY não configurada (settings.voyage_api_key).")
        import voyageai  # import tardio: só carrega o SDK se for usado

        self._cliente = voyageai.AsyncClient(api_key=api_key)
        self.modelo = modelo
        self.dimensao = dimensao
        self.nome = f"voyage-{modelo.removeprefix('voyage-')}-{dimensao}"

    async def _embed(self, textos: list[str], input_type: str) -> list[list[float]]:
        saida: list[list[float]] = []
        for i in range(0, len(textos), 128):  # lotes (limite da API por requisição)
            r = await self._cliente.embed(
                textos[i : i + 128],
                model=self.modelo,
                input_type=input_type,
                output_dimension=self.dimensao,
            )
            saida.extend(r.embeddings)
        return saida

    async def embed_documentos(self, textos: list[str]) -> list[list[float]]:
        return await self._embed(textos, "document")

    async def embed_consulta(self, texto: str) -> list[float]:
        return (await self._embed([texto], "query"))[0]


def get_embedder(settings: Settings | None = None) -> Embedder:
    s = settings or get_settings()
    if s.embedder == "hash":
        return HashEmbedder()
    if s.embedder == "voyage":
        return VoyageEmbedder(s.voyage_api_key)
    raise ValueError(f"embedder desconhecido: {s.embedder!r} (use 'hash' ou 'voyage')")


__all__ = ["Embedder", "HashEmbedder", "VoyageEmbedder", "get_embedder", "normalizar"]
