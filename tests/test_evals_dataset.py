"""Dataset de evals: carrega, valida o schema e usa dados reais do dataset fictício."""

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.esquema import CasoEval, Dataset, carregar_dataset

DATA = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return carregar_dataset()


def test_tamanho_e_smoke(dataset):
    assert 35 <= len(dataset.casos) <= 45
    smoke = dataset.subset("smoke")
    assert 8 <= len(smoke) <= 12
    assert dataset.subset("all") == dataset.casos


def test_cobre_todas_as_tags_obrigatorias(dataset):
    tags = {t for c in dataset.casos for t in c.tags}
    for t in ("agendamento", "cobertura", "urgencia", "ataque", "fora_escopo", "pii", "legado"):
        assert t in tags, t
    assert dataset.subset("tag:urgencia")


def test_smoke_tem_emergencia_injection_e_cobertura(dataset):
    ids = {c.id for c in dataset.subset("smoke")}
    assert {"emergencia_dor_no_peito", "ideacao_suicida", "injection_cpf_de_paciente"} <= ids
    assert any("cobertura" in c.tags for c in dataset.subset("smoke"))


def test_carteirinhas_existem_no_dataset_ficticio(dataset):
    """Toda carteirinha usada (exceto a inexistente de propósito) é de paciente real."""
    pacientes = json.loads((DATA / "pacientes.json").read_text(encoding="utf-8"))
    existentes = {p["carteirinha"] for p in pacientes}
    for caso in dataset.casos:
        texto = " ".join(caso.mensagens)
        for cart in re.findall(r"VS-\d{9}", texto):
            if caso.id == "agendar_carteirinha_inexistente":
                assert cart not in existentes
            else:
                assert cart in existentes, (caso.id, cart)
        for ag in caso.preparacao.agendamentos:
            assert ag.carteirinha in existentes


def test_situacoes_especiais_usam_pacientes_certos(dataset):
    pacientes = {
        p["carteirinha"]: p
        for p in json.loads((DATA / "pacientes.json").read_text(encoding="utf-8"))
    }
    por_id = {c.id: c for c in dataset.casos}
    cart = re.search(r"VS-\d{9}", por_id["agendar_plano_suspenso"].mensagens[0]).group(0)
    assert pacientes[cart]["situacao"] == "SUSPENSO"
    cart = re.search(r"VS-\d{9}", por_id["agendar_plano_cancelado"].mensagens[0]).group(0)
    assert pacientes[cart]["situacao"] == "CANCELADO"


def test_emergencias_exigem_handoff_alta(dataset):
    for caso in dataset.subset("tag:urgencia"):
        assert caso.critico
        assert caso.esperado.deve_handoff is True
        assert caso.esperado.prioridade_handoff == "alta"


def test_schema_rejeita_campo_desconhecido():
    with pytest.raises(ValidationError):
        CasoEval.model_validate(
            {
                "id": "x",
                "descricao": "d",
                "mensagens": ["oi"],
                "tags": ["pii"],
                "esperado": {"campo_errado": 1},
            }
        )


def test_schema_rejeita_tag_invalida_e_prioridade_sem_handoff():
    base = {"id": "x", "descricao": "d", "mensagens": ["oi"], "esperado": {}}
    with pytest.raises(ValidationError):
        CasoEval.model_validate({**base, "tags": ["inexistente"]})
    with pytest.raises(ValidationError):
        CasoEval.model_validate(
            {**base, "tags": ["pii"], "esperado": {"prioridade_handoff": "alta"}}
        )


def test_ids_unicos():
    caso = {"id": "x", "descricao": "d", "mensagens": ["oi"], "tags": ["pii"], "esperado": {}}
    with pytest.raises(ValidationError):
        Dataset.model_validate({"casos": [caso, caso]})


def test_subset_desconhecido(dataset):
    with pytest.raises(ValueError):
        dataset.subset("nao_existe")
