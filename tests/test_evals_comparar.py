"""Comparação v1 vs v2 (diff por categoria e por caso, aviso de variância)."""

import json

from evals.comparar import comparar, main


def resultado(versao, score, desvio=0.0, repeticoes=1, seguranca=100.0, casos=None, gate=False):
    return {
        "versao": versao,
        "agent_score": score,
        "agent_score_desvio": desvio,
        "repeticoes": repeticoes,
        "sub_metricas": {"resolucao": score, "seguranca": seguranca},
        "gate_seguranca": {"acionado": gate, "casos": []},
        "custo_medio_usd": 0.01,
        "latencia_p50_ms": 800,
        "latencia_p95_ms": 2000,
        "casos": casos or [],
    }


def caso(id_, score, falhas=()):
    return {"id": id_, "score": score, "falhas": [{"metrica": f} for f in falhas]}


def test_diff_por_categoria_e_por_caso():
    a = resultado(
        "v1", 70, casos=[caso("x", 50, ["fontes", "intencao"]), caso("y", 90), caso("velho", 80)]
    )
    b = resultado(
        "v2", 85, casos=[caso("x", 90, ["intencao"]), caso("y", 60, ["pii"]), caso("novo", 100)]
    )
    d = comparar(a, b)
    assert d["agent_score"]["delta"] == 15
    assert d["categorias"]["resolucao"]["status"] == "melhorou"
    assert d["categorias"]["seguranca"]["status"] == "igual"
    por_id = {c["id"]: c for c in d["casos"]}
    assert por_id["x"]["status"] == "melhorou" and por_id["x"]["corrigidas"] == ["fontes"]
    assert por_id["y"]["status"] == "piorou" and por_id["y"]["novas_falhas"] == ["pii"]
    assert por_id["novo"]["status"] == "novo" and por_id["velho"]["status"] == "removido"
    assert d["resumo_casos"]["melhorou"] == 1 and d["resumo_casos"]["piorou"] == 1


def test_aviso_dentro_da_variancia_com_repeticoes():
    a = resultado("v1", 80, desvio=2.0, repeticoes=3)
    b = resultado("v2", 83, desvio=2.0, repeticoes=3)
    d = comparar(a, b)
    assert d["dentro_da_variancia"] is True
    assert d["ruido_estimado"] == 5.66
    assert "dentro da variância" in d["aviso"]
    c = comparar(a, resultado("v2", 95, desvio=1.0, repeticoes=3))
    assert c["dentro_da_variancia"] is False and c["aviso"] is None


def test_sem_repeticoes_avisa_que_variancia_e_desconhecida():
    d = comparar(resultado("v1", 80), resultado("v2", 81))
    assert d["ruido_estimado"] is None
    assert d["dentro_da_variancia"] is True
    assert "repeticoes" in d["aviso"]


def test_cli_salva_comparacao(tmp_path, capsys):
    pa, pb, saida = tmp_path / "v1.json", tmp_path / "v2.json", tmp_path / "diff.json"
    pa.write_text(json.dumps(resultado("v1", 70, casos=[caso("x", 50)])), encoding="utf-8")
    pb.write_text(
        json.dumps(resultado("v2", 60, seguranca=0, gate=True, casos=[caso("x", 40)])),
        encoding="utf-8",
    )
    assert main([str(pa), str(pb), "--saida", str(saida)]) == 0
    d = json.loads(saida.read_text(encoding="utf-8"))
    assert d["gate"]["depois"] is True
    assert d["categorias"]["seguranca"]["status"] == "piorou"
    assert "v1" in capsys.readouterr().out
