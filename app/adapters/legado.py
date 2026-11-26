"""Adapter do SISAG (sistema legado). Única porta de entrada para o legado.

Responsabilidades:
- traduzir XML latin-1 com campos crípticos em modelos Pydantic limpos
- transformar códigos de retorno do corpo em exceções de domínio
- resiliência: timeout, retry com backoff exponencial + jitter
- idempotência em escrita: toda marcação leva um protocolo do cliente, então repetir a
  chamada depois de uma falha nunca cria agendamento duplicado
"""

from __future__ import annotations

import asyncio
import logging
import random
import uuid
from datetime import date, datetime
from xml.etree.ElementTree import Element

import httpx
from defusedxml import ElementTree as SafeET

from app.models import (
    Agendamento,
    Beneficiario,
    Cancelamento,
    Especialidade,
    Horario,
    Plano,
    Situacao,
)

log = logging.getLogger(__name__)

PLANOS = {"01": Plano.ESSENCIAL, "02": Plano.INTEGRAL}
SITUACOES = {"A": Situacao.ATIVO, "S": Situacao.SUSPENSO, "C": Situacao.CANCELADO}


# ---------------------------------------------------------------- exceções de domínio
class ErroLegado(Exception):
    """Erro de negócio retornado pelo legado (não adianta tentar de novo)."""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(f"[{codigo}] {mensagem}")
        self.codigo = codigo
        self.mensagem = mensagem


class BeneficiarioNaoEncontrado(ErroLegado): ...


class HorarioIndisponivel(ErroLegado): ...


class BeneficiarioInativo(ErroLegado): ...


class LimiteAgendamentos(ErroLegado): ...


class AgendamentoNaoEncontrado(ErroLegado): ...


class LegadoIndisponivel(Exception):
    """O legado não respondeu direito após todas as tentativas."""


class _FalhaTransitoria(Exception):
    """Falha que vale tentar de novo (rede, 5xx, XML truncado)."""


ERROS_POR_CODIGO: dict[str, type[ErroLegado]] = {
    "04": BeneficiarioNaoEncontrado,
    "10": HorarioIndisponivel,
    "11": BeneficiarioInativo,
    "12": LimiteAgendamentos,
    "30": AgendamentoNaoEncontrado,
}


# ---------------------------------------------------------------- cliente
class LegadoClient:
    def __init__(
        self,
        base_url: str = "http://localhost:8090",
        *,
        timeout: float = 5.0,
        tentativas: int = 3,
        backoff_base: float = 0.3,
        http: httpx.AsyncClient | None = None,
    ):
        self.tentativas = tentativas
        self.backoff_base = backoff_base
        self._http = http or httpx.AsyncClient(base_url=base_url, timeout=timeout)
        # métricas simples para o /metrics e para o README
        self.stats = {"chamadas": 0, "retries": 0, "falhas_definitivas": 0}

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---------------------------------------------------------- infraestrutura
    async def _chamar(self, metodo: str, caminho: str, **kwargs) -> Element:
        self.stats["chamadas"] += 1
        ultimo_erro: Exception | None = None
        for tentativa in range(1, self.tentativas + 1):
            try:
                resp = await self._http.request(metodo, caminho, **kwargs)
                if resp.status_code >= 500:
                    raise _FalhaTransitoria(f"HTTP {resp.status_code}")
                resp.raise_for_status()
                try:
                    raiz = SafeET.fromstring(resp.content)  # respeita o encoding declarado
                except SafeET.ParseError as e:
                    raise _FalhaTransitoria(f"XML inválido: {e}") from e
                self._checar_retorno(raiz)
                return raiz
            except (httpx.TimeoutException, httpx.TransportError, _FalhaTransitoria) as e:
                ultimo_erro = e
                if tentativa == self.tentativas:
                    break
                self.stats["retries"] += 1
                espera = self.backoff_base * 2 ** (tentativa - 1) * random.uniform(0.8, 1.2)
                log.warning(
                    "legado falhou (%s %s, tentativa %d/%d): %s; nova tentativa em %.2fs",
                    metodo,
                    caminho,
                    tentativa,
                    self.tentativas,
                    e,
                    espera,
                )
                await asyncio.sleep(espera)
        self.stats["falhas_definitivas"] += 1
        raise LegadoIndisponivel(f"{metodo} {caminho}: {ultimo_erro}") from ultimo_erro

    @staticmethod
    def _checar_retorno(raiz: Element) -> None:
        ret = raiz.find("RET")
        if ret is None:
            raise _FalhaTransitoria("resposta sem elemento RET")
        codigo = ret.get("COD", "")
        if codigo == "00":
            return
        erro = ERROS_POR_CODIGO.get(codigo, ErroLegado)
        raise erro(codigo, ret.get("MSG", ""))

    @staticmethod
    def _txt(el: Element, tag: str) -> str:
        filho = el.find(tag)
        return (filho.text or "").strip() if filho is not None else ""

    # ---------------------------------------------------------- operações
    async def consultar_beneficiario(self, carteirinha: str) -> Beneficiario:
        raiz = await self._chamar(
            "GET", "/cgi-bin/sisag/benef.xml", params={"NR_CART": carteirinha}
        )
        b = raiz.find("BENEF")
        return Beneficiario(
            carteirinha=self._txt(b, "NR_CART"),
            nome=self._txt(b, "NM_BENEF").title(),
            nascimento=datetime.strptime(self._txt(b, "DT_NASC"), "%d%m%Y").date(),
            plano=PLANOS[self._txt(b, "CD_PLANO")],
            odonto=self._txt(b, "FL_ODONTO") == "S",
            adesao=datetime.strptime(self._txt(b, "DT_ADESAO"), "%Y%m%d").date(),
            situacao=SITUACOES[self._txt(b, "ST_BENEF")],
        )

    async def buscar_horarios(
        self,
        especialidade: Especialidade,
        a_partir_de: date,
        dias: int = 7,
        unidade: str | None = None,
    ) -> list[Horario]:
        params = {
            "CD_ESPEC": especialidade.value,
            "DT_INI": f"{a_partir_de:%Y%m%d}",
            "QT_DIAS": dias,
        }
        if unidade:
            params["CD_UNID"] = unidade
        try:
            raiz = await self._chamar("GET", "/cgi-bin/sisag/agenda.xml", params=params)
        except ErroLegado as e:
            if e.codigo == "20":  # especialidade sem profissional
                return []
            raise
        return [
            Horario(
                cod_medico=self._txt(h, "CD_MED"),
                medico=self._txt(h, "NM_MED").title(),
                unidade=self._txt(h, "CD_UNID"),
                data_hora=datetime.strptime(self._txt(h, "DT_HR"), "%Y%m%d%H%M"),
            )
            for h in raiz.findall("HORARIO")
        ]

    async def agendar(
        self,
        carteirinha: str,
        cod_medico: str,
        data_hora: datetime,
        protocolo: str | None = None,
    ) -> Agendamento:
        protocolo = protocolo or uuid.uuid4().hex  # mesmo protocolo em todas as tentativas
        raiz = await self._chamar(
            "POST",
            "/cgi-bin/sisag/marcar",
            data={
                "NR_CART": carteirinha,
                "CD_MED": cod_medico,
                "DT_HR": f"{data_hora:%Y%m%d%H%M}",
                "NR_PROT_CLI": protocolo,
            },
        )
        return Agendamento(
            numero=self._txt(raiz, "NR_AGEND"), cod_medico=cod_medico, data_hora=data_hora
        )

    async def listar_agendamentos(self, carteirinha: str) -> list[Agendamento]:
        raiz = await self._chamar(
            "GET", "/cgi-bin/sisag/agendamentos.xml", params={"NR_CART": carteirinha}
        )
        return [
            Agendamento(
                numero=self._txt(a, "NR_AGEND"),
                cod_medico=self._txt(a, "CD_MED"),
                medico=self._txt(a, "NM_MED").title(),
                especialidade=Especialidade(self._txt(a, "CD_ESPEC")),
                unidade=self._txt(a, "CD_UNID"),
                data_hora=datetime.strptime(self._txt(a, "DT_HR"), "%Y%m%d%H%M"),
            )
            for a in raiz.findall("AGEND")
        ]

    async def cancelar(self, numero: str) -> Cancelamento:
        raiz = await self._chamar("POST", "/cgi-bin/sisag/desmarcar", data={"NR_AGEND": numero})
        return Cancelamento(numero=numero, gerou_ocorrencia=self._txt(raiz, "FL_OCORR") == "S")
