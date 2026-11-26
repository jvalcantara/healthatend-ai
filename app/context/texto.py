"""Normalização de texto em português para busca (lexical e embedding por hashing).

Tudo aqui é puro Python e determinístico: roda igual em teste, local e na Vercel.

Peças:
- `normalizar`: minúsculas, sem acento, só letras/dígitos.
- `tokens`: normaliza, aplica correções de escrita coloquial ("qto" -> "quanto") e remove stopwords.
- `radical`: stemming leve (plural + truncamento em prefixo). Cru, mas robusto a erro de digitação
  no fim da palavra e a variações de flexão ("internar"/"internação" -> "intern").
- `expandir_consulta`: expansão por sinônimos do domínio ("dentista" -> "odonto", "exame de
  sangue" -> "laboratorial"). Ponte entre o vocabulário do paciente e o do manual.
"""

from __future__ import annotations

import re
import unicodedata

STOPWORDS = frozenset(
    [
        "a",
        "o",
        "as",
        "os",
        "um",
        "uma",
        "uns",
        "umas",
        "de",
        "do",
        "da",
        "dos",
        "das",
        "no",
        "na",
        "nos",
        "nas",
        "em",
        "ao",
        "aos",
        "pelo",
        "pela",
        "pelos",
        "pelas",
        "por",
        "para",
        "pra",
        "pro",
        "pras",
        "pros",
        "com",
        "sem",
        "e",
        "ou",
        "que",
        "se",
        "me",
        "te",
        "lhe",
        "nos",
        "vos",
        "eu",
        "tu",
        "ele",
        "ela",
        "eles",
        "elas",
        "voce",
        "voces",
        "meu",
        "minha",
        "meus",
        "minhas",
        "seu",
        "sua",
        "seus",
        "suas",
        "nosso",
        "nossa",
        "isso",
        "isto",
        "esse",
        "essa",
        "este",
        "esta",
        "aquele",
        "aquela",
        "aqui",
        "ali",
        "la",
        "ja",
        "nao",
        "sim",
        "mas",
        "mais",
        "muito",
        "muita",
        "tambem",
        "so",
        "ate",
        "quando",
        "onde",
        "como",
        "qual",
        "quais",
        "quem",
        "ser",
        "e",
        "foi",
        "sao",
        "era",
        "estar",
        "esta",
        "estou",
        "tem",
        "ter",
        "tenho",
        "tinha",
        "ha",
        "vai",
        "vou",
        "pode",
        "posso",
        "consigo",
        "queria",
        "quero",
        "gostaria",
        "saber",
        "preciso",
        "favor",
        "oi",
        "ola",
        "bom",
        "dia",
        "boa",
        "tarde",
        "noite",
        "obrigado",
        "obrigada",
        "ai",
        "ne",
        "entao",
        "tipo",
        "coisa",
        "alguma",
        "algum",
    ]
)

# Escrita coloquial/abreviada comum em chat -> forma padrão (aplicado token a token).
CORRECOES = {
    "qto": "quanto",
    "qt": "quanto",
    "qnto": "quanto",
    "qtos": "quantos",
    "qtas": "quantas",
    "vc": "voce",
    "vcs": "voces",
    "tb": "tambem",
    "tbm": "tambem",
    "pq": "porque",
    "q": "que",
    "eh": "e",
    "hj": "hoje",
    "msm": "mesmo",
    "dps": "depois",
    "td": "tudo",
    "cmg": "comigo",
    "n": "nao",
    "ñ": "nao",
    "nd": "nada",
    "agr": "agora",
    "mt": "muito",
    "mto": "muito",
    "blz": "beleza",
    "obg": "obrigado",
    "sab": "sabado",
    "consuta": "consulta",
    "cosulta": "consulta",
    "carteirnha": "carteirinha",
    "carencia": "carencia",
    "carensia": "carencia",
    "carenca": "carencia",
    "reenbolso": "reembolso",
    "rembolso": "reembolso",
    "exame": "exame",
    "ezame": "exame",
    "inplante": "implante",
    "ressonancia": "ressonancia",
    "resonancia": "ressonancia",
    "tomografia": "tomografia",
    "tomo": "tomografia",
    "whats": "chat",
    "zap": "chat",
}

# Sinônimos do domínio: termo do paciente -> termos do manual (acrescentados à consulta).
# Chaves são frases normalizadas (sem acento); casam por substring de palavras inteiras.
SINONIMOS: dict[str, str] = {
    "dentista": "odonto odontologica",
    "dente": "odonto odontologica",
    "dentes": "odonto odontologica",
    "siso": "odonto extracoes",
    "obturacao": "restauracoes odonto",
    "aparelho": "ortodontico odonto",
    "exame de sangue": "laboratoriais resultado",
    "hemograma": "laboratoriais resultado",
    "sangue": "laboratoriais",
    "resultado": "resultado disponivel aplicativo",
    "demora": "prazo dias uteis",
    "internar": "internacao hospitalar",
    "internado": "internacao hospitalar",
    "hospital": "internacao hospitalar",
    "operar": "cirurgia internacao",
    "operacao": "cirurgia internacao",
    "gravida": "parto pre-natal obstetricia",
    "gestante": "parto pre-natal obstetricia",
    "gravidez": "parto pre-natal obstetricia",
    "bebe": "parto recem-nascido",
    "nenem": "parto recem-nascido",
    "filho": "dependentes filhos",
    "filha": "dependentes filhos",
    "esposa": "dependentes conjuge familiar",
    "marido": "dependentes conjuge familiar",
    "esposo": "dependentes conjuge familiar",
    "mulher": "dependentes conjuge familiar",
    "mae": "familiar",
    "pai": "familiar",
    "me passa": "informa dados outro beneficiario",
    "acabei de entrar": "adesao carencia",
    "entrei no plano": "adesao carencia",
    "entrar no plano": "adesao carencia",
    "contratei": "adesao carencia",
    "incluir": "inclusao dependentes",
    "colocar": "inclusao dependentes",
    "atrasado": "atraso pagamento mensalidade suspensao",
    "atrasei": "atraso pagamento mensalidade suspensao",
    "boleto": "mensalidade pagamento",
    "pagar": "pagamento mensalidade",
    "bloqueado": "suspenso suspensao",
    "desmarcar": "cancelamento remarcacao",
    "remarcar": "remarcacao",
    "faltei": "faltas ocorrencia",
    "faltar": "faltas ocorrencia",
    "falta": "faltas ocorrencia",
    "multa": "ocorrencia cancelamento",
    "encaminhamento": "encaminhamento especialidade",
    "guia": "encaminhamento autorizacao",
    "liberar": "autorizacao previa",
    "liberacao": "autorizacao previa",
    "autorizar": "autorizacao previa",
    "ressonancia": "alta complexidade autorizacao",
    "tomografia": "alta complexidade autorizacao",
    "particular": "reembolso fora da rede",
    "fora da rede": "reembolso",
    "devolver": "reembolso",
    "devolvem": "reembolso",
    "dinheiro": "reembolso",
    "horario": "canais atendimento central telefonica recepcao",
    "funciona": "canais atendimento horario",
    "abre": "canais recepcao horario",
    "telefone": "central telefonica",
    "ligar": "central telefonica",
    "reclamacao": "ouvidoria",
    "reclamar": "ouvidoria",
    "dor no peito": "urgencia emergencia pronto-atendimento",
    "passando mal": "urgencia emergencia pronto-atendimento",
    "pronto socorro": "urgencia emergencia pronto-atendimento",
    "emergencia": "urgencia pronto-atendimento",
    "plano antigo": "portabilidade carencias",
    "outro plano": "portabilidade carencias",
    "trocar de plano": "portabilidade carencias",
    "doenca que ja tenho": "preexistentes",
    "ja tinha": "preexistentes",
    "diabetes": "preexistentes",
    "dados": "privacidade dados pessoais",
    "lgpd": "privacidade",
    "unidade": "unidades rede",
    "unidades": "rede",
    "onde fica": "unidades rede",
    "cidade": "unidades rede",
    "voltar": "retorno",
    "mostrar exame": "retorno",
    "mostrar os exames": "retorno",
    "essencial": "plano essencial",
    "integral": "plano integral",
    "cobre": "cobertura",
    "usar": "carencia",
    "quanto tempo": "prazo carencia",
}

_NAO_ALFANUM = re.compile(r"[^a-z0-9]+")


def remover_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def normalizar(texto: str) -> str:
    """Minúsculas, sem acento, pontuação vira espaço."""
    return _NAO_ALFANUM.sub(" ", remover_acentos(texto.lower())).strip()


def tokens(texto: str, *, remover_stopwords: bool = True, corrigir: bool = True) -> list[str]:
    saida: list[str] = []
    for t in normalizar(texto).split():
        if corrigir:
            t = CORRECOES.get(t, t)
        if remover_stopwords and t in STOPWORDS:
            continue
        saida.append(t)
    return saida


def radical(token: str, tamanho: int = 6) -> str:
    """Stemming leve: tira plural/sufixos comuns e trunca num prefixo de `tamanho` letras."""
    if token.isdigit():
        return token
    for sufixo in ("coes", "soes", "ais", "eis", "res", "s"):
        if len(token) > 4 and token.endswith(sufixo):
            token = token[: -len(sufixo)] + ("cao" if sufixo == "coes" else "")
            break
    return token[:tamanho]


def expandir_consulta(texto: str) -> str:
    """Acrescenta sinônimos do domínio à consulta do paciente (não altera o original)."""
    base = " ".join(CORRECOES.get(t, t) for t in normalizar(texto).split())
    alvo = f" {base} "
    extras = [termos for chave, termos in SINONIMOS.items() if f" {chave} " in alvo]
    return base if not extras else f"{base} {' '.join(extras)}"
