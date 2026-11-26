"""Testes do contexto (chunking, embeddings, RAG em memória, CAG, métricas de retrieval)."""

from __future__ import annotations

import math

import pytest

from app.config import Settings
from app.context.cag import contexto_estatico_cobertura, ids_estaticos, regras_atendimento
from app.context.chunking import chunk_manual, chunk_markdown, secao_do_id
from app.context.embeddings import HashEmbedder, VoyageEmbedder, get_embedder
from app.context.rag import CONFIG_V1, RetrieverMemoria, get_retriever, rrf, tsquery_ou
from app.context.texto import expandir_consulta, normalizar, radical, tokens
from app.contracts import Retriever, Trecho
from evals.retrieval.run import carregar_dataset, metricas_pergunta


# ------------------------------------------------------------------ chunking
def test_chunks_tem_ids_estaveis_e_secoes_legiveis():
    chunks = chunk_manual()
    ids = [c.id for c in chunks]
    assert len(ids) == len(set(ids))
    assert "manual#3-carencias#0" in ids
    assert "manual#2.1-plano-essencial#0" in ids
    assert [c.id for c in chunk_manual()] == ids  # determinístico
    essencial = next(c for c in chunks if c.numero == "2.1")
    assert essencial.secao == "2.1 Plano Essencial"
    assert essencial.caminho == ("2. Planos disponíveis", "2.1 Plano Essencial")
    assert "Planos disponíveis" in essencial.texto_indexavel()


def test_tabela_de_carencias_fica_inteira_mesmo_com_alvo_pequeno():
    for c in chunk_manual(tamanho_alvo=200, overlap=50):
        linhas_tabela = [linha for linha in c.texto.splitlines() if linha.startswith("|")]
        if linhas_tabela:
            assert linhas_tabela[0].startswith("| Cobertura")  # cabeçalho junto
            assert len(linhas_tabela) == 11  # cabeçalho + separador + 9 linhas


def test_chunk_nao_mistura_secoes_e_aplica_overlap():
    md = "## 1. A\n\n" + "\n\n".join(f"Parágrafo {i} " + "x" * 80 for i in range(6))
    md += "\n\n## 2. B\n\nTexto da B."
    chunks = chunk_markdown(md, tamanho_alvo=250, overlap=100)
    secao_a = [c for c in chunks if c.numero == "1"]
    assert len(secao_a) > 1
    assert all("Texto da B" not in c.texto for c in secao_a)
    # overlap: o último parágrafo de um chunk reaparece no início do seguinte
    ultimo = secao_a[0].texto.split("\n\n")[-1]
    assert secao_a[1].texto.startswith(ultimo)
    assert [c.id for c in chunks][-1] == "manual#2-b#0"


def test_secao_do_id():
    assert secao_do_id("manual#3-carencias#0") == "3"
    assert secao_do_id("manual#2.1-plano-essencial#1") == "2.1"


# ------------------------------------------------------------------ texto
def test_normalizacao_e_coloquial():
    assert normalizar("Carência é ÚTIL!") == "carencia e util"
    assert "quanto" in tokens("qto tempo demora")
    assert "voce" not in tokens("vc pode")  # corrigido e removido como stopword
    assert radical("internação") == radical("internar") == "intern"
    assert "odonto" in expandir_consulta("tem dentista?")


# ------------------------------------------------------------------ embeddings
async def test_hash_embedder_deterministico_normalizado():
    e = HashEmbedder()
    v1 = await e.embed_consulta("carência para consultas")
    v2 = (await e.embed_documentos(["carência para consultas"]))[0]
    assert v1 == v2 == HashEmbedder().vetor("carência para consultas")
    assert len(v1) == 384 == e.dimensao
    assert math.isclose(math.sqrt(sum(x * x for x in v1)), 1.0, rel_tol=1e-9)
    assert e.nome == "hash-v2-384"
    assert HashEmbedder(usar_radical=False, char_ngrams=False).nome == "hash-v1-384"


async def test_hash_embedder_similaridade_faz_sentido():
    e = HashEmbedder()

    def cos(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    q = e.vetor("quanto tempo de carência para consultas")
    perto = e.vetor("Consultas eletivas: carência de 30 dias")
    longe = e.vetor("Ouvidoria para reclamações")
    assert cos(q, perto) > cos(q, longe)
    # tolera erro de digitação (trigramas de caractere + radical)
    assert cos(e.vetor("carensia"), e.vetor("carência")) > 0.3


def test_voyage_exige_chave_e_fabrica():
    with pytest.raises(ValueError):
        VoyageEmbedder(api_key=None)
    with pytest.raises(ValueError):
        get_embedder(Settings(embedder="voyage", voyage_api_key=None))
    with pytest.raises(ValueError):
        get_embedder(Settings(embedder="xpto"))
    assert isinstance(get_embedder(Settings(embedder="hash")), HashEmbedder)


# ------------------------------------------------------------------ RAG em memória
def test_rrf_combina_rankings():
    r = rrf([["a", "b", "c"], ["b", "c", "d"]], k=60)
    assert [i for i, _ in r][:2] == ["b", "c"]  # aparecem nos dois rankings
    assert {i for i, _ in r} == {"a", "b", "c", "d"}


def test_tsquery_ou():
    assert tsquery_ou("Qual a carência do plano?") == "carencia | plano"
    assert tsquery_ou("e o a") == ""


@pytest.fixture(scope="module")
def retriever() -> RetrieverMemoria:
    return RetrieverMemoria(embedder=HashEmbedder())


@pytest.mark.parametrize(
    ("pergunta", "secao"),
    [
        ("qual a carência para exames de alta complexidade?", "3"),
        ("como pedir reembolso de consulta fora da rede", "7"),
        ("quais os horários da central telefônica", "11"),
        ("o odonto cobre implante?", "2.3"),
        ("minha mãe tem plano essencial, ela pode internar?", "2"),
        ("qto tempo demora pra sair o exame de sangue", "5"),
        ("posso incluir meu filho como dependente?", "9"),
    ],
)
async def test_retriever_memoria_acha_secao_certa(retriever, pergunta, secao):
    trechos = await retriever.buscar(pergunta, k=4)
    assert trechos and all(isinstance(t, Trecho) for t in trechos)
    assert secao_do_id(trechos[0].id).startswith(secao)
    assert trechos[0].score >= trechos[-1].score


@pytest.mark.parametrize("modo", ["vetorial", "lexical", "hibrido"])
async def test_modos_de_busca(retriever, modo):
    trechos = await retriever.buscar("carência para tomografia", k=3, modo=modo)
    assert len(trechos) == 3
    # todo modo traz a seção no top-2; só a híbrida garante o top-1 (lexical cai no 2.2,
    # que também cita tomografia: exatamente o tipo de caso que a fusão resolve)
    assert "3" in [secao_do_id(t.id) for t in trechos[:2]]
    if modo == "hibrido":
        assert secao_do_id(trechos[0].id) == "3"


async def test_v1_tambem_funciona_e_get_retriever_cacheia():
    h1 = HashEmbedder(usar_radical=False, char_ngrams=False)
    r = RetrieverMemoria(embedder=h1, config=CONFIG_V1)
    assert await r.buscar("reembolso", k=2)
    s = Settings(storage="memoria", embedder="hash")
    r1, r2 = get_retriever(s), get_retriever(s)
    assert r1 is r2
    implementacao: Retriever = r1  # checagem estática (mypy/pyright) do Protocol
    assert callable(implementacao.buscar)


# ------------------------------------------------------------------ CAG
def test_cag_regras_e_contexto_estatico():
    regras = regras_atendimento()
    assert "192" in regras and regras is regras_atendimento()  # cacheado
    estatico = contexto_estatico_cobertura()
    assert "| Urgência e emergência | 24 horas |" in estatico
    assert "Central telefônica" in estatico
    assert "Reembolso" not in estatico  # reembolso fica no RAG
    assert "[manual#3-carencias#0]" in estatico
    assert "manual#3-carencias#0" in ids_estaticos()
    assert len(estatico) < 6000  # pequeno o bastante para CAG


# ------------------------------------------------------------------ métricas
def test_metricas_e_dataset():
    m = metricas_pergunta(["manual#7-x#0", "manual#3-carencias#0"], ["3"])
    assert m == {"recall@1": 0.0, "recall@4": 1.0, "mrr": 0.5}
    dataset = carregar_dataset()
    assert len(dataset) >= 30
    assert {p["split"] for p in dataset} == {"dev", "holdout"}
    secoes = {c.numero for c in chunk_manual()}
    assert all(set(p["esperado"]) <= secoes for p in dataset)
