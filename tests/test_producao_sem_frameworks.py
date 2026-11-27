"""A Vercel instala só as dependências principais: o caminho de produção não pode importar
mcp/langgraph/langchain (extra `frameworks`). Roda num processo novo que BLOQUEIA esses
pacotes e importa a API, a fábrica do serviço padrão e o núcleo de ferramentas."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
BLOQUEADOS = ("mcp", "langgraph", "langchain_core", "langchain_anthropic", "psycopg")


def test_main_importa_sem_os_frameworks():
    codigo = textwrap.dedent(
        f"""
        import importlib.abc, sys

        class Bloqueio(importlib.abc.MetaPathFinder):
            def find_spec(self, nome, path=None, target=None):
                if nome.split(".")[0] in {BLOQUEADOS!r}:
                    raise ImportError("bloqueado no teste: " + nome)

        sys.meta_path.insert(0, Bloqueio())
        import app.main, app.atendimento, app.ferramentas, app.orquestradores
        app.atendimento.criar_servico_padrao  # existe sem os frameworks
        """
    )
    r = subprocess.run(
        [sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 0, r.stderr[-2000:]


def test_frameworks_fora_das_dependencias_principais():
    projeto = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    principais = " ".join(projeto["dependencies"]).lower()
    for pacote in ("mcp", "langgraph", "langchain", "psycopg"):
        assert pacote not in principais
        assert any(pacote in d for d in projeto["optional-dependencies"]["frameworks"])
