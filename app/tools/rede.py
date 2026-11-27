"""Catálogo estático da rede (unidades, especialidades, médicos), lido de data/rede.json."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

CAMINHO_REDE = Path(__file__).resolve().parents[2] / "data" / "rede.json"


@lru_cache
def rede() -> dict:
    return json.loads(CAMINHO_REDE.read_text(encoding="utf-8"))


def especialidades() -> dict[str, str]:
    return dict(rede()["especialidades"])


def unidades() -> dict[str, dict]:
    return {u["cod"]: u for u in rede()["unidades"]}


def nome_unidade(cod: str) -> str:
    u = unidades().get(cod)
    return f"{u['nome']} ({u['cidade']})" if u else cod


def resolver_especialidade(texto: str) -> str | None:
    """Aceita código ("CARD") ou nome ("cardiologia", "Cardiologista")."""
    from app.guardrails._texto import normalizar

    t = normalizar(texto)
    if t in _APELIDOS:
        return _APELIDOS[t]
    for cod, nome in especialidades().items():
        n = normalizar(nome)
        if t == cod.lower() or t == n:
            return cod
        if len(t) >= 5 and (t.startswith(n[:6]) or n.startswith(t[:6])):
            return cod
    return None


_APELIDOS = {
    "dentista": "ODON",
    "dente": "ODON",
    "odonto": "ODON",
    "clinico": "CLIN",
    "medico geral": "CLIN",
    "cardio": "CARD",
    "gineco": "GIN",
    "derma": "DERM",
    "orto": "ORTO",
}


def resolver_unidade(texto: str) -> str | None:
    from app.guardrails._texto import normalizar

    t = normalizar(texto)
    for cod, u in unidades().items():
        if t == cod.lower() or t in normalizar(u["nome"]) or normalizar(u["nome"]).endswith(t):
            return cod
    return None


def medico(cod: str) -> dict | None:
    """Médico do catálogo pelo código (ex.: "M002"): especialidade, unidade, turno."""
    cod = cod.strip().upper()
    return next((m for m in rede()["medicos"] if m["cod"] == cod), None)
