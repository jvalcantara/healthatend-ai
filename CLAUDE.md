# Atende Saúde: instruções para o Claude Code

Sistema multiagente de atendimento para uma rede de clínicas **fictícia**: **HealthAtend.AI**, com a assistente virtual **Serena**.
Projeto de portfólio: o objetivo é demonstrar agentes em "produção" com ciclo de qualidade medido.

## Stack
- Python 3.12, gerenciado com `uv`
- Pydantic + Pydantic AI (agentes), FastAPI (API), PostgreSQL + pgvector (memória e RAG)
- Logfire (tracing), pydantic-evals (avaliação), pytest, ruff

## Comandos
- `make setup`: instala dependências
- `make up`: sobe Postgres e o sistema legado via Docker
- `make legado`: roda o legado localmente sem Docker
- `make test` / `make lint` / `make fmt`
- `make evals`: roda o dataset e calcula o Agent Score (Bloco 5)

## Arquitetura
- `legado_mock/`: simula o sistema antigo da rede (XML latin-1, nomes de campo crípticos,
  latência e ~10% de falhas). **Não "conserte" o legado**: ele é ruim de propósito.
- `app/adapters/legado.py`: única porta de entrada para o legado. Timeout, retry com backoff
  e chave de idempotência em operações de escrita. Converte XML em modelos Pydantic.
- `app/guardrails/pii.py`: mascara dados pessoais **antes** de qualquer texto ir ao LLM.
  Os agentes só veem tokens como `[CPF_1]`; as tools desmascaram via `CofrePII`.
- `app/agents/`: roteador (saída tipada) + especialistas (agendamento, cobertura) + handoff.
- `evals/`: dataset, simulador de pacientes e cálculo do Agent Score.

## Convenções
- Todo dado que cruza fronteira (legado, LLM, API) é um modelo Pydantic.
- Nada de dado pessoal real. Tudo em `data/` é fictício.
- Toda mudança em prompt ou modelo deve ser acompanhada de `make evals` e do score anotado
  em `evals/results/`.
- Testes não chamam LLM. Use `pydantic_ai.models.test.TestModel` / `FunctionModel`.
- Código e comentários em português; nomes de bibliotecas em inglês.
