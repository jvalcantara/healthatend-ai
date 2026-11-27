"""Chunking do manual (markdown) respeitando a estrutura do documento.

Regras:
- Cada seção `##` / subseção `###` é uma fronteira dura: um chunk nunca mistura seções.
- O texto introdutório de uma seção que tem subseções (ex.: "4. Como agendar" antes de "4.1")
  vira um chunk próprio.
- Tabelas markdown são atômicas: nunca são cortadas, mesmo passando do tamanho alvo
  (uma linha de tabela sem o cabeçalho perde o significado).
- Dentro de uma seção, blocos (parágrafos, listas, tabelas) são agrupados até `tamanho_alvo`
  caracteres; ao estourar, o próximo chunk começa repetindo o(s) último(s) bloco(s) de até
  `overlap` caracteres (overlap por bloco, para não cortar frase no meio).
- Id estável: `manual#<numero>-<slug>#<i>` (ex.: `manual#3-carencias#0`). Muda só se o título
  da seção mudar, então dá para fazer upsert idempotente e citar fontes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.context.texto import normalizar

DIR_DATA = Path(__file__).resolve().parents[2] / "data"
CAMINHO_MANUAL = DIR_DATA / "manual_plano.md"

_TITULO = re.compile(r"^(#{2,3})\s+(.+?)\s*$")
_NUMERO = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+(.*)$")


@dataclass(frozen=True)
class Chunk:
    id: str
    secao: str  # legível: "3. Carências" ou "2.1 Plano Essencial"
    caminho: tuple[str, ...]  # hierarquia: ("2. Planos disponíveis", "2.1 Plano Essencial")
    texto: str  # texto original do chunk (o que vai para o LLM)
    numero: str = ""  # "3", "2.1"... usado nas avaliações

    @property
    def cabecalho(self) -> str:
        return " > ".join(self.caminho)

    def texto_indexavel(self, cabecalho_contextual: bool = True) -> str:
        """Texto usado para embedding/busca. Com cabeçalho contextual, o chunk carrega o título
        da seção e da seção-mãe (um chunk "Não cobre internação" sabe que é do Plano Essencial)."""
        return f"{self.cabecalho}\n{self.texto}" if cabecalho_contextual else self.texto


@dataclass
class _Secao:
    titulo: str
    caminho: tuple[str, ...]
    linhas: list[str] = field(default_factory=list)


def slug(texto: str) -> str:
    return "-".join(normalizar(texto).split())


def _blocos(linhas: list[str]) -> list[str]:
    """Separa em blocos: parágrafos, listas contíguas e tabelas inteiras."""
    blocos: list[str] = []
    atual: list[str] = []
    em_tabela = False
    for linha in linhas:
        eh_tabela = linha.lstrip().startswith("|")
        if not linha.strip():
            if atual and not em_tabela:
                blocos.append("\n".join(atual))
                atual = []
            continue
        if eh_tabela != em_tabela and atual:
            blocos.append("\n".join(atual))
            atual = []
        em_tabela = eh_tabela
        atual.append(linha.rstrip())
    if atual:
        blocos.append("\n".join(atual))
    return blocos


def _agrupar(blocos: list[str], tamanho_alvo: int, overlap: int) -> list[str]:
    grupos: list[list[str]] = []
    atual: list[str] = []
    for bloco in blocos:
        tamanho_atual = sum(len(b) + 2 for b in atual)
        if atual and tamanho_atual + len(bloco) > tamanho_alvo:
            grupos.append(atual)
            # overlap: carrega blocos finais (exceto tabelas) que caibam em `overlap` chars
            carregar: list[str] = []
            for b in reversed(atual):
                if b.lstrip().startswith("|") or sum(map(len, carregar)) + len(b) > overlap:
                    break
                carregar.insert(0, b)
            atual = carregar
        atual.append(bloco)
    if atual:
        grupos.append(atual)
    return ["\n\n".join(g) for g in grupos]


def _secoes(markdown: str) -> list[_Secao]:
    secoes: list[_Secao] = []
    mae: str | None = None
    atual: _Secao | None = None
    for linha in markdown.splitlines():
        m = _TITULO.match(linha)
        if m:
            nivel, titulo = len(m.group(1)), m.group(2)
            if nivel == 2:
                mae = titulo
                caminho: tuple[str, ...] = (titulo,)
            else:
                caminho = (mae, titulo) if mae else (titulo,)
            atual = _Secao(titulo=titulo, caminho=caminho)
            secoes.append(atual)
        elif atual is not None:  # ignora título H1 e preâmbulo
            atual.linhas.append(linha)
    return secoes


def chunk_markdown(
    markdown: str, *, prefixo: str = "manual", tamanho_alvo: int = 900, overlap: int = 200
) -> list[Chunk]:
    chunks: list[Chunk] = []
    for secao in _secoes(markdown):
        blocos = _blocos(secao.linhas)
        if not blocos:  # seção só com título (ex.: "2. Planos disponíveis")
            continue
        m = _NUMERO.match(secao.titulo)
        numero = m.group(1) if m else ""
        nome = m.group(2) if m else secao.titulo
        base = f"{prefixo}#{numero}-{slug(nome)}" if numero else f"{prefixo}#{slug(nome)}"
        for i, texto in enumerate(_agrupar(blocos, tamanho_alvo, overlap)):
            chunks.append(
                Chunk(
                    id=f"{base}#{i}",
                    secao=secao.titulo,
                    caminho=secao.caminho,
                    texto=texto,
                    numero=numero,
                )
            )
    return chunks


def chunk_manual(
    caminho: Path = CAMINHO_MANUAL, *, tamanho_alvo: int = 900, overlap: int = 200
) -> list[Chunk]:
    return chunk_markdown(
        caminho.read_text(encoding="utf-8"), tamanho_alvo=tamanho_alvo, overlap=overlap
    )


def secao_do_id(chunk_id: str) -> str:
    """`manual#3-carencias#0` -> `3`; `manual#2.1-plano-essencial#0` -> `2.1`."""
    meio = chunk_id.split("#")[1] if "#" in chunk_id else chunk_id
    return meio.split("-", 1)[0]


@lru_cache(maxsize=1)
def _primeiro_id_por_secao() -> dict[str, str]:
    ids: dict[str, str] = {}
    for c in chunk_manual():
        ids.setdefault(c.numero, c.id)
    return ids


def fontes_da_situacao(situacao: str | None, carencia_ok: bool | None) -> list[str]:
    """Trechos do manual que fundamentam uma regra aplicada a partir do cadastro.

    Plano suspenso/cancelado -> seção 8; carência de consulta não cumprida -> seção 3.
    Assim a resposta de agendamento cita a fonte da regra, como a de cobertura."""
    ids = _primeiro_id_por_secao()
    fontes = []
    if situacao and situacao.lower() != "ativo" and "8" in ids:
        fontes.append(ids["8"])
    if carencia_ok is False and "3" in ids:
        fontes.append(ids["3"])
    return fontes
