.PHONY: setup up down legado migrar ingerir test lint fmt evals evals-smoke evals-barato comparar simulate dev mcp

setup:            ## instala dependências
	uv sync

up:               ## sobe Postgres (pgvector) + sistema legado
	docker compose up -d --build

down:
	docker compose down

legado:           ## roda só o sistema legado localmente (sem Docker)
	uv run uvicorn legado_mock.server:app --port 8090 --reload

migrar:           ## cria/atualiza tabelas no DATABASE_URL
	uv run python -m scripts.migrar

ingerir:          ## coloca o manual do plano no banco (RAG)
	uv run python -m scripts.ingerir_manual

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

evals:            ## Agent Score completo. Uso: make evals V=v1
	uv run python -m evals.run --versao $(V) --subset all --repeticoes 3 --saida evals/results/$(V).json

evals-smoke:      ## 10 casos baratos (o mesmo do CI)
	uv run python -m evals.run --versao smoke --subset smoke --min-score 80 --bloquear-gate --saida evals/results/tmp/smoke.json

evals-barato:     ## smoke sem juiz LLM (~US$ 0,05). Uso: make evals-barato O=langgraph
	uv run python -m evals.run --versao barato --subset smoke --sem-juiz --orquestrador $(or $(O),pydantic)

comparar:         ## Uso: make comparar A=v1 B=v2
	uv run python -m evals.comparar evals/results/$(A).json evals/results/$(B).json

mcp:              ## servidor MCP (stdio) com as ferramentas da Serena; ver docs/MCP.md
	uv run python -m app.mcp_server

dev:              ## roda o site local em http://localhost:8000
	uv run uvicorn app.main:app --reload --port 8000

simulate:         ## (Bloco 5) conversas com pacientes simulados
	uv run python -m evals.simulator
