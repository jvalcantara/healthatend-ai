"""Observabilidade: nenhum dado pessoal pode chegar aos traces."""

import json

import logfire
from logfire.testing import SimpleSpanProcessor, TestExporter

from app import observabilidade
from app.observabilidade import mascarar_texto, opcoes_scrubbing


def test_mascarar_texto():
    t = mascarar_texto("cpf 123.456.789-09, cart VS-123456789, tel (11) 98765-4321, a@b.com")
    assert "123.456.789-09" not in t and "VS-123456789" not in t
    assert "98765-4321" not in t and "a@b.com" not in t
    assert mascarar_texto("sem nada") == "sem nada"


def test_traces_sem_pii():
    exporter = TestExporter()
    logfire.configure(
        send_to_logfire=False,
        console=False,
        scrubbing=opcoes_scrubbing(),
        additional_span_processors=[SimpleSpanProcessor(exporter)],
    )
    with logfire.span(
        "consulta {url}",
        url="/cgi-bin/sisag/benef.xml?NR_CART=VS-123456789",
        texto="meu email é joao@exemplo.com",
        cpf_paciente="nao importa",
    ):
        pass
    bruto = json.dumps(exporter.exported_spans_as_dict(), ensure_ascii=False)
    assert "VS-123456789" not in bruto
    assert "joao@exemplo.com" not in bruto
    assert "nao importa" not in bruto  # chave com "cpf" é redigida inteira
    assert "[CART_1]" in bruto


def test_configurar_idempotente(monkeypatch):
    monkeypatch.setattr(observabilidade, "_configurado", False)
    observabilidade.configurar()
    observabilidade.configurar()
    assert observabilidade._configurado
