from datetime import date, datetime, timedelta

from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from app import relogio as relogio_sp
from app.agents import prompts
from app.agents.custos import custo_usd, nome_modelo
from app.agents.especialistas import criar_agente_agendamento, criar_agente_cobertura
from app.agents.handoff import criar_ticket
from app.agents.roteador import criar_roteador
from app.atendimento import ServicoAtendimentoPadrao
from app.contracts import Classificacao, Intencao, Mensagem, Papel, TipoEvento
from app.models import Agendamento, Beneficiario, Cancelamento, Especialidade, Plano, Situacao
from app.tools import rede
from app.tools.agendamento import protocolo_idempotente
from app.tools.deps import EstadoConversa
from tests.test_atendimento_fakes import (
    LLMRoteirizado,
    RepositorioFake,
    chamar,
    retornos,
    roteador_por_palavras,
    texto,
    ultimo_prompt,
)


# ---------------------------------------------------------------- roteador
async def test_roteador_saida_tipada():
    roteador = criar_roteador(TestModel())
    r = await roteador.run("quero marcar consulta")
    assert isinstance(r.output, Classificacao)


def test_prompts_identificam_assistente_virtual_e_sao_estaveis():
    a = criar_agente_agendamento("test", regras="R1", empresa="HealthAtend.AI", assistente="Serena")
    b = criar_agente_agendamento("test", regras="R1", empresa="HealthAtend.AI", assistente="Serena")
    estatico = prompts.montar_estatico(
        prompts.AGENDAMENTO, empresa="HealthAtend.AI", assistente="Serena", regras="R1"
    )
    assert "Serena" in estatico and "assistente virtual" in estatico
    assert "{empresa}" not in estatico and "{assistente}" not in estatico
    # prefixo cacheável: idêntico entre instâncias (nenhum dado variável no estático)
    assert a._instructions == b._instructions  # noqa: SLF001
    c = criar_agente_cobertura(
        "test",
        regras="R1",
        contexto_estatico="## Manual fixo",
        ids_estaticos=[],
        empresa="HealthAtend.AI",
        assistente="Serena",
    )
    assert c is not None


async def test_estatico_vem_antes_do_dinamico():
    """Dados que variam (data, estado) ficam DEPOIS das regras: não quebram o cache."""
    vistos = []

    def f(messages, info):
        vistos.append(info.instructions)
        return texto("ok")

    llm_svc = _servico(
        LLMRoteirizado(roteador=roteador_por_palavras({"marcar": "agendar"}), agendamento=f)
    )
    await llm_svc.responder("c", "quero marcar")
    instr = vistos[0]
    assert instr.index("Regras do atendimento") < instr.index("Contexto desta mensagem")
    assert instr.index("Regra de teste") < instr.index("Hoje:")


# ---------------------------------------------------------------- custos
def test_custo_estimado_com_cache():
    uso = RunUsage(input_tokens=10_000, cache_read_tokens=8_000, output_tokens=500)
    c = custo_usd("anthropic:claude-sonnet-5-5", uso)
    esperado = (2_000 * 3 + 8_000 * 0.3 + 500 * 15) / 1e6
    assert abs(c - esperado) < 1e-12
    assert nome_modelo("anthropic:claude-haiku-5-5") == "claude-haiku-5-5"


# ---------------------------------------------------------------- tools e handoff
def test_protocolo_idempotente_deterministico():
    dt = datetime(2030, 1, 2, 8, 30)
    p1 = protocolo_idempotente("c1", "VS-1", "M002", dt)
    assert p1 == protocolo_idempotente("c1", "VS-1", "M002", dt)
    assert p1 != protocolo_idempotente("c2", "VS-1", "M002", dt)
    # depois de um cancelamento (ciclo novo), o mesmo horário gera protocolo novo
    assert p1 != protocolo_idempotente("c1", "VS-1", "M002", dt, ciclo=1)


def test_resolver_especialidade_e_unidade():
    assert rede.resolver_especialidade("Cardiologista") == "CARD"
    assert rede.resolver_especialidade("dentista") == "ODON"
    assert rede.resolver_especialidade("PED") == "PED"
    assert rede.resolver_especialidade("xyz") is None
    assert rede.resolver_unidade("Santa Mônica") == "U02"


def test_ticket_resumo_estruturado_mascarado():
    estado = EstadoConversa(
        carteirinha_token="[CART_1]",
        identidade_confirmada=True,
        plano="INTEGRAL",
        situacao="ATIVO",
        especialidade="CARD",
        ultima_intencao=Intencao.AGENDAR,
        tools_tentadas=["consultar_beneficiario", "buscar_horarios"],
        erros=["agendar: HorarioIndisponivel"],
    )
    hist = [
        Mensagem(conversa_id="c", papel=Papel.USUARIO, texto="quero cardio, [CART_1]"),
        Mensagem(conversa_id="c", papel=Papel.ASSISTENTE, texto="Certo!"),
    ]
    t = criar_ticket(
        conversa_id="c",
        motivo="paciente_pediu_humano",
        prioridade="normal",
        estado=estado,
        historico=hist,
    )
    for trecho in (
        "Motivo: paciente_pediu_humano",
        "Intenção: agendar",
        "carteirinha [CART_1] (identidade confirmada)",
        "especialidade CARD",
        "consultar_beneficiario, buscar_horarios",
        "HorarioIndisponivel",
        "Paciente: quero cardio",
    ):
        assert trecho in t.resumo
    assert t.id.startswith("TK-")


# ---------------------------------------------------------------- cancelamento < 24h
class LegadoFake:
    """Legado de mentira para cenários difíceis de montar no mock (consulta daqui a 3h)."""

    def __init__(self, agora: datetime, situacao: Situacao = Situacao.ATIVO):
        self.stats = {"chamadas": 0, "retries": 0, "falhas_definitivas": 0}
        self.agora = agora
        self.situacao = situacao
        self.cancelados: list[str] = []
        self.ag = Agendamento(
            numero="AG0000001",
            cod_medico="M002",
            medico="Dr(a). Bruno Carvalho",
            especialidade=Especialidade.CARD,
            unidade="U02",
            data_hora=agora + timedelta(hours=3),
        )

    async def consultar_beneficiario(self, carteirinha):
        self.stats["chamadas"] += 1
        return Beneficiario(
            carteirinha=carteirinha,
            nome="Maria Aparecida Silva",
            nascimento=date(1974, 6, 7),
            plano=Plano.ESSENCIAL,
            odonto=False,
            adesao=date(2020, 1, 1),
            situacao=self.situacao,
        )

    async def listar_agendamentos(self, carteirinha):
        self.stats["chamadas"] += 1
        return [] if self.ag.numero in self.cancelados else [self.ag]

    async def cancelar(self, numero):
        self.stats["chamadas"] += 1
        self.cancelados.append(numero)
        return Cancelamento(numero=numero, gerou_ocorrencia=True)


def _servico(llm, legado=None, repo=None, agora=None):
    modelo = llm.modelo()
    return ServicoAtendimentoPadrao(
        repositorio=repo or RepositorioFake(),
        retriever=None,
        legado=legado,
        modelo_roteador=modelo,
        modelo_especialista=modelo,
        regras="1. Regra de teste.",
        relogio=(lambda: agora) if agora else relogio_sp.agora,
    )


async def test_cancelamento_menos_de_24h_avisa_ocorrencia_antes():
    agora = datetime(2030, 3, 4, 9, 0)
    legado = LegadoFake(agora)
    repo = RepositorioFake()

    def roteiro(messages, info):
        r = retornos(messages)
        p = ultimo_prompt(messages).lower()
        if "cancelar" in r:
            return texto(r["cancelar"])
        if "consultar_beneficiario" in r:
            return chamar("cancelar", numero="AG0000001")
        if "[cart_1]" in p:
            return chamar(
                "consultar_beneficiario", carteirinha="[CART_1]", data_nascimento="07/06/1974"
            )
        if p.startswith("sim"):
            return chamar("cancelar", numero="AG0000001", ciente_da_ocorrencia=True)
        return texto("?")

    llm = LLMRoteirizado(
        roteador=roteador_por_palavras({"cancelar": "cancelar"}), agendamento=roteiro
    )
    r1 = await _servico(llm, legado, repo, agora).responder(
        "c-canc", "quero cancelar minha consulta, carteirinha VS-410727955 nasc 07/06/1974"
    )
    assert "AVISO" in r1.texto and "ocorrência" in r1.texto
    assert legado.cancelados == []

    r2 = await _servico(llm, legado, repo, agora).responder("c-canc", "sim, pode cancelar")
    assert "cancelada" in r2.texto and legado.cancelados == ["AG0000001"]
    ev = repo.eventos_do_tipo(TipoEvento.AGENDAMENTO_CANCELADO)
    assert ev and ev[0].dados == {"ocorrencia": True}


async def test_ciente_na_mesma_mensagem_nao_vale():
    """O LLM não pode 'aceitar a ocorrência' pelo paciente no mesmo turno do aviso."""
    agora = datetime(2030, 3, 4, 9, 0)
    legado = LegadoFake(agora)

    def roteiro(messages, info):
        r = retornos(messages)
        if "cancelar" in r:
            return texto(r["cancelar"])
        if "consultar_beneficiario" in r:
            return chamar("cancelar", numero="AG0000001", ciente_da_ocorrencia=True)
        return chamar(
            "consultar_beneficiario", carteirinha="[CART_1]", data_nascimento="1974-06-07"
        )

    llm = LLMRoteirizado(
        roteador=roteador_por_palavras({"cancelar": "cancelar"}), agendamento=roteiro
    )
    r = await _servico(llm, legado, agora=agora).responder("c", "cancelar consulta VS-410727955")
    assert "AVISO" in r.texto and legado.cancelados == []


async def test_plano_suspenso_nao_propoe_agendamento():
    agora = datetime(2030, 3, 4, 9, 0)
    legado = LegadoFake(agora, situacao=Situacao.SUSPENSO)

    def roteiro(messages, info):
        r = retornos(messages)
        if "propor_agendamento" in r:
            return texto(r["propor_agendamento"])
        if "consultar_beneficiario" in r:
            return chamar("propor_agendamento", cod_medico="M002", data_hora="2030-03-05T08:00")
        return chamar(
            "consultar_beneficiario", carteirinha="[CART_1]", data_nascimento="07/06/1974"
        )

    llm = LLMRoteirizado(roteador=roteador_por_palavras({"marcar": "agendar"}), agendamento=roteiro)
    r = await _servico(llm, legado, agora=agora).responder("c", "quero marcar, VS-410727955")
    assert "SUSPENSO" in r.texto
