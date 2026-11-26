# Coordenação entre agentes

Cinco agentes constroem o projeto em paralelo, no mesmo diretório. Este arquivo é o canal de comunicação.
**Leia antes de começar e de novo antes de terminar.** Escreva só na SUA seção (e em "Mudanças de contrato"/"Pedidos").

## Regras
1. Leia `CLAUDE.md`, `DECISOES.md`, `app/contracts.py` e `app/config.py` primeiro.
2. Só edite arquivos que são SEUS (tabela abaixo). Precisa de algo em arquivo de outro? Escreva em "Pedidos".
3. `app/contracts.py` é compartilhado: não mude assinaturas existentes; se PRECISAR adicionar algo, adicione (nunca remova/renomeie) e registre em "Mudanças de contrato".
4. Dependências novas: evite. Se inevitável, `uv add <pkg>` e registre em "Dependências adicionadas".
5. Testes nunca chamam LLM real nem rede externa (use `pydantic_ai.models.test.TestModel`/`FunctionModel`).
6. Cada agente tem seu banco Postgres local para testes (pgvector já habilitado):
   `postgresql://atende:atende@localhost:5432/<seu_banco>`. Testes que precisam de Postgres devem ser pulados
   (pytest.skip) se o banco não estiver acessível, para o CI continuar verde sem Postgres.
7. Rode `uv run ruff check . && uv run ruff format .` nos SEUS arquivos e `uv run pytest -q` antes de terminar.
8. Tudo em português (código, comentários, textos). Dados 100% fictícios. Marca: **HealthAtend.AI**, assistente **Serena**.

## Posse de arquivos
| Agente | Dono de | Banco de teste |
|---|---|---|
| ATENDIMENTO | `app/agents/`, `app/tools/`, `app/atendimento.py`, `app/guardrails/` (pode estender `pii.py`), `tests/test_agentes*.py`, `tests/test_atendimento*.py`, `tests/test_guardrails*.py` | atende_atend |
| CONTEXTO | `app/context/`, `scripts/ingerir_manual.py`, `evals/retrieval/`, `tests/test_context*.py`, `db/002_rag.sql` | atende_ctx |
| WEB | `app/main.py`, `app/web/`, `public/`, `vercel.json`, `tests/test_web*.py` | atende_web |
| EVALS | `evals/` (exceto `evals/retrieval/`), `tests/test_evals*.py` | atende_evals |
| INFRA | `app/storage/`, `app/observabilidade.py`, `legado_mock/`, `db/001_core.sql`, `db/003_legado.sql`, `scripts/migrar.py`, `docker-compose.yml`, `Dockerfile`, `tests/test_storage*.py`, `tests/test_legado*.py`, `tests/conftest.py` | atende_infra |
| ORQUESTRADOR (humano/Claude principal) | `README.md`, `CLAUDE.md`, `DECISOES.md`, `pyproject.toml`, `app/contracts.py`, `app/config.py`, `docs/` | — |

## Mudanças de contrato
_(nenhuma ainda)_

## Dependências adicionadas
- cryptography, voyageai (orquestrador)

## Pedidos (de → para: o quê)
_(vazio)_

## Diário por agente
### ATENDIMENTO
### CONTEXTO
### WEB
### EVALS
### INFRA
