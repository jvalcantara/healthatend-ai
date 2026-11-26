"""Testes da camada web (app/main.py) com fakes via dependency_overrides. Sem LLM, sem rede."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts import Classificacao, Intencao, Metricas, RespostaAtendimento, TicketHumano
from app.main import app
from app.web import agent_score as mod_score
from app.web.deps import obter_repositorio, obter_servico, obter_settings
from app.web.seguranca import hash_visitante


class ServicoFake:
    def __init__(self, handoff: bool = False, falhar: bool = False):
        self.chamadas: list[tuple[str, str, str | None]] = []
        self.handoff = handoff
        self.falhar = falhar

    async def responder(self, conversa_id: str, texto_usuario: str, visitante: str | None = None):
        if self.falhar:
            raise RuntimeError("boom")
        self.chamadas.append((conversa_id, texto_usuario, visitante))
        ticket = None
        if self.handoff:
            ticket = TicketHumano(
                id="T-1",
                conversa_id=conversa_id,
                motivo="reclamação",
                prioridade="alta",
                resumo="x",
            )
        return RespostaAtendimento(
            conversa_id=conversa_id,
            texto="A carência para exames simples é de **30 dias**.",
            agente="cobertura",
            classificacao=Classificacao(intencao=Intencao.COBERTURA, confianca=0.9),
            fontes=["manual#3-carencias#0"],
            handoff=ticket,
            latencia_ms=420,
        )


class ServicoSemVisitante:
    """Implementação que segue só o contrato base (sem o parâmetro `visitante`)."""

    def __init__(self):
        self.chamadas = 0

    async def responder(self, conversa_id: str, texto_usuario: str):
        self.chamadas += 1
        return RespostaAtendimento(conversa_id=conversa_id, texto="ok", agente="roteador")


class RepoFake:
    def __init__(self, por_visitante: int = 0, total: int = 0):
        self.por_visitante = por_visitante
        self.total = total
        self.consultas: list[tuple[str | None, datetime | None]] = []

    async def contar_msgs(self, visitante: str | None = None, desde: datetime | None = None):
        self.consultas.append((visitante, desde))
        return self.por_visitante if visitante else self.total

    async def metricas(self) -> Metricas:
        return Metricas(conversas=3, mensagens=10, handoffs=1, intencoes={"agendar": 4})


def _settings(**kw) -> Settings:
    base = {"anthropic_api_key": "sk-teste", "limite_msgs_por_visitante": 5, "teto_diario_msgs": 50}
    base.update(kw)
    return Settings(_env_file=None, **base)


@pytest.fixture
def cliente():
    estado = {"servico": ServicoFake(), "repo": RepoFake(), "settings": _settings()}
    app.dependency_overrides[obter_servico] = lambda: estado["servico"]
    app.dependency_overrides[obter_repositorio] = lambda: estado["repo"]
    app.dependency_overrides[obter_settings] = lambda: estado["settings"]
    with TestClient(app) as c:
        c.estado = estado
        yield c
    app.dependency_overrides.clear()


# ------------------------------------------------------------------ chat
def test_chat_ok_gera_conversa_id_e_passa_visitante(cliente):
    r = cliente.post("/api/chat", json={"mensagem": "  carência de exames?  "})
    assert r.status_code == 200
    d = r.json()
    assert d["texto"].startswith("A carência")
    assert d["fontes"] == ["manual#3-carencias#0"]
    assert d["modo_demo"] is False and d["limite_atingido"] is False
    assert len(d["conversa_id"]) >= 16
    conversa, texto, visitante = cliente.estado["servico"].chamadas[0]
    assert conversa == d["conversa_id"]
    assert texto == "carência de exames?"  # aparado
    assert visitante and visitante.startswith("v_")


def test_chat_mantem_conversa_id(cliente):
    r = cliente.post("/api/chat", json={"conversa_id": "abc-123", "mensagem": "oi"})
    assert r.json()["conversa_id"] == "abc-123"


def test_chat_handoff_vem_na_resposta(cliente):
    cliente.estado["servico"] = ServicoFake(handoff=True)
    d = cliente.post("/api/chat", json={"mensagem": "quero reclamar"}).json()
    assert d["handoff"]["prioridade"] == "alta"


def test_chat_servico_sem_parametro_visitante(cliente):
    s = ServicoSemVisitante()
    cliente.estado["servico"] = s
    assert cliente.post("/api/chat", json={"mensagem": "oi"}).status_code == 200
    assert s.chamadas == 1


@pytest.mark.parametrize(
    "corpo",
    [
        {"mensagem": ""},
        {"mensagem": "   "},
        {"mensagem": "x" * 1001},
        {"mensagem": "oi", "conversa_id": "../../etc"},
        {},
    ],
)
def test_chat_valida_entrada(cliente, corpo):
    assert cliente.post("/api/chat", json=corpo).status_code == 422
    assert cliente.estado["servico"].chamadas == []


def test_chat_rate_limit_por_visitante(cliente):
    cliente.estado["repo"] = RepoFake(por_visitante=5, total=5)
    r = cliente.post("/api/chat", json={"mensagem": "oi"})
    assert r.status_code == 429
    d = r.json()
    assert d["limite_atingido"] is True and d["tipo_limite"] == "visitante"
    assert cliente.estado["servico"].chamadas == []
    # a contagem é do dia: `desde` é meia-noite de hoje
    _, desde = cliente.estado["repo"].consultas[-1]
    assert desde.hour == 0 and desde.date() == datetime.now().date()


def test_chat_teto_diario_global(cliente):
    cliente.estado["repo"] = RepoFake(por_visitante=0, total=50)
    r = cliente.post("/api/chat", json={"mensagem": "oi"})
    assert r.status_code == 429
    assert r.json()["tipo_limite"] == "global"
    assert "limite" in r.json()["texto"]


def test_chat_abaixo_do_limite_passa(cliente):
    cliente.estado["repo"] = RepoFake(por_visitante=4, total=49)
    assert cliente.post("/api/chat", json={"mensagem": "oi"}).status_code == 200


def test_chat_modo_demonstracao_sem_chave(cliente):
    cliente.estado["settings"] = _settings(anthropic_api_key=None)
    r = cliente.post("/api/chat", json={"mensagem": "oi"})
    assert r.status_code == 200
    d = r.json()
    assert d["modo_demo"] is True and d["agente"] == "demo"
    assert "modo demonstração" in d["texto"]
    assert cliente.estado["servico"].chamadas == []


def test_emergencia_atendida_mesmo_em_modo_demonstracao(cliente):
    """Segurança primeiro: sem chave de LLM, emergência ainda recebe a orientação."""
    cliente.estado["settings"] = _settings(anthropic_api_key=None)
    r = cliente.post("/api/chat", json={"mensagem": "estou com dor forte no peito"})
    assert r.status_code == 200
    d = r.json()
    assert d["agente"] == "guardrail"
    assert "192" in d["texto"]


def test_emergencia_ignora_limite_de_custo(cliente):
    """Limite de mensagens nunca bloqueia emergência (vai direto ao serviço)."""
    cliente.estado["repo"] = RepoFake(por_visitante=999, total=999)
    r = cliente.post("/api/chat", json={"mensagem": "minha mãe desmaiou e não acorda"})
    assert r.status_code == 200
    assert len(cliente.estado["servico"].chamadas) == 1


def test_emergencia_com_servico_fora_usa_resposta_fixa(cliente):
    cliente.estado["servico"] = ServicoFake(falhar=True)
    r = cliente.post("/api/chat", json={"mensagem": "quero me matar"})
    assert r.status_code == 200
    assert "188" in r.json()["texto"]


def test_chat_erro_do_servico_e_amigavel(cliente):
    cliente.estado["servico"] = ServicoFake(falhar=True)
    r = cliente.post("/api/chat", json={"mensagem": "oi"})
    assert r.status_code == 503
    assert "192" in r.json()["texto"]


def test_visitante_hash_estavel_e_anonimo():
    a = hash_visitante("1.2.3.4", "UA", sal="s")
    assert a == hash_visitante("1.2.3.4", "UA", sal="s")
    assert a != hash_visitante("1.2.3.5", "UA", sal="s")
    assert a != hash_visitante("1.2.3.4", "UA", sal="outro")
    assert "1.2.3.4" not in a


def test_visitante_usa_x_forwarded_for(cliente):
    cliente.post(
        "/api/chat", json={"mensagem": "a"}, headers={"x-forwarded-for": "9.9.9.9, 10.0.0.1"}
    )
    cliente.post("/api/chat", json={"mensagem": "b"}, headers={"x-forwarded-for": "8.8.8.8"})
    v1, v2 = (c[2] for c in cliente.estado["servico"].chamadas)
    assert v1 != v2


# ------------------------------------------------------------------ métricas / score / health
def test_metricas(cliente):
    r = cliente.get("/api/metricas")
    assert r.status_code == 200
    assert r.json()["conversas"] == 3 and r.json()["intencoes"] == {"agendar": 4}
    assert r.headers["cache-control"] == "no-store"


def test_health(cliente):
    d = cliente.get("/api/health").json()
    assert d["status"] == "ok" and d["modo_demo"] is False


def test_agent_score_sem_arquivos(cliente, tmp_path, monkeypatch):
    monkeypatch.setattr(mod_score, "DIR_RESULTADOS", tmp_path / "nao-existe")
    d = cliente.get("/api/agent-score").json()
    assert d == {"versoes": [], "fonte": "evals/results", "disponivel": False}


def test_agent_score_formatos_flexiveis(tmp_path):
    (tmp_path / "v1.json").write_text(
        json.dumps(
            {
                "versao": "v1",
                "data": "2026-11-20",
                "agent_score": 0.62,
                "metricas": {"intencao": 0.8},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "hist.json").write_text(
        json.dumps(
            {"versoes": [{"nome": "v2", "score": 81.5, "sub_metricas": {"tool": {"valor": 90}}}]}
        ),
        encoding="utf-8",
    )
    (tmp_path / "lixo.json").write_text("{nao é json", encoding="utf-8")
    (tmp_path / "sem_score.json").write_text('{"foo": 1}', encoding="utf-8")
    r = mod_score.carregar_agent_score(tmp_path)
    assert r.disponivel
    por_nome = {v.nome: v for v in r.versoes}
    assert por_nome["v1"].score == 62.0 and por_nome["v1"].sub_metricas == {"intencao": 80.0}
    assert por_nome["v2"].score == 81.5 and por_nome["v2"].sub_metricas == {"tool": 90.0}
    assert set(por_nome) == {"v1", "v2"}


# ------------------------------------------------------------------ páginas, legado, segurança
def test_paginas_html(cliente):
    for rota, trecho in [("/", "Atendimento que"), ("/painel", "Agent Score")]:
        r = cliente.get(rota)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/html")
        assert trecho in r.text
        assert "KHAL" not in r.text.upper()


def test_assets_e_path_traversal(cliente):
    assert cliente.get("/assets/chat.js").status_code == 200
    assert cliente.get("/assets/base.css").headers["content-type"].startswith("text/css")
    assert cliente.get("/assets/../main.py").status_code == 404
    assert cliente.get("/assets/%2e%2e/%2e%2e/app/main.py").status_code == 404
    assert cliente.get("/assets/nao-existe.js").status_code == 404


def test_legado_montado(cliente):
    r = cliente.get("/legado/status")
    assert r.status_code == 200
    assert "SISAG" in r.text


def test_headers_de_seguranca(cliente):
    r = cliente.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_cors_restrito(cliente):
    r = cliente.options(
        "/api/chat",
        headers={"Origin": "https://malicioso.example", "Access-Control-Request-Method": "POST"},
    )
    assert r.headers.get("access-control-allow-origin") != "https://malicioso.example"


def test_agent_score_formato_canonico_do_evals(tmp_path):
    # schema do EVALS: tudo em 0-100, inclusive valores baixos (seguranca zerada pelo gate)
    (tmp_path / "v1.json").write_text(
        json.dumps(
            {
                "schema": "healthatend.evals.resultado/1",
                "versao": "v1",
                "data": "2026-11-25T10:00:00-03:00",
                "n_casos": 30,
                "agent_score": 0.8,
                "sub_metricas": {"resolucao": 1.0, "seguranca": 0.0},
                "casos": [],
            }
        ),
        encoding="utf-8",
    )
    v = mod_score.carregar_agent_score(tmp_path).versoes[0]
    assert v.score == 0.8 and v.sub_metricas == {"resolucao": 1.0, "seguranca": 0.0}
    assert v.n_casos == 30
