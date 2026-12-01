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
    for padrao in ("data/**", "db/**", "evals/results/*.json"):
        assert padrao in func["includeFiles"]
    for padrao in ("tests/**", "evals/results/tmp/**"):
        assert padrao in func["excludeFiles"]
    assert cfg["regions"] == ["gru1"]


def test_cron_de_retencao_diario():
    # Hobby: no máximo 1x por dia (expressão mais frequente falha no deploy); horário em UTC.
    cfg = json.loads((RAIZ / "vercel.json").read_text(encoding="utf-8"))
    (cron,) = cfg["crons"]
    assert cron["path"] == "/api/cron/retencao"
    minuto, hora, dia, mes, semana = cron["schedule"].split()
    assert minuto.isdigit() and hora.isdigit() and (dia, mes, semana) == ("*", "*", "*")


def test_links_externos_num_unico_ponto():
    for pagina in ("index.html", "painel.html"):
        html = (PUBLIC / pagina).read_text(encoding="utf-8")
        assert "SEU-USUARIO" not in html
        assert "<!-- TROCAR: link do GitHub" in html
        assert 'data-link="repo"' in html and "/assets/links.js" in html
        assert 'href="/legado' not in html  # legado não é público
    assert "HEALTHATEND_LINKS" in (PUBLIC / "assets" / "links.js").read_text(encoding="utf-8")


def test_chat_js_nao_mostra_motivo_interno():
    js = (PUBLIC / "assets" / "chat.js").read_text(encoding="utf-8")
    assert "d.handoff.motivo" not in js and "item.motivo" not in js
    assert "https?:" not in js  # links externos no markdown viram texto puro


def test_kpi_sem_transferencia_com_definicao():
    html = (PUBLIC / "painel.html").read_text(encoding="utf-8")
    assert "Resolvidas sem humano" not in html
    assert "Conversas sem transferência para humano" in html
    assert "Não é taxa de resolução" in html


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
    # o site convida a usar qualquer carteirinha (cadastro aberto na demonstração)
    assert "qualquer carteirinha" in html


def test_site_nao_carrega_nada_de_terceiros():
    # Fontes e scripts são servidos pelo próprio site: nenhum IP do visitante vai a terceiros.
    for arq in [*PUBLIC.glob("*.html"), *PUBLIC.glob("assets/**/*.css")]:
        texto = arq.read_text(encoding="utf-8")
        for host in ("googleapis", "gstatic", "cdn.", "unpkg", "jsdelivr", "googletagmanager"):
            assert host not in texto, f"{arq.name} carrega {host}"
    for f in (PUBLIC / "assets" / "fontes").glob("*.woff2"):
        assert f.stat().st_size > 1000


def test_pagina_de_privacidade_e_linkada_e_completa():
    pagina = (PUBLIC / "privacidade.html").read_text(encoding="utf-8")
    for trecho in (
        "fictícia",
        "inteligência artificial",
        "192",
        "188",
        "24 horas",
        "30 dias",
        "Anthropic",
        "sessionStorage",
        "Seus direitos",
        "licença MIT",
    ):
        assert trecho in pagina
    assert 'href="/privacidade"' in (PUBLIC / "index.html").read_text(encoding="utf-8")
