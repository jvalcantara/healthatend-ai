"""Modelos de domínio. Tudo que cruza fronteira (legado, LLM, API) passa por aqui."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Plano(StrEnum):
    ESSENCIAL = "ESSENCIAL"
    INTEGRAL = "INTEGRAL"


class Situacao(StrEnum):
    ATIVO = "ATIVO"
    SUSPENSO = "SUSPENSO"
    CANCELADO = "CANCELADO"


class Especialidade(StrEnum):
    CLIN = "CLIN"
    CARD = "CARD"
    PED = "PED"
    GIN = "GIN"
    DERM = "DERM"
    ORTO = "ORTO"
    ODON = "ODON"


class Beneficiario(BaseModel):
    carteirinha: str
    nome: str
    nascimento: date
    plano: Plano
    odonto: bool
    adesao: date
    situacao: Situacao
    demonstracao: bool = False  # visitante do cadastro aberto: nascimento não é conferido

    def dias_desde_adesao(self, hoje: date | None = None) -> int:
        return ((hoje or date.today()) - self.adesao).days


class Horario(BaseModel):
    cod_medico: str
    medico: str
    unidade: str
    data_hora: datetime


class Agendamento(BaseModel):
    numero: str
    cod_medico: str
    medico: str | None = None
    especialidade: Especialidade | None = None
    unidade: str | None = None
    data_hora: datetime | None = None


class Cancelamento(BaseModel):
    numero: str
    gerou_ocorrencia: bool = Field(
        description="True se cancelado com menos de 24h (conta como falta no cadastro)."
    )
