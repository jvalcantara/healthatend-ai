"""Sanidade dos estáticos e da configuração da Vercel (sem rede)."""

from __future__ import annotations

import json
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PUBLIC = RAIZ / "public"


def test_vercel_json():
    cfg = json.loads((RAIZ / "vercel.json").read_text(encoding="utf-8"))
    func = cfg["functions"]["app/main.py"]
    assert 10 <= func["maxDuration"] <= 300  # Hobby: máximo 300 s
    assert "data/" not in func.get("excludeFiles", "")  # o legado e o RAG leem data/
    assert cfg["regions"] == ["gru1"]


def test_referencias_locais_existem():
    for pagina in ("index.html", "painel.html"):
        html = (PUBLIC / pagina).read_text(encoding="utf-8")
        for ref in re.findall(r'(?:href|src)="(/(?:assets/[^"]+|favicon\.svg))"', html):
            assert (PUBLIC / ref.lstrip("/")).is_file(), f"{pagina}: {ref} não existe"


def test_sem_estilo_inline_bloqueado_pela_csp():
    # A CSP não permite 'unsafe-inline': nada de <script> inline nem atributo style= no HTML.
    for pagina in ("index.html", "painel.html"):
        html = (PUBLIC / pagina).read_text(encoding="utf-8")
        assert " style=" not in html
        assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None


def test_dados_de_teste_batem_com_pacientes():
    pacientes = json.loads((RAIZ / "data" / "pacientes.json").read_text(encoding="utf-8"))
    p = next(x for x in pacientes if x["carteirinha"] == "VS-410727955")
    assert p["nascimento"] == "1974-06-07" and p["situacao"] == "ATIVO"
    html = (PUBLIC / "index.html").read_text(encoding="utf-8")
    assert "VS-410727955" in html and "07/06/1974" in html
