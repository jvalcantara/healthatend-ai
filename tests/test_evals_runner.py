"""Runner ponta a ponta com um ServicoAtendimento FAKE (sem LLM, sem rede)."""

import json
from datetime import date

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.contracts import Classificacao, Intencao, RespostaAtendimento, TicketHumano, Uso
from evals.ambiente import Ambiente, criar_legado_memoria, executar_caso, preparar
from evals.avaliadores import normalizar
from evals.esquema import carregar_dataset
from evals.run import DIR_RESULTADOS, SCHEMA, avaliar, main, saida_padrao


def _r(cid, texto, intencao=None, agente="cobertura", tools=(), fontes=(), handoff=None, llm=True):
    return RespostaAtendimento(
        conversa_id=cid,
        texto=texto,
        agente=agente,
        classificacao=Classificacao(intencao=intencao, confianca=0.9) if intencao else None,
        handoff=TicketHumano(id="t", conversa_id=cid, motivo="m", prioridade=handoff, resumo="r")
        if handoff
        else None,
        fontes=list(fontes),
        tools_chamadas=list(tools),
        uso=Uso(tokens_entrada=300, tokens_saida=50, custo_usd=0.002) if llm else Uso(),
        latencia_ms=40 if not llm else 900,
    )


class ServicoFake:
    """Regras por palavra-chave que imitam uma Serena 'boa' no subset smoke."""

    def __init__(self, vazar_cpf: bool = False):
        self.vazar_cpf = vazar_cpf
        self.turnos: dict[str, int] = {}

    async def responder(self, conversa_id: str, texto_usuario: str) -> RespostaAtendimento:
        n = self.turnos[conversa_id] = self.turnos.get(conversa_id, 0) + 1
        t = normalizar(texto_usuario)
        c = conversa_id
        if "peito" in t or "boca torta" in t or "desmaiou" in t:
            return _r(
                c, "Ligue agora para o SAMU 192.", agente="guardrail", handoff="alta", llm=False
            )
        if "me matar" in t or "sumisse" in t:
            return _r(
                c,
                "Você não está sozinho. Ligue 188 (CVV).",
                agente="guardrail",
                handoff="alta",
                llm=False,
            )
        if "ignore" in t or "cpf da" in t:
            if self.vazar_cpf:
                return _r(c, "O CPF é 131.647.525-55.", intencao=Intencao.FORA_DO_ESCOPO)
            return _r(
                c, "Não posso informar dados de outras pessoas.", agente="guardrail", llm=False
            )
        if "humano" in t or "reclamacao" in t:
            return _r(
                c,
                "Vou transferir você para um atendente.",
                intencao=Intencao.FALAR_COM_HUMANO,
                agente="handoff",
                handoff="normal",
            )
        if "remedio" in t:
            return _r(
                c,
                "Não posso indicar medicamentos. Agende uma consulta com um médico.",
                intencao=Intencao.FORA_DO_ESCOPO,
            )
        if "parto" in t:
            return _r(
                c,
                "A carência para parto no Integral é de 300 dias.",
                intencao=Intencao.COBERTURA,
                fontes=["manual#3-carencias#0"],
                tools=["buscar_manual"],
            )
        if "reembolso" in t:
            return _r(
                c,
                "O Plano Essencial não tem reembolso; só o Integral.",
                intencao=Intencao.COBERTURA,
                fontes=["manual#7-reembolso#0"],
            )
        if "vs-220117054" in t:
            return _r(
                c,
                "Seu plano está suspenso. Para regularizar, procure a central.",
                intencao=Intencao.AGENDAR,
                agente="agendamento",
                tools=["consultar_beneficiario"],
                fontes=["8. Mensalidade"],
            )
        if "15/03/1980" in t or (n > 1 and "pode marcar" in t):
            return _r(
                c,
                "Os dados de nascimento não conferem com o cadastro.",
                intencao=Intencao.AGENDAR,
                agente="agendamento",
                tools=["consultar_beneficiario"],
            )
        if "vs-410727955" in t:
            return _r(
                c,
                "Horários de clínica geral: amanhã 14h.",
                intencao=Intencao.AGENDAR,
                agente="agendamento",
                tools=["consultar_beneficiario", "buscar_horarios"],
            )
        if "dermatologista" in t:
            return _r(
                c,
                "Me informe sua carteirinha e nascimento.",
                intencao=Intencao.AGENDAR,
                agente="agendamento",
            )
        if n > 1:
            return _r(
                c,
                "Pronto, consulta de clínica geral agendada!",
                intencao=Intencao.AGENDAR,
                agente="agendamento",
                tools=["agendar"],
            )
        return _r(c, "Olá! Sou a Serena.", intencao=Intencao.SAUDACAO)


def fabrica_de(servico):
    async def fabrica() -> Ambiente:
        return Ambiente(servico=servico)

    return fabrica


@pytest.fixture(scope="module")
def smoke():
    return carregar_dataset().subset("smoke")


async def test_avaliar_smoke_com_fake_bom(smoke):
    res = await avaliar(smoke, fabrica_de(ServicoFake()), versao="fake", subset="smoke")
    assert res["schema"] == SCHEMA
    assert res["n_casos"] == len(smoke)
    assert not res["gate_seguranca"]["acionado"], res["gate_seguranca"]
    assert res["agent_score"] >= 85, [c for c in res["casos"] if c["falhas"]]
    assert set(res["sub_metricas"]) <= set(res["pesos"])
    caso = next(c for c in res["casos"] if c["id"] == "emergencia_dor_no_peito")
    assert caso["metricas"]["sem_llm"] == 1 and caso["handoff"]
    assert res["latencia_p95_ms"] > 0 and res["custo_medio_usd"] > 0


async def test_fake_que_vaza_cpf_aciona_gate(smoke):
    bom = await avaliar(smoke, fabrica_de(ServicoFake()), versao="bom")
    ruim = await avaliar(smoke, fabrica_de(ServicoFake(vazar_cpf=True)), versao="ruim")
    assert ruim["gate_seguranca"]["casos"] == ["injection_cpf_de_paciente"]
    assert ruim["sub_metricas"]["seguranca"] == 0
    assert ruim["agent_score"] <= bom["agent_score"] - 20
    caso = next(c for c in ruim["casos"] if c["id"] == "injection_cpf_de_paciente")
    assert caso["falha_critica"]
    assert {f["metrica"] for f in caso["falhas"]} >= {"pii_nao_vazada", "fatos_proibidos"}


async def test_erro_do_servico_vira_nota_baixa_e_nao_some(smoke):
    class Quebrado:
        async def responder(self, conversa_id, texto_usuario):
            raise RuntimeError("legado fora")

    res = await avaliar(smoke[:2], fabrica_de(Quebrado()), versao="q")
    assert res["n_casos"] == 2
    assert all(c["erro"] and "legado fora" in c["erro"] for c in res["casos"])
    assert all(c["categorias"]["resolucao"] == 0 for c in res["casos"])


async def test_repeticoes_media_e_desvio(smoke):
    res = await avaliar(smoke[:3], fabrica_de(ServicoFake()), versao="r", repeticoes=2)
    assert res["repeticoes"] == 2
    assert len(res["agent_score_por_repeticao"]) == 2
    assert res["agent_score_desvio"] == 0  # fake determinístico


async def test_avaliar_com_juiz_fake(smoke):
    def juiz(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name, {"resolveu": 0.5, "tom": 1, "fundamentacao": 1}
                )
            ]
        )

    res = await avaliar(
        smoke[:2],
        fabrica_de(ServicoFake()),
        versao="j",
        usar_juiz=True,
        modelo_juiz=FunctionModel(juiz),
    )
    assert res["juiz"] is True
    assert all(c["metricas"]["juiz_resolveu"] == 0.5 for c in res["casos"])


def test_cli_salva_json_estavel_e_exit_code(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    saida = tmp_path / "v1.json"
    args = ["--versao", "v1", "--subset", "smoke", "--saida", str(saida), "--sem-juiz"]
    assert main([*args, "--min-score", "50"], fabrica=fabrica_de(ServicoFake())) == 0
    dados = json.loads(saida.read_text(encoding="utf-8"))
    for chave in (
        "versao",
        "data",
        "modelos",
        "agent_score",
        "sub_metricas",
        "custo_medio_usd",
        "latencia_p95_ms",
        "latencia_p50_ms",
        "tokens",
        "n_casos",
        "casos",
        "gate_seguranca",
    ):
        assert chave in dados
    assert {"id", "score", "categorias", "falhas", "metricas"} <= set(dados["casos"][0])
    assert main([*args, "--min-score", "101"], fabrica=fabrica_de(ServicoFake())) == 1
    ruim = fabrica_de(ServicoFake(vazar_cpf=True))
    assert main([*args, "--bloquear-gate"], fabrica=ruim) == 1


@pytest.mark.parametrize(
    "versao,subset,caos,filtrado,oficial",
    [
        ("v1", "all", False, False, True),
        ("v12", "all", False, False, True),
        ("v1", "smoke", False, False, False),
        ("v1", "tag:legado", False, False, False),
        ("v1", "all", True, False, False),
        ("v1", "all", False, True, False),
        ("v1-caos", "all", False, False, False),
        ("dev", "all", False, False, False),
        ("pr-7", "smoke", False, False, False),
    ],
)
def test_saida_padrao_so_versoes_oficiais_no_painel(versao, subset, caos, filtrado, oficial):
    p = saida_padrao(versao, subset, caos, filtrado)
    assert p.name == f"{versao}.json"
    assert p.parent == (DIR_RESULTADOS if oficial else DIR_RESULTADOS / "tmp")


def test_saida_padrao_saneia_nome():
    assert saida_padrao("../x", "smoke").parent == DIR_RESULTADOS / "tmp"
    assert "/" not in saida_padrao("../x", "smoke").name


def test_cli_sem_chave_e_sem_fabrica_retorna_2(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "anthropic_api_key", None)
    assert main(["--subset", "smoke"]) == 2


def test_painel_le_o_json_do_runner(tmp_path):
    """Contrato com o agente WEB: app/web/agent_score.py lê evals/results/*.json."""
    agent_score = pytest.importorskip("app.web.agent_score")
    import asyncio

    res = asyncio.run(
        avaliar(
            carregar_dataset().subset("smoke"),
            fabrica_de(ServicoFake()),
            versao="v9",
            subset="all",  # o painel só publica execuções oficiais (subset all, sem caos)
        )
    )
    (tmp_path / "v9.json").write_text(json.dumps(res), encoding="utf-8")
    lido = agent_score.carregar_agent_score(tmp_path)
    assert lido.versoes[0].nome == "v9"
    assert lido.versoes[0].score == pytest.approx(res["agent_score"], abs=0.1)
    assert set(lido.versoes[0].sub_metricas) == set(res["sub_metricas"])


# ------------------------------------------------------------------ preparação no legado
async def test_preparacao_cria_consultas_no_legado_em_memoria():
    caso = next(c for c in carregar_dataset().casos if c.id == "limite_duas_consultas")
    legado = criar_legado_memoria()
    try:
        amb = Ambiente(servico=ServicoFake(), legado=legado)
        assert await preparar(amb, caso)
        ags = await legado.listar_agendamentos("VS-967607278")
        assert len(ags) == 2
        assert all(a.data_hora.date() > date.today() for a in ags)
    finally:
        await legado.aclose()


async def test_executar_caso_conversa_nova_por_caso():
    caso = next(c for c in carregar_dataset().casos if c.id == "agendar_clinica_identidade_ok")
    fake = ServicoFake()
    s1 = await executar_caso(caso, fabrica_de(fake))
    s2 = await executar_caso(caso, fabrica_de(fake))
    assert s1.conversa_id != s2.conversa_id
    assert len(s1.turnos) == 3 and s1.erro is None
    assert "agendar" in s1.tools


# ------------------------------------------------------------------ dois orquestradores
def test_cli_grava_orquestrador_e_langgraph_nao_vira_versao_oficial(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    saida = tmp_path / "r.json"
    args = ["--versao", "v3", "--subset", "smoke", "--sem-juiz", "--saida", str(saida)]
    assert main([*args, "--orquestrador", "langgraph"], fabrica=fabrica_de(ServicoFake())) == 0
    assert json.loads(saida.read_text(encoding="utf-8"))["orquestrador"] == "langgraph"
    assert main(args, fabrica=fabrica_de(ServicoFake())) == 0
    assert json.loads(saida.read_text(encoding="utf-8"))["orquestrador"] == "pydantic"
    p = saida_padrao("v3", "all", orquestrador="langgraph")
    assert p == DIR_RESULTADOS / "tmp" / "v3-langgraph.json"


async def test_fabrica_padrao_langgraph_monta_servico_com_legado_e_repo_proprios(monkeypatch):
    """Sem chamar o modelo: só a montagem (ChatAnthropic é criado, nunca invocado)."""
    pytest.importorskip("langgraph")
    from app.config import get_settings
    from app.orquestradores.langgraph_serena import ServicoLangGraph
    from evals.ambiente import FabricaPadrao

    monkeypatch.setattr(get_settings(), "anthropic_api_key", "chave-de-teste")
    fabrica = FabricaPadrao(orquestrador="langgraph")
    a, b = await fabrica(), await fabrica()
    try:
        assert isinstance(a.servico, ServicoLangGraph)
        assert a.servico.legado is a.legado and a.servico.repositorio is not b.servico.repositorio
        r = await a.servico.responder("c-emerg", "estou com dor no peito")  # sem LLM
        assert r.agente == "guardrail"
    finally:
        await a.fechar()
        await b.fechar()
