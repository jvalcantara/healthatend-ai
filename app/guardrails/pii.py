"""Mascaramento de dados pessoais (LGPD) antes de qualquer texto chegar ao LLM.

O modelo só enxerga tokens como `[CPF_1]` ou `[CART_1]`. Quando um agente chama uma tool
passando um token, a tool usa `CofrePII.desmascarar` para recuperar o valor real. Assim:
- o provedor do LLM nunca recebe CPF, telefone, e-mail ou carteirinha
- os logs e traces (Logfire) também ficam sem dado pessoal
- o mesmo valor recebe sempre o mesmo token dentro da conversa (o agente consegue
  "lembrar" que [CART_1] é a carteirinha do paciente)

Formatos cobertos (a entrada é normalizada antes: travessões Unicode viram '-', espaços
repetidos viram um só):
- carteirinha `VS-410727955`, `vs 410727955`, `VS–410727955` (5 a 12 dígitos); dígitos soltos quando
  a mensagem é só o número ou quando
  precedidos de "carteirinha", "cart", "carteira" ou "número do plano"
- CPF `131.647.525-55` (sempre); `131 647 525 55`, `131647525-55`, `13164752555` (só se os
  dígitos verificadores batem)
- telefone `(34) 99372-5374`, `34 99372-5374`, `+55 34 993725374`, `+5534993725374`,
  `34993725374`; 4+4 dígitos só com hífen ou com DDD (evita "dia 2026 1430")
- e-mail
- data no PASSADO com ano de 4 dígitos (`dd/mm/aaaa`, `dd-mm-aaaa`, `dd.mm.aaaa`) vira
  `[DATA_n]`: é como a data de nascimento aparece. Datas futuras não são mascaradas porque são
  datas de consulta que o agente precisa ler.

Limitação conhecida (documentada no README): nomes próprios não são mascarados.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from app import relogio

_TRACOS = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d]")
_ESPACOS = re.compile(r"[ \t\u00a0\u2000-\u200b\u202f\u205f\u3000]+")

_CARTEIRINHA = re.compile(r"\bVS ?-? ?(\d{5,12})(?!\d)", re.IGNORECASE)
_CARTEIRINHA_CONTEXTO = re.compile(
    r"\b(carteirinha|carteira|cart|n(?:u|ú)mero do plano)\b([^\d\n\[]{0,25}?)"
    r"(?<![\d-])(\d{5,12})(?![\d]|[-.\s]\d)",
    re.IGNORECASE,
)
# mensagem que é só um número (resposta a "qual a sua carteirinha?"); 10-11 dígitos ficam
# com telefone/CPF
_CARTEIRINHA_SOZINHA = re.compile(r"^\s*(\d{5,9}|\d{12})\s*[.!]?\s*$")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_DATA = re.compile(r"(?<![\d/.-])(\d{1,2})([/.-])(\d{1,2})\2(\d{4})(?![\d/.-]?\d)")
_CPF_FORMATADO = re.compile(r"(?<![\d.])\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)")
_CPF_SOLTO = re.compile(r"(?<![\d.-])\d{3}[. ]?\d{3}[. ]?\d{3}[-. ]?\d{2}(?![\d])")
_TELEFONE = re.compile(
    r"(?<![\d+])(?:"
    r"(?:\+?55 ?)?(?:\(\d{2}\) ?|\d{2}[ -]?)9?\d{4}[- ]?\d{4}"  # com DDD
    r"|9?\d{4}-\d{4}"  # sem DDD: só com hífen
    r")(?!\d)"
)
_DEZ_ONZE_DIGITOS = re.compile(r"(?<!\d)\d{10,11}(?!\d)")
_TIPOS = "CPF|TEL|EMAIL|CART|DATA"
_TOKEN = re.compile(rf"\[({_TIPOS})_\d+\]")
_TOKEN_PARTES = re.compile(rf"^\[({_TIPOS})_(\d+)\]$")


def normalizar_entrada(texto: str) -> str:
    """Travessões Unicode -> '-', espaços repetidos/especiais -> um espaço."""
    return _ESPACOS.sub(" ", _TRACOS.sub("-", texto))


def encontrar_tokens(texto: str) -> list[str]:
    """Todos os tokens de PII (ex.: `[CPF_1]`) presentes no texto, na ordem."""
    return [m.group(0) for m in _TOKEN.finditer(texto)]


def cpf_valido(digitos: str) -> bool:
    """Valida dígitos verificadores. Usado para separar CPF de telefone sem pontuação."""
    d = [int(c) for c in re.sub(r"\D", "", digitos)]
    if len(d) != 11 or len(set(d)) == 1:
        return False
    for i in (9, 10):
        soma = sum(v * p for v, p in zip(d[:i], range(i + 1, 1, -1), strict=True))
        if (soma * 10 % 11) % 10 != d[i]:
            return False
    return True


def _formatar_cpf(n: str) -> str:
    return f"{n[:3]}.{n[3:6]}.{n[6:9]}-{n[9:]}"


@dataclass
class CofrePII:
    """Guarda o mapeamento token → valor real de UMA conversa. Nunca vai para o LLM."""

    _por_token: dict[str, str] = field(default_factory=dict)
    _por_valor: dict[tuple[str, str], str] = field(default_factory=dict)
    _contadores: dict[str, int] = field(default_factory=dict)

    def _token(self, tipo: str, valor: str) -> str:
        chave = (tipo, valor)
        if chave not in self._por_valor:
            n = self._contadores.get(tipo, 0) + 1
            self._contadores[tipo] = n
            token = f"[{tipo}_{n}]"
            self._por_valor[chave] = token
            self._por_token[token] = valor
        return self._por_valor[chave]

    def mascarar(self, texto: str, *, datas: bool = True) -> str:
        """Troca PII por tokens. `datas=False` não mascara datas (usado na verificação de
        saída: o modelo nunca viu a data real do paciente, então data na saída não é vazamento)."""
        texto = normalizar_entrada(texto)
        texto = _CARTEIRINHA.sub(lambda m: self._token("CART", f"VS-{m.group(1)}"), texto)
        texto = _EMAIL.sub(lambda m: self._token("EMAIL", m.group(0).lower()), texto)
        if datas:
            texto = _DATA.sub(self._data, texto)
        texto = _CPF_FORMATADO.sub(lambda m: self._token("CPF", m.group(0)), texto)
        texto = _CPF_SOLTO.sub(self._cpf_solto, texto)
        texto = _CARTEIRINHA_CONTEXTO.sub(
            lambda m: m.group(1) + m.group(2) + self._token("CART", f"VS-{m.group(3)}"), texto
        )
        texto = _CARTEIRINHA_SOZINHA.sub(lambda m: self._token("CART", f"VS-{m.group(1)}"), texto)
        texto = _TELEFONE.sub(lambda m: self._token("TEL", re.sub(r"\D", "", m.group(0))), texto)

        def numero_solto(m: re.Match) -> str:
            n = m.group(0)
            if len(n) == 11 and cpf_valido(n):
                return self._token("CPF", _formatar_cpf(n))
            return self._token("TEL", n)

        return _DEZ_ONZE_DIGITOS.sub(numero_solto, texto)

    def _cpf_solto(self, m: re.Match) -> str:
        digitos = re.sub(r"\D", "", m.group(0))
        if cpf_valido(digitos):
            return self._token("CPF", _formatar_cpf(digitos))
        return m.group(0)  # pode ser telefone: as regras seguintes decidem

    def _data(self, m: re.Match) -> str:
        dia, mes, ano = int(m.group(1)), int(m.group(3)), int(m.group(4))
        try:
            d = date(ano, mes, dia)
        except ValueError:
            return m.group(0)
        if d >= relogio.hoje():
            return m.group(0)  # data futura = data de consulta, o agente precisa ler
        return self._token("DATA", f"{d:%d/%m/%Y}")

    def desmascarar(self, texto: str) -> str:
        """Troca tokens pelos valores reais. Use só na camada de tools, nunca no prompt."""
        return _TOKEN.sub(lambda m: self._por_token.get(m.group(0), m.group(0)), texto)

    def valor(self, token: str) -> str | None:
        return self._por_token.get(token.strip())

    @property
    def tokens(self) -> dict[str, str]:
        return dict(self._por_token)

    def contem(self, token: str) -> bool:
        return token.strip() in self._por_token

    # ------------------------------------------------------------ serialização
    # Em serverless (Vercel) cada mensagem pode cair numa instância nova: o cofre é salvo
    # via `Repositorio.salvar_cofre` e restaurado no início da próxima mensagem.
    def para_dict(self) -> dict[str, str]:
        """Mapeamento token → valor real (é o que o Repositorio persiste)."""
        return dict(self._por_token)

    @classmethod
    def de_dict(cls, dados: dict[str, str] | None) -> CofrePII:
        """Reconstrói o cofre. Ignora chaves que não são tokens (ex.: metadados)."""
        cofre = cls()
        for token, valor in (dados or {}).items():
            m = _TOKEN_PARTES.match(token)
            if not m:
                continue
            tipo, n = m.group(1), int(m.group(2))
            cofre._por_token[token] = valor
            cofre._por_valor[(tipo, valor)] = token
            cofre._contadores[tipo] = max(cofre._contadores.get(tipo, 0), n)
        return cofre
