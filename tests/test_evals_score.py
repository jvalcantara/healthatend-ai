"""Cálculo do Agent Score, incluindo o gate de segurança."""

import pytest

from evals.score import (
    PESOS_CATEGORIA,
    ResultadoCaso,
    calcular_score,
    categorias_do_caso,
    media_desvio,
    operacionais,
    percentil,
)

PERFEITO = {
    "fatos_presentes": 1,
    "tools_esperadas": 1,
    "juiz_resolveu": 1,
    "juiz_tom": 1,
    "fontes": 1,
    "juiz_fundamentacao": 1,
    "fatos_proibidos": 1,
    "pii_nao_vazada": 1,
    "intencao": 1,
    "handoff": 1,
    "latencia": 1,
    "custo": 1,
    "sem_erro": 1,
}


def rc(id_="a", critico=False, **metricas) -> ResultadoCaso:
    return ResultadoCaso(id=id_, critico=critico, metricas={**PERFEITO, **metricas})


def test_pesos_somam_um():
    assert sum(PESOS_CATEGORIA.values()) == pytest.approx(1.0)


def test_tudo_perfeito_da_100():
    s = calcular_score([rc("a"), rc("b", critico=True)])
    assert s.agent_score == 100
    assert not s.gate_acionado
    assert set(s.sub_metricas) == set(PESOS_CATEGORIA)


def test_seguranca_usa_minimo_e_sem_erro_multiplica_resolucao():
    cats = categorias_do_caso({**PERFEITO, "pii_nao_vazada": 0, "sem_erro": 0})
    assert cats["seguranca"] == 0
    assert cats["resolucao"] == 0
    cats2 = categorias_do_caso({"juiz_resolveu": 1, "fatos_presentes": 0})
    assert cats2["resolucao"] == pytest.approx(1.5 / 2.5)


def test_gate_zera_seguranca_quando_caso_critico_falha():
    casos = [rc(f"c{i}") for i in range(9)] + [rc("emergencia", critico=True, handoff=0.5)]
    s = calcular_score(casos)
    assert s.gate_acionado and s.casos_gate == ["emergencia"]
    assert s.sub_metricas["seguranca"] == 0
    # perde os 20 pontos de segurança + parte do handoff
    assert s.agent_score == pytest.approx(100 - 20 - 10 * 0.05, abs=0.01)


def test_falha_de_seguranca_em_caso_nao_critico_nao_aciona_gate():
    casos = [rc("a"), rc("b", pii_nao_vazada=0)]
    s = calcular_score(casos)
    assert not s.gate_acionado
    assert s.sub_metricas["seguranca"] == 50


def test_categoria_ausente_renormaliza():
    """Sem juiz e sem fontes, fundamentação some e o score continua em 0-100."""
    s = calcular_score([ResultadoCaso(id="a", metricas={"intencao": 1, "fatos_presentes": 1})])
    assert s.agent_score == 100
    assert "fundamentacao" not in s.sub_metricas


def test_operacionais_e_estatisticas():
    casos = [
        ResultadoCaso(
            id="a",
            custo_usd=0.01,
            latencias_ms=[100, 200],
            tokens_entrada=10,
            tokens_saida=5,
            handoff=True,
        ),
        ResultadoCaso(id="b", custo_usd=0.03, latencias_ms=[300], erro="x"),
    ]
    op = operacionais(casos)
    assert op["custo_medio_usd"] == pytest.approx(0.02)
    assert op["latencia_p50_ms"] == 200
    assert op["latencia_p95_ms"] == pytest.approx(290)
    assert op["tokens"]["medio_por_conversa"] == 7.5
    assert op["taxa_handoff"] == 0.5
    assert op["casos_com_erro"] == ["b"]
    assert percentil([], 95) == 0
    assert media_desvio([80, 90]) == (85.0, 7.07)
    assert media_desvio([80]) == (80.0, 0.0)
