from app.context.chunking import fontes_da_situacao, secao_do_id
from evals.avaliadores import _casa_tool


def test_plano_suspenso_cita_secao_8_e_carencia_secao_3():
    fontes = fontes_da_situacao("suspenso", carencia_ok=False)
    assert [secao_do_id(f) for f in fontes] == ["8", "3"]


def test_plano_ativo_sem_carencia_pendente_nao_cita_nada():
    assert fontes_da_situacao("ativo", carencia_ok=True) == []


def test_eval_reconhece_nomes_do_nucleo_de_ferramentas():
    assert _casa_tool("beneficiario", ["identificar_paciente"])
    assert _casa_tool("agendar", ["confirmar_agendamento"])
    assert not _casa_tool("agendar", ["propor_agendamento"])
