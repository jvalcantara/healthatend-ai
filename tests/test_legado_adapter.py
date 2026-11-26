from datetime import date

import httpx
import pytest

from app.adapters.legado import (
    BeneficiarioInativo,
    BeneficiarioNaoEncontrado,
    HorarioIndisponivel,
    LegadoClient,
    LegadoIndisponivel,
)
from app.models import Especialidade, Plano, Situacao


async def test_consulta_beneficiario(legado, paciente_ativo):
    b = await legado.consultar_beneficiario(paciente_ativo["carteirinha"])
    assert b.nome == paciente_ativo["nome"].title()
    assert b.plano == Plano(paciente_ativo["plano"])
    assert b.situacao == Situacao.ATIVO
    assert b.nascimento == date.fromisoformat(paciente_ativo["nascimento"])


async def test_beneficiario_inexistente(legado):
    with pytest.raises(BeneficiarioNaoEncontrado):
        await legado.consultar_beneficiario("VS-000000000")


async def test_busca_horarios_e_agenda(legado, paciente_ativo, proxima_semana):
    horarios = await legado.buscar_horarios(Especialidade.CARD, proxima_semana, dias=14)
    assert horarios, "deveria haver horários de cardiologia em 14 dias"
    h = horarios[0]

    ag = await legado.agendar(paciente_ativo["carteirinha"], h.cod_medico, h.data_hora)
    assert ag.numero.startswith("AG")

    # o horário some da agenda e não pode ser marcado de novo
    depois = await legado.buscar_horarios(Especialidade.CARD, proxima_semana, dias=14)
    assert h not in depois
    with pytest.raises(HorarioIndisponivel):
        await legado.agendar(paciente_ativo["carteirinha"], h.cod_medico, h.data_hora)

    lista = await legado.listar_agendamentos(paciente_ativo["carteirinha"])
    assert [a.numero for a in lista] == [ag.numero]
    assert lista[0].especialidade == Especialidade.CARD

    cancel = await legado.cancelar(ag.numero)
    assert cancel.numero == ag.numero
    assert await legado.listar_agendamentos(paciente_ativo["carteirinha"]) == []


async def test_suspenso_nao_agenda(legado, paciente_suspenso, proxima_semana):
    h = (await legado.buscar_horarios(Especialidade.CLIN, proxima_semana, dias=14))[0]
    with pytest.raises(BeneficiarioInativo):
        await legado.agendar(paciente_suspenso["carteirinha"], h.cod_medico, h.data_hora)


class _FalhaNaPrimeira(httpx.AsyncBaseTransport):
    """Deixa a requisição chegar ao legado (efetiva a escrita!) e devolve 502 na 1ª vez."""

    def __init__(self, app):
        self.inner = httpx.ASGITransport(app=app)
        self.vistos: set[str] = set()

    async def handle_async_request(self, request):
        resp = await self.inner.handle_async_request(request)
        chave = f"{request.method} {request.url.path}"
        if chave not in self.vistos:
            self.vistos.add(chave)
            await resp.aread()
            return httpx.Response(502, text="<h1>502 Bad Gateway</h1>")
        return resp


async def test_retry_com_idempotencia_nao_duplica(legado_instavel, paciente_ativo, proxima_semana):
    """O pior caso de integração: o legado grava e a resposta se perde.

    O adapter tenta de novo com o MESMO protocolo, e o legado devolve o agendamento já
    criado em vez de duplicar.
    """
    _, app = legado_instavel
    transporte = _FalhaNaPrimeira(app)
    cliente = LegadoClient(
        http=httpx.AsyncClient(transport=transporte, base_url="http://legado"),
        backoff_base=0.0,
    )
    h = (await cliente.buscar_horarios(Especialidade.DERM, proxima_semana, dias=14))[0]
    ag = await cliente.agendar(paciente_ativo["carteirinha"], h.cod_medico, h.data_hora)

    agendamentos = await cliente.listar_agendamentos(paciente_ativo["carteirinha"])
    assert [a.numero for a in agendamentos] == [ag.numero]  # exatamente um
    assert cliente.stats["retries"] >= 2  # buscar + agendar + listar falharam na 1ª
    await cliente.aclose()


async def test_xml_truncado_e_retentado():
    chamadas = {"n": 0}

    def handler(request):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            return httpx.Response(200, content=b'<?xml version="1.0"?><SISAG><RET COD="00"')
        return httpx.Response(
            200,
            content=(
                '<?xml version="1.0" encoding="ISO-8859-1"?><SISAG><RET COD="00"/><BENEF>'
                "<NR_CART>VS-123456789</NR_CART><NM_BENEF>JOS\xc9 SOUZA</NM_BENEF>"
                "<DT_NASC>01021980</DT_NASC><CD_PLANO>02</CD_PLANO><FL_ODONTO>N</FL_ODONTO>"
                "<DT_ADESAO>20250101</DT_ADESAO><ST_BENEF>A</ST_BENEF></BENEF></SISAG>"
            ).encode("iso-8859-1"),
        )

    cliente = LegadoClient(
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x"),
        backoff_base=0.0,
    )
    b = await cliente.consultar_beneficiario("VS-123456789")
    assert b.nome == "José Souza"  # latin-1 decodificado certo
    assert chamadas["n"] == 2


async def test_desiste_apos_tentativas():
    cliente = LegadoClient(
        http=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(503)), base_url="http://x"
        ),
        backoff_base=0.0,
        tentativas=3,
    )
    with pytest.raises(LegadoIndisponivel):
        await cliente.consultar_beneficiario("VS-123456789")
    assert cliente.stats == {"chamadas": 1, "retries": 2, "falhas_definitivas": 1}


async def test_timeout_e_retentado():
    chamadas = {"n": 0}

    def handler(request):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            raise httpx.ReadTimeout("travou", request=request)
        return httpx.Response(200, content=b'<SISAG><RET COD="04" MSG="NAO LOCALIZADO"/></SISAG>')

    cliente = LegadoClient(
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x"),
        backoff_base=0.0,
    )
    with pytest.raises(BeneficiarioNaoEncontrado):  # erro de negócio NÃO é retentado
        await cliente.consultar_beneficiario("VS-000000000")
    assert chamadas["n"] == 2
