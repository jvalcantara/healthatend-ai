"""Mascaramento de dados pessoais (LGPD) antes de qualquer texto chegar ao LLM.

O modelo só enxerga tokens como `[CPF_1]` ou `[CART_1]`. Quando um agente chama uma tool
passando um token, a tool usa `CofrePII.desmascarar` para recuperar o valor real. Assim:
- o provedor do LLM nunca recebe CPF, telefone, e-mail ou carteirinha
- os logs e traces (Logfire) também ficam sem dado pessoal
- o mesmo valor recebe sempre o mesmo token dentro da conversa (o agente consegue
  "lembrar" que [CART_1] é a carteirinha do paciente)

Limitação conhecida (documentada no README): nomes próprios e datas de nascimento não
são mascarados nesta versão.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_CARTEIRINHA = re.compile(r"\bVS[-\s]?(\d{9})\b", re.IGNORECASE)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_CPF_FORMATADO = re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)")
_TELEFONE = re.compile(r"(?<!\d)(?:\+?55\s?)?(?:\(\d{2}\)\s?|\d{2}\s)?9?\d{4}[-\s]\d{4}(?!\d)")
_ONZE_DIGITOS = re.compile(r"(?<!\d)\d{10,11}(?!\d)")
_TOKEN = re.compile(r"\[(CPF|TEL|EMAIL|CART)_\d+\]")
_TOKEN_PARTES = re.compile(r"^\[(CPF|TEL|EMAIL|CART)_(\d+)\]$")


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

    def mascarar(self, texto: str) -> str:
        texto = _CARTEIRINHA.sub(lambda m: self._token("CART", f"VS-{m.group(1)}"), texto)
        texto = _EMAIL.sub(lambda m: self._token("EMAIL", m.group(0).lower()), texto)
        texto = _CPF_FORMATADO.sub(lambda m: self._token("CPF", m.group(0)), texto)
        texto = _TELEFONE.sub(lambda m: self._token("TEL", re.sub(r"\D", "", m.group(0))), texto)

        def numero_solto(m: re.Match) -> str:
            n = m.group(0)
            if len(n) == 11 and cpf_valido(n):
                return self._token("CPF", f"{n[:3]}.{n[3:6]}.{n[6:9]}-{n[9:]}")
            return self._token("TEL", n)

        return _ONZE_DIGITOS.sub(numero_solto, texto)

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
