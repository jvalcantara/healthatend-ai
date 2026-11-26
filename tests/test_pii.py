from app.guardrails.pii import CofrePII, cpf_valido


def test_mascara_todos_os_tipos():
    cofre = CofrePII()
    texto = (
        "Oi, sou a Maria, CPF 131.647.525-55, carteirinha vs 410727955, "
        "meu zap é (34) 99372-5374 e o e-mail maria.99@exemplo.com.br"
    )
    mascarado = cofre.mascarar(texto)

    for dado in ["131.647.525-55", "410727955", "99372-5374", "maria.99@exemplo.com.br"]:
        assert dado not in mascarado
    assert "[CPF_1]" in mascarado
    assert "[CART_1]" in mascarado
    assert "[TEL_1]" in mascarado
    assert "[EMAIL_1]" in mascarado


def test_desmascara_e_normaliza():
    cofre = CofrePII()
    mascarado = cofre.mascarar("carteirinha VS 410727955")
    assert cofre.desmascarar(mascarado) == "carteirinha VS-410727955"
    assert cofre.valor("[CART_1]") == "VS-410727955"


def test_mesmo_valor_mesmo_token():
    cofre = CofrePII()
    a = cofre.mascarar("cpf 131.647.525-55")
    b = cofre.mascarar("confirmando: 131.647.525-55")
    assert a.endswith("[CPF_1]") and b.endswith("[CPF_1]")


def test_onze_digitos_cpf_vs_telefone():
    """11 dígitos sem pontuação: CPF se os dígitos verificadores batem, senão telefone."""
    cofre = CofrePII()
    assert cofre.mascarar("13164752555") == "[CPF_1]"
    assert cofre.mascarar("34993725374") == "[TEL_1]"


def test_nao_mascara_texto_comum():
    cofre = CofrePII()
    texto = "Quero marcar cardiologia dia 12/12 às 14h30, sou do plano Integral."
    assert cofre.mascarar(texto) == texto


def test_cpf_valido():
    assert cpf_valido("131.647.525-55")
    assert not cpf_valido("111.111.111-11")
    assert not cpf_valido("131.647.525-56")
