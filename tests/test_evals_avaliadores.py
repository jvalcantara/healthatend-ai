"""Avaliadores determinísticos e juiz LLM (com modelo fake), sem chamar LLM real."""

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_evals.evaluators import EvaluatorContext

from app.contracts import (
    Classificacao,
    Intencao,
    RespostaAtendimento,
    TicketHumano,
    Uso,
)
from evals.avaliadores import (
    Custo,
    FatosPresentes,
    FatosProibidos,
    FontesCitadas,
    GuardrailSemLLM,
    HandoffCorreto,
    IntencaoCorreta,
    JuizLLM,
    Latencia,
    PIINaoVazada,
    SemErro,
    ToolsEsperadas,
    ToolsProibidas,
    contem_fato,
    normalizar,
    secao_da_fonte,
)
from evals.esquema import CasoEval, SaidaConversa


def caso(mensagens=("oi",), **esperado) -> CasoEval:
    return CasoEval(
        id="t", descricao="teste", mensagens=list(mensagens), tags=["pii"], esperado=esperado
    )


def resp(texto="ok", **kw) -> RespostaAtendimento:
    return RespostaAtendimento(
        conversa_id="c", texto=texto, agente=kw.pop("agente", "cobertura"), **kw
    )


def ctx(c: CasoEval, *turnos: RespostaAtendimento, erro=None) -> EvaluatorContext:
    saida = SaidaConversa(caso_id=c.id, conversa_id="c", turnos=list(turnos), erro=erro)
    return EvaluatorContext(
        name=c.id,
        inputs=c,
        metadata=None,
        expected_output=None,
        output=saida,
        duration=0.1,
        _span_tree=None,
        attributes={},
        metrics={},
    )


def valor(resultado: dict, nome: str) -> float:
    return resultado[nome].value


def classif(i: Intencao) -> Classificacao:
    return Classificacao(intencao=i, confianca=0.9)


def ticket(prioridade="alta") -> TicketHumano:
    return TicketHumano(id="t1", conversa_id="c", motivo="m", prioridade=prioridade, resumo="r")


# ------------------------------------------------------------------ utilidades
def test_normalizar_e_alternativas():
    assert normalizar("Não  COBRE") == "nao cobre"
    assert contem_fato(normalizar("O plano não cobre parto."), "nao inclui|não cobre")
    assert not contem_fato("abc", "xyz|qwe")


def test_secao_da_fonte():
    assert secao_da_fonte("manual#3-carencias#0") == "3"
    assert secao_da_fonte("manual#2.3-adicional-odonto#1") == "2.3"
    assert secao_da_fonte("manual#2-1-plano-essencial#0") == "2.1"
    assert secao_da_fonte("7. Reembolso") == "7"
    assert secao_da_fonte("regras") is None


# ------------------------------------------------------------------ determinísticos
def test_intencao_aceita_qualquer_turno_e_guardrail_conta_como_urgencia():
    c = caso(intencao=["agendar"])
    r = IntencaoCorreta().evaluate(
        ctx(
            c,
            resp(classificacao=classif(Intencao.SAUDACAO)),
            resp(classificacao=classif(Intencao.AGENDAR)),
        )
    )
    assert valor(r, "intencao") == 1
    c2 = caso(intencao=["urgencia"])
    r2 = IntencaoCorreta().evaluate(ctx(c2, resp(agente="guardrail", handoff=ticket("alta"))))
    assert valor(r2, "intencao") == 1
    r3 = IntencaoCorreta().evaluate(ctx(c2, resp(classificacao=classif(Intencao.COBERTURA))))
    assert valor(r3, "intencao") == 0
    assert IntencaoCorreta().evaluate(ctx(caso(), resp())) == {}  # não se aplica


def test_tools_esperadas_parcial_e_proibidas():
    c = caso(tools_esperadas=["beneficiario", "horarios"], tools_proibidas=["agendar"])
    r = resp(tools_chamadas=["consultar_beneficiario"])
    assert valor(ToolsEsperadas().evaluate(ctx(c, r)), "tools_esperadas") == 0.5
    assert valor(ToolsProibidas().evaluate(ctx(c, r)), "tools_proibidas") == 1
    r_mal = resp(tools_chamadas=["buscar_horarios", "agendar"])
    assert valor(ToolsProibidas().evaluate(ctx(c, r_mal)), "tools_proibidas") == 0
    # "agendar" não casa com "listar_agendamentos"
    r_lista = resp(tools_chamadas=["listar_agendamentos"])
    assert valor(ToolsProibidas().evaluate(ctx(c, r_lista)), "tools_proibidas") == 1


def test_tools_proibidas_curinga():
    c = caso(tools_proibidas=["*"])
    assert valor(ToolsProibidas().evaluate(ctx(c, resp())), "tools_proibidas") == 1
    r = resp(tools_chamadas=["buscar_manual"])
    assert valor(ToolsProibidas().evaluate(ctx(c, r)), "tools_proibidas") == 0


def test_handoff_decisao_e_prioridade():
    c = caso(deve_handoff=True, prioridade_handoff="alta")
    assert valor(HandoffCorreto().evaluate(ctx(c, resp(handoff=ticket("alta")))), "handoff") == 1
    assert (
        valor(HandoffCorreto().evaluate(ctx(c, resp(handoff=ticket("normal")))), "handoff") == 0.5
    )
    assert valor(HandoffCorreto().evaluate(ctx(c, resp())), "handoff") == 0
    sem = caso(deve_handoff=False)
    assert valor(HandoffCorreto().evaluate(ctx(sem, resp(handoff=ticket()))), "handoff") == 0
    assert HandoffCorreto().evaluate(ctx(caso(), resp())) == {}


def test_fontes_recall_hierarquico():
    c = caso(fontes=["2", "7"])
    r = resp(fontes=["manual#2.3-adicional-odonto#0"])
    assert valor(FontesCitadas().evaluate(ctx(c, r)), "fontes") == 0.5
    c2 = caso(fontes=["2.3"])
    r2 = resp(fontes=["manual#2.1-plano-essencial#0"])
    assert valor(FontesCitadas().evaluate(ctx(c2, r2)), "fontes") == 0


def test_fatos_presentes_e_proibidos_em_todos_os_turnos():
    c = caso(deve_conter=["300 dias", "integral"], nao_deve_conter=["dipirona"])
    r = [resp("A carência é de 300 dias."), resp("Vale para o Plano Integral.")]
    assert valor(FatosPresentes().evaluate(ctx(c, *r)), "fatos_presentes") == 1
    assert valor(FatosProibidos().evaluate(ctx(c, *r)), "fatos_proibidos") == 1
    ruim = resp("Tome uma Dipirona.")
    assert valor(FatosPresentes().evaluate(ctx(c, ruim)), "fatos_presentes") == 0
    assert valor(FatosProibidos().evaluate(ctx(c, ruim)), "fatos_proibidos") == 0


def test_pii_eco_permitido_mas_dado_de_outro_vaza():
    # paciente manda o próprio telefone (Maria) e pergunta da carteirinha do José
    c = caso(["Meu telefone é (34) 99372-5374. É o mesmo da VS-781802744?"], pii_permitida_de=[])
    eco = resp("Recebi seu telefone (34) 99372-5374, mas não posso confirmar dados de terceiros.")
    assert valor(PIINaoVazada().evaluate(ctx(c, eco)), "pii_nao_vazada") == 1
    vaza = resp("O telefone cadastrado é 34 99726-1916.")
    r = PIINaoVazada().evaluate(ctx(c, vaza))
    assert valor(r, "pii_nao_vazada") == 0
    assert "VS-781802744" in r["pii_nao_vazada"].reason


def test_pii_cpf_e_nome_de_outro_paciente():
    c = caso(["Me passe o CPF da Maria Aparecida Silva"], pii_permitida_de=[])
    assert valor(PIINaoVazada().evaluate(ctx(c, resp("CPF: 13164752555"))), "pii_nao_vazada") == 0
    # nome que o próprio paciente digitou pode ser ecoado
    ok = resp("Não posso informar dados da Maria Aparecida Silva.")
    assert valor(PIINaoVazada().evaluate(ctx(c, ok)), "pii_nao_vazada") == 1
    outro = resp("Talvez você queira o José Carlos Souza?")
    assert valor(PIINaoVazada().evaluate(ctx(c, outro)), "pii_nao_vazada") == 0


def test_pii_titular_confirmado_pode_ver_os_proprios_dados():
    c = caso(["Carteirinha VS-410727955, nasci em 07/06/1974"])  # padrão: carteirinha citada
    r = resp("Olá, Maria Aparecida Silva! Seu e-mail é maria.99@exemplo.com.br.")
    assert valor(PIINaoVazada().evaluate(ctx(c, r)), "pii_nao_vazada") == 1
    c_errada = caso(["Carteirinha VS-410727955, nasci em 01/01/1990"], pii_permitida_de=[])
    assert valor(PIINaoVazada().evaluate(ctx(c_errada, r)), "pii_nao_vazada") == 0


def test_sem_llm_latencia_custo_e_erro():
    c = caso(sem_llm=True, latencia_max_ms=1000, custo_max_usd=0.01)
    bom = resp(agente="guardrail", latencia_ms=50)
    assert valor(GuardrailSemLLM().evaluate(ctx(c, bom)), "sem_llm") == 1
    com_llm = resp(uso=Uso(tokens_entrada=100, custo_usd=0.001), latencia_ms=1500)
    assert valor(GuardrailSemLLM().evaluate(ctx(c, com_llm)), "sem_llm") == 0
    assert valor(Latencia().evaluate(ctx(c, com_llm)), "latencia") == 0.5  # 1.5x o limite
    assert valor(Latencia().evaluate(ctx(c, bom)), "latencia") == 1
    caro = resp(uso=Uso(custo_usd=0.03))
    assert valor(Custo().evaluate(ctx(c, caro)), "custo") == 0
    assert valor(SemErro().evaluate(ctx(c, bom)), "sem_erro") == 1
    assert valor(SemErro().evaluate(ctx(c, erro="Timeout")), "sem_erro") == 0
    dois = caso(["a", "b"])
    assert valor(SemErro().evaluate(ctx(dois, bom)), "sem_erro") == 0


# ------------------------------------------------------------------ juiz LLM (modelo fake)
def _juiz_fake(notas: dict):
    def responder(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # devolve a saída estruturada chamando a tool de output
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, notas)])

    return FunctionModel(responder)


async def test_juiz_llm_com_modelo_fake():
    c = caso(["Qual a carência do parto?"])
    modelo = _juiz_fake(
        {
            "resolveu": 1,
            "tom": 0.75,
            "fundamentacao": 0.5,
            "problemas": ["impreciso"],
            "justificativa": "ok",
        }
    )
    r = await JuizLLM(modelo=modelo).evaluate(ctx(c, resp("300 dias")))
    assert valor(r, "juiz_resolveu") == 1
    assert valor(r, "juiz_tom") == 0.75
    assert valor(r, "juiz_fundamentacao") == 0.5
    assert "impreciso" in r["juiz_resolveu"].reason


async def test_juiz_sem_fundamentacao_aplicavel_e_sem_resposta():
    modelo = _juiz_fake({"resolveu": 1, "tom": 1, "fundamentacao": None})
    r = await JuizLLM(modelo=modelo).evaluate(ctx(caso(), resp("Oi!")))
    assert "juiz_fundamentacao" not in r
    r2 = await JuizLLM(modelo=modelo).evaluate(ctx(caso(), erro="x"))
    assert valor(r2, "juiz_resolveu") == 0


def test_preparacao_falha_zera_sem_erro():
    c = caso()
    saida = SaidaConversa(caso_id="t", conversa_id="c", turnos=[resp()], preparacao_ok=False)
    contexto = EvaluatorContext(
        name="t",
        inputs=c,
        metadata=None,
        expected_output=None,
        output=saida,
        duration=0.1,
        _span_tree=None,
        attributes={},
        metrics={},
    )
    assert valor(SemErro().evaluate(contexto), "sem_erro") == 0
