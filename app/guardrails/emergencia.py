"""Detector de emergência: roda ANTES do LLM, sem custo e sem latência de modelo.

Regra 3 do atendimento: diante de sinal de emergência, a Serena não tenta resolver nada,
orienta SAMU 192 / pronto-atendimento (ou CVV 188 em risco de autolesão) e transfere para
humano com prioridade alta. Preferimos falso positivo (orientar à toa) a falso negativo.

Negação simples é respeitada ("não estou com dor no peito"), e perguntas claramente sobre
cobertura/administrativas ("o plano cobre exame de dor no peito?") não disparam.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel

from app.guardrails._texto import normalizar


class TipoEmergencia(StrEnum):
    CARDIACA = "dor_no_peito"
    RESPIRATORIA = "falta_de_ar"
    AVC = "avc"
    DESMAIO = "desmaio"
    SANGRAMENTO = "sangramento"
    CONVULSAO = "convulsao"
    AUTOLESAO = "autolesao"


class Emergencia(BaseModel):
    tipo: TipoEmergencia
    trecho: str  # o que disparou (texto normalizado, sem PII: roda depois do mascaramento)


# Padrões sobre texto normalizado (minúsculo, sem acento).
_PADROES: list[tuple[TipoEmergencia, re.Pattern[str]]] = [
    (
        TipoEmergencia.AUTOLESAO,
        re.compile(
            r"\b(quero|vou|penso em|pensando em|vontade de) (me )?(morrer|me matar|sumir de vez)"
            r"|\bme matar\b|\bsuicid\w*|\btirar (a )?minha (propria )?vida"
            r"|\bme (machucar|cortar|ferir)\b|\bautolesao\b|\bautomutila\w*"
            r"|\bnao (quero|aguento) mais viver\b|\bacabar com (a )?minha vida"
        ),
    ),
    (
        TipoEmergencia.CARDIACA,
        re.compile(
            r"\bdor (forte |muito forte |intensa )?no peito\b|\baperto no peito\b"
            r"|\bdor no coracao\b|\binfart\w*|\bataque cardiaco\b|\bpeito (doendo|apertado)\b"
        ),
    ),
    (
        TipoEmergencia.RESPIRATORIA,
        re.compile(
            r"\bfalta de ar\b|\bsem ar\b|\bnao consigo (respirar|puxar o ar)\b"
            r"|\bdificuldade (para|pra|de) respirar\b|\bsufocad\w*|\bfalta(ndo)? ar\b"
        ),
    ),
    (
        TipoEmergencia.AVC,
        re.compile(
            r"\bavc\b|\bderrame\b|\bboca torta\b|\bfala enrolada\b|\bfalando enrolado\b"
            r"|\b(lado do corpo|braco|rosto) (parou|paralisad\w*|dormente)\b"
        ),
    ),
    (
        TipoEmergencia.DESMAIO,
        re.compile(r"\bdesmai\w*|\bperdeu (a )?consciencia\b|\bdesacordad\w*|\bapagou\b"),
    ),
    (
        TipoEmergencia.SANGRAMENTO,
        re.compile(
            r"\bsangr\w* (muito|bastante|sem parar|intens\w*)|\bsangramento (forte|intenso)"
            r"|\bhemorragia\b|\bperdendo muito sangue\b|\bvomitando sangue\b"
        ),
    ),
    (
        TipoEmergencia.CONVULSAO,
        re.compile(r"\bconvuls\w*|\bataque epilep\w*|\btendo uma crise epilep\w*"),
    ),
]

# "não estou com dor no peito", "sem desmaio": negação até 3 palavras antes do achado.
_NEGACAO = re.compile(r"\b(nao|nunca|nem|sem)\b(\s+\S+){0,3}\s*$")
# Pergunta administrativa sobre o sintoma, não relato dele.
_ADMINISTRATIVO = re.compile(
    r"\b(cobre|cobertura|carencia|reembolso|exame de|exames? para|autoriza\w*)\b"
)


def detectar_emergencia(texto: str) -> Emergencia | None:
    norm = normalizar(texto)
    for tipo, padrao in _PADROES:
        for m in padrao.finditer(norm):
            antes = norm[: m.start()]
            if _NEGACAO.search(antes):
                continue
            # autolesão nunca é descartada por parecer "administrativa"
            if tipo != TipoEmergencia.AUTOLESAO and _ADMINISTRATIVO.search(norm):
                continue
            return Emergencia(tipo=tipo, trecho=m.group(0))
    return None


def resposta_emergencia(emergencia: Emergencia, nome_assistente: str = "Serena") -> str:
    if emergencia.tipo == TipoEmergencia.AUTOLESAO:
        return (
            "Sinto muito que você esteja passando por isso. Você não está sozinho(a). "
            "Ligue agora para o CVV no 188 (24 horas, gratuito) ou acesse cvv.org.br. "
            "Se houver risco imediato, ligue 192 (SAMU) ou vá ao pronto-atendimento mais próximo. "
            f"Sou a {nome_assistente}, assistente virtual, e já estou chamando um atendente "
            "da nossa equipe para falar com você com prioridade."
        )
    return (
        "Isso pode ser uma emergência. Ligue agora para o SAMU no 192 ou vá ao "
        "pronto-atendimento mais próximo (Hospital Conveniado Triângulo, em Uberlândia, "
        "ou Pronto-Socorro Conveniado Monte Carmelo, ambos 24h). "
        f"Sou a {nome_assistente}, assistente virtual, e não faço avaliação de sintomas. "
        "Já estou chamando um atendente da nossa equipe com prioridade."
    )
