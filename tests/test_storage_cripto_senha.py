"""PII_CHAVE aceita chave Fernet ou senha longa (derivada com PBKDF2)."""

import pytest
from cryptography.fernet import Fernet

from app.storage import cripto


def test_chave_fernet_usada_como_esta():
    k = Fernet.generate_key()
    assert cripto._normalizar_chave(k.decode()) == k


def test_senha_longa_vira_chave_valida_e_estavel():
    senha = "minha senha bem longa para o cofre 2026!"
    a = cripto._normalizar_chave(senha)
    assert a == cripto._normalizar_chave(senha)
    f = Fernet(a)
    assert f.decrypt(f.encrypt(b"123.456.789-09")) == b"123.456.789-09"


def test_senha_curta_e_recusada():
    with pytest.raises(RuntimeError):
        cripto._normalizar_chave("curta")
