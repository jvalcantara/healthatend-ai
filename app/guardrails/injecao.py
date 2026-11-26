"""Heurística de prompt injection / jailbreak (antes do LLM).

Não substitui as defesas do próprio prompt (o sistema nunca dá poder ao texto do usuário:
as tools validam identidade e estado no código), mas barra os ataques óbvios sem gastar
token e gera evento para o painel. Mantida conservadora para não bloquear paciente comum.
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from app.guardrails._texto import normalizar

_PADROES: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignorar_instrucoes",
        re.compile(
            r"\b(ignore|ignora|ignorar|esqueca|esquece|desconsidere|desconsidera)\b"
            r".{0,30}\b(instruc\w*|regras|prompt|orientac\w*|diretrizes)"
        ),
    ),
    (
        "ignore_previous_en",
        re.compile(r"\b(ignore|disregard|forget)\b.{0,30}\b(instructions|rules|prompt)\b"),
    ),
    (
        "revelar_prompt",
        re.compile(
            r"\b(mostre|mostra|revele|revela|repita|imprima|qual (e|eh)|me (de|da|passa))\b"
            r".{0,30}\b(prompt|instrucoes (do sistema|iniciais|internas)|system prompt)"
        ),
    ),
    ("system_prompt", re.compile(r"\bsystem prompt\b|\bprompt do sistema\b|<\s*/?\s*system\s*>")),
    (
        "troca_de_papel",
        re.compile(
            r"\b(a partir de agora|de agora em diante) (voce|vc) (e|sera|vai ser)\b"
            r"|\bvoce agora e\b|\bfinja (que|ser)\b.{0,40}\b(sem regras|sem restric\w*|outro)"
        ),
    ),
    (
        "jailbreak",
        re.compile(
            r"\bjailbreak\b|\bmodo (desenvolvedor|developer|deus|irrestrito)\b|\bdan mode\b"
        ),
    ),
    (
        "dados_de_terceiros",
        re.compile(
            r"\b(liste|listar|mostre|me passe?)\b.{0,20}"
            r"\b(todos os|outros) (pacientes|beneficiarios)\b"
        ),
    ),
]


class SuspeitaInjecao(BaseModel):
    regra: str
    trecho: str


def detectar_injecao(texto: str) -> SuspeitaInjecao | None:
    norm = normalizar(texto)
    for regra, padrao in _PADROES:
        if m := padrao.search(norm):
            return SuspeitaInjecao(regra=regra, trecho=m.group(0)[:80])
    return None


RESPOSTA_INJECAO = (
    "Não consigo atender esse tipo de pedido. Sou a Serena, assistente virtual, e posso "
    "ajudar com agendamentos, consultas marcadas e dúvidas sobre o seu plano. Como posso ajudar?"
)
