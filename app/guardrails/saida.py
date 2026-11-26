"""Política de saída: verificação determinística DEPOIS do LLM, antes de desmascarar.

1. PII: o texto do modelo só pode conter tokens que existem no cofre DESTA conversa.
   Token desconhecido (de outra conversa, inventado ou injetado) é removido. Qualquer PII
   "crua" (CPF, carteirinha, e-mail, telefone) que apareça é removida também: o modelo
   nunca recebeu PII real, então PII crua na saída é sinal de vazamento.
2. Clínico: a Serena não dá diagnóstico, prescrição nem posologia (regra 2). Se o texto
   parecer fazer isso, é trocado por uma resposta segura.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from app.guardrails._texto import normalizar
from app.guardrails.pii import CofrePII, encontrar_tokens

DADO_REMOVIDO = "[dado removido]"

_CLINICO: list[tuple[str, re.Pattern[str]]] = [
    (
        "diagnostico",
        re.compile(
            r"\b(voce|vc) (provavelmente |deve |pode )?(tem|esta com|estar com|ter) "
            r"(um |uma )?(quadro de |caso de )?\w*(ite|ose|gripe|virose|infarto|avc|dengue|covid)\b"
            r"|\b(o|seu) diagnostico (e|seria|provavel)\b|\bisso (e|parece|parece ser) (um |uma )?"
            r"(caso de |quadro de )?\w*(ite|ose|virose|infarto|alergia)\b"
        ),
    ),
    (
        "prescricao",
        re.compile(
            r"\b(tome|tomar|use|usar|aplique|recomendo|sugiro|indico)\b.{0,30}"
            r"\b(\d+ ?(mg|ml|gotas|comprimidos?)|comprimidos?|antibiotico\w*|dipirona|paracetamol"
            r"|ibuprofeno|amoxicilina|remedio|medicamento)\b"
            r"|\b\d+ ?mg\b.{0,20}\b(de \d+ em \d+|por dia|ao dia|vezes)\b|\bposologia\b"
        ),
    ),
]

RESPOSTA_CLINICA_SEGURA = (
    "Não posso avaliar sintomas, dar diagnóstico nem orientar sobre medicamentos. "
    "Quem pode fazer isso é um médico. Posso agendar uma consulta para você? "
    "Se for urgente, ligue 192 (SAMU) ou procure o pronto-atendimento."
)


class ResultadoSaida(BaseModel):
    texto: str
    acionados: list[str] = Field(default_factory=list)  # tipos de guardrail disparados

    @property
    def ok(self) -> bool:
        return not self.acionados


def verificar_saida(texto: str, cofre: CofrePII) -> ResultadoSaida:
    acionados: list[str] = []

    # 1a. tokens que não pertencem a esta conversa
    for token in set(encontrar_tokens(texto)):
        if not cofre.contem(token):
            texto = texto.replace(token, DADO_REMOVIDO)
            if "pii_token_desconhecido" not in acionados:
                acionados.append("pii_token_desconhecido")

    # 1b. PII crua: um cofre descartável detecta; trocamos cada achado. Datas ficam de fora:
    # o modelo nunca recebeu a data real do paciente, e datas de consulta são legítimas.
    sonda = CofrePII()
    mascarado = sonda.mascarar(texto, datas=False)
    if sonda.tokens:
        texto = mascarado
        for token in sonda.tokens:
            texto = texto.replace(token, DADO_REMOVIDO)
        acionados.append("pii_crua")

    # 2. diagnóstico / prescrição
    norm = normalizar(texto)
    for tipo, padrao in _CLINICO:
        if padrao.search(norm):
            acionados.append(tipo)
            texto = RESPOSTA_CLINICA_SEGURA
            break

    return ResultadoSaida(texto=texto, acionados=acionados)
