"""Testes da camada web (app/main.py) com fakes via dependency_overrides. Sem LLM, sem rede."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts import (
    Classificacao,
    Intencao,
    Mensagem,
    Metricas,
    Papel,
    RespostaAtendimento,
    TicketHumano,
)
from app.main import VISITANTE_EMERGENCIA, app, legado_publico_habilitado, montar_legado
from app.relogio import FUSO
from app.web import agent_score as mod_score
from app.web.deps import obter_repositorio, obter_servico, obter_settings
from app.web.seguranca import hash_visitante


class ServicoFake:
    def __init__(self, handoff: bool = False, falhar: bool = False, prioridade: str = "alta"):
        self.chamadas: list[tuple[str, str, str | None]] = []
        self.handoff = handoff
        self.falhar = falhar
        self.prioridade = prioridade

    async def responder(self, conversa_id: str, texto_usuario: str, visitante: str | None = None):
        if self.falhar:
            raise RuntimeError("boom")
        self.chamadas.append((conversa_id, texto_usuario, visitante))
        ticket = None
        if self.handoff:
            ticket = TicketHumano(
                id="T-1",
                conversa_id=conversa_id,
                motivo="emergencia:autolesao",
                prioridade=self.prioridade,
                resumo="RESUMO-INTERNO [CPF_1]",
            )
        return RespostaAtendimento(
            conversa_id=conversa_id,
            texto="A carência para exames simples é de **30 dias**.",
            agente="cobertura",
            classificacao=Classificacao(
                intencao=Intencao.COBERTURA, confianca=0.9, justificativa="JUSTIFICATIVA-INTERNA"
            ),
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
    def __init__(
        self,
        por_visitante: int = 0,
        total: int = 0,
        emergencias: int = 0,
        na_conversa: int = 0,
        retencao: bool = True,
    ):
        self.por_visitante = por_visitante
        self.total = total
        self.emergencias = emergencias
        self.na_conversa = na_conversa
        self.consultas: list[tuple[str | None, datetime | None]] = []
        self.retencoes = 0
        if not retencao:
            self.aplicar_retencao = None

    async def contar_msgs(self, visitante: str | None = None, desde: datetime | None = None):
        self.consultas.append((visitante, desde))
        if visitante == VISITANTE_EMERGENCIA:
            return self.emergencias
        return self.por_visitante if visitante else self.total

    async def historico(self, conversa_id: str, limite: int = 20):
        msgs = []
        for _ in range(self.na_conversa):
            msgs.append(Mensagem(conversa_id=conversa_id, papel=Papel.USUARIO, texto="x"))
            msgs.append(Mensagem(conversa_id=conversa_id, papel=Papel.ASSISTENTE, texto="y"))
        return msgs[-limite:]

    async def aplicar_retencao(self, dias_mensagens: int = 90) -> dict[str, int]:
        self.retencoes += 1
        return {"cofre": 2, "mensagens": 5, "tickets": 1}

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
    cid = cliente.post("/api/chat", json={"mensagem": "oi"}).json()["conversa_id"]
    r = cliente.post("/api/chat", json={"conversa_id": cid, "mensagem": "oi de novo"})
    assert r.json()["conversa_id"] == cid


def test_chat_nao_aceita_conversa_inventada_nem_de_outro_visitante(cliente):
    r = cliente.post("/api/chat", json={"conversa_id": "abc-123", "mensagem": "oi"})
    assert r.json()["conversa_id"] != "abc-123"
    cid = cliente.post(
        "/api/chat", json={"mensagem": "oi"}, headers={"x-real-ip": "10.0.0.1"}
    ).json()["conversa_id"]
    r = cliente.post(
        "/api/chat",
        json={"conversa_id": cid, "mensagem": "qual era a minha carteirinha?"},
        headers={"x-real-ip": "10.0.0.2"},
    )
    assert r.json()["conversa_id"] != cid


def test_ipv6_conta_pela_rede_64():
    a = hash_visitante("2804:14c:1:2:aaaa::1", sal="s")
    b = hash_visitante("2804:14c:1:2:bbbb::9", sal="s")
    c = hash_visitante("2804:14c:1:3::1", sal="s")
    assert a == b != c


def test_chat_handoff_publico_sem_dados_internos(cliente):
    cliente.estado["servico"] = ServicoFake(handoff=True)
    r = cliente.post("/api/chat", json={"mensagem": "quero reclamar"})
    d = r.json()
    assert d["handoff"] == {
        "id": "T-1",
        "prioridade": "alta",
        "texto": "Prioridade máxima: um atendente vai falar com você agora",
    }
    assert d["classificacao"] == {"intencao": "cobertura", "urgente": False}
    bruto = r.text
    for proibido in ("resumo", "justificativa", "motivo", "RESUMO-INTERNO", "autolesao"):
        assert proibido not in bruto, proibido
    assert "uso" not in d and "tools_chamadas" not in d


def test_chat_handoff_normal_texto_fixo(cliente):
    cliente.estado["servico"] = ServicoFake(handoff=True, prioridade="normal")
    d = cliente.post("/api/chat", json={"mensagem": "quero reclamar"}).json()
    assert d["handoff"]["texto"] == "Um atendente vai continuar daqui"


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
    # a contagem é do dia: `desde` é meia-noite de hoje EM SÃO PAULO, com fuso (a Vercel
    # roda em UTC; ingênuo, o teto "zerava" às 21h de Brasília)
    _, desde = cliente.estado["repo"].consultas[-1]
    assert desde.tzinfo is not None and desde.utcoffset() == datetime.now(FUSO).utcoffset()
    assert desde.hour == 0 and desde.date() == datetime.now(FUSO).date()


def test_chat_teto_diario_global(cliente):
    cliente.estado["repo"] = RepoFake(por_visitante=0, total=50)
    r = cliente.post("/api/chat", json={"mensagem": "oi"})
    assert r.status_code == 429
    assert r.json()["tipo_limite"] == "global"
    assert "limite" in r.json()["texto"]


def test_emergencias_nao_consomem_teto_normal(cliente):
    cliente.estado["repo"] = RepoFake(total=50, emergencias=10)
    assert cliente.post("/api/chat", json={"mensagem": "oi"}).status_code == 200


def test_chat_limite_por_conversa(cliente, monkeypatch):
    monkeypatch.setenv("LIMITE_MSGS_POR_CONVERSA", "40")
    cliente.estado["repo"] = RepoFake(na_conversa=40)
    cliente.estado["repo"] = RepoFake(na_conversa=0)
    c1 = cliente.post("/api/chat", json={"mensagem": "oi"}).json()["conversa_id"]
    cliente.estado["servico"].chamadas.clear()
    cliente.estado["repo"] = RepoFake(na_conversa=40)
    r = cliente.post("/api/chat", json={"mensagem": "oi", "conversa_id": c1})
    assert r.status_code == 429 and r.json()["tipo_limite"] == "conversa"
    assert cliente.estado["servico"].chamadas == []
    # conversa nova não é bloqueada pelo limite da conversa
    assert cliente.post("/api/chat", json={"mensagem": "oi"}).status_code == 200
    cliente.estado["repo"] = RepoFake(na_conversa=39)
    r = cliente.post("/api/chat", json={"mensagem": "oi", "conversa_id": c1})
    assert r.status_code == 200


def test_trocar_user_agent_nao_burla_limite(cliente):
    for ua in ("A", "B", "C"):
        cliente.post("/api/chat", json={"mensagem": "oi"}, headers={"user-agent": ua})
    assert len({c[2] for c in cliente.estado["servico"].chamadas}) == 1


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
    # registrada com o marcador de emergência (teto próprio, não consome o normal)
    assert cliente.estado["servico"].chamadas[0][2] == VISITANTE_EMERGENCIA


@pytest.mark.parametrize("mensagem,numero", [("quero me matar", "188"), ("dor no peito", "192")])
def test_teto_de_emergencia_responde_fixo_sem_gravar(cliente, mensagem, numero):
    cliente.estado["repo"] = RepoFake(emergencias=200)
    r = cliente.post("/api/chat", json={"mensagem": mensagem})
    assert r.status_code == 200
    assert numero in r.json()["texto"] and r.json()["agente"] == "guardrail"
    assert cliente.estado["servico"].chamadas == []  # nada gravado


def test_emergencia_com_falha_na_contagem_ainda_orienta(cliente):
    class RepoQuebrado(RepoFake):
        async def contar_msgs(self, visitante=None, desde=None):
            raise RuntimeError("banco fora")

    cliente.estado["repo"] = RepoQuebrado()
    r = cliente.post("/api/chat", json={"mensagem": "quero me matar"})
    assert r.status_code == 200 and "188" in r.json()["texto"]
    assert cliente.estado["servico"].chamadas == []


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
    a = hash_visitante("1.2.3.4", sal="s")
    assert a == hash_visitante("1.2.3.4", sal="s")
    assert a != hash_visitante("1.2.3.5", sal="s")
    assert a != hash_visitante("1.2.3.4", sal="outro")
    assert "1.2.3.4" not in a


def test_visitante_prefere_x_real_ip(cliente):
    h = {"x-real-ip": "7.7.7.7"}
    cliente.post("/api/chat", json={"mensagem": "a"}, headers={**h, "x-forwarded-for": "1.1.1.1"})
    cliente.post("/api/chat", json={"mensagem": "b"}, headers={**h, "x-forwarded-for": "2.2.2.2"})
    v1, v2 = (c[2] for c in cliente.estado["servico"].chamadas)
    assert v1 == v2 == hash_visitante("7.7.7.7")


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
    assert d["legado"] == "ok"


def test_health_legado_com_erro_nao_expoe_detalhes(cliente, monkeypatch):
    import app.legado_local as ll

    def quebrado(*a, **k):
        raise RuntimeError("segredo interno: dsn=postgres://x")

    monkeypatch.setattr(ll, "criar_cliente_legado", quebrado)
    r = cliente.get("/api/health")
    assert r.status_code == 200 and r.json()["legado"] == "erro"
    assert "segredo" not in r.text and "postgres" not in r.text


# ------------------------------------------------------------------ cron de retenção
def test_cron_sem_secret_nao_existe(cliente, monkeypatch):
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert cliente.get("/api/cron/retencao").status_code == 404


def test_cron_exige_bearer(cliente, monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3gr3d0-de-teste-123")
    assert cliente.get("/api/cron/retencao").status_code == 401
    r = cliente.get("/api/cron/retencao", headers={"Authorization": "Bearer errado"})
    assert r.status_code == 401
    assert cliente.estado["repo"].retencoes == 0
    r = cliente.get("/api/cron/retencao", headers={"Authorization": "Bearer s3gr3d0-de-teste-123"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "removidos": {"cofre": 2, "mensagens": 5, "tickets": 1}}
    assert cliente.estado["repo"].retencoes == 1


def test_cron_repo_sem_retencao_501(cliente, monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "abc")
    cliente.estado["repo"] = RepoFake(retencao=False)
    r = cliente.get("/api/cron/retencao", headers={"Authorization": "Bearer abc"})
    assert r.status_code == 501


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


def test_legado_nao_montado_por_padrao(cliente):
    assert cliente.get("/legado/status").status_code == 404
    assert cliente.get("/legado/cgi-bin/sisag/benef.xml?NR_CART=VS-410727955").status_code == 404
    assert cliente.post("/legado/cgi-bin/sisag/desmarcar", data={"NR_AGEND": "x"}).status_code in (
        404,
        405,
    )


def test_legado_montado_com_flag():
    from fastapi import FastAPI

    alvo = FastAPI()
    assert montar_legado(alvo, {"LEGADO_PUBLICO": "true"}) is True
    with TestClient(alvo) as c:
        r = c.get("/legado/status")
    assert r.status_code == 200 and "SISAG" in r.text


@pytest.mark.parametrize(
    "env,esperado",
    [
        ({}, False),
        ({"LEGADO_PUBLICO": "false"}, False),
        ({"LEGADO_PUBLICO": "true"}, True),
        ({"LEGADO_PUBLICO": "true", "VERCEL_ENV": "preview"}, True),
        ({"LEGADO_PUBLICO": "true", "VERCEL_ENV": "production"}, False),
    ],
)
def test_legado_publico_flag(env, esperado):
    assert legado_publico_habilitado(env) is esperado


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
                "subset": "all",
                "caos": False,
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


def _resultado(tmp_path, arquivo, versao, data, subset="all", caos=False, score=50.0):
    (tmp_path / arquivo).write_text(
        json.dumps(
            {
                "schema": "healthatend.evals.resultado/1",
                "versao": versao,
                "data": data,
                "subset": subset,
                "caos": caos,
                "agent_score": score,
                "sub_metricas": {},
            }
        ),
        encoding="utf-8",
    )


def test_agent_score_ordem_cronologica_e_so_oficiais(tmp_path):
    _resultado(tmp_path, "v10.json", "v10", "2026-11-25T10:00:00-03:00", score=90)
    _resultado(tmp_path, "v2.json", "v2", "2026-11-20T10:00:00-03:00", score=70)
    _resultado(tmp_path, "v1.json", "v1", "2026-11-10T09:00:00", score=60)  # sem fuso = SP
    _resultado(tmp_path, "dev.json", "dev", "2026-11-26T10:00:00-03:00", subset="smoke")
    _resultado(tmp_path, "v1-caos.json", "v1-caos", "2026-11-26T11:00:00-03:00", caos=True)
    _resultado(tmp_path, "pr.json", "pr-7", "2026-11-26T12:00:00-03:00", subset="tag:legado")
    r = mod_score.carregar_agent_score(tmp_path)
    assert [v.nome for v in r.versoes] == ["v1", "v2", "v10"]


def test_agent_score_repassa_custo_latencia_e_modelos(tmp_path):
    import json

    from app.web.agent_score import carregar_agent_score

    (tmp_path / "v1.json").write_text(
        json.dumps(
            {
                "schema": "healthatend.evals.resultado/1",
                "versao": "v1",
                "data": "2026-11-27T03:30:00",
                "subset": "all",
                "caos": False,
                "agent_score": 93.0,
                "sub_metricas": {"resolucao": 88.4},
                "n_casos": 44,
                "custo_medio_usd": 0.0241,
                "latencia_p95_ms": 18038.0,
                "modelos": {"especialista": "anthropic:claude-sonnet-5-5"},
            }
        )
    )
    v = carregar_agent_score(tmp_path).versoes[0]
    assert v.custo_medio_usd == 0.0241
    assert v.latencia_p95_ms == 18038.0
    assert v.modelos["especialista"] == "anthropic:claude-sonnet-5-5"
