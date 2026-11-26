.PHONY: setup up down legado test lint fmt evals simulate

setup:            ## instala dependências
	uv sync

up:               ## sobe Postgres (pgvector) + sistema legado
	docker compose up -d --build

down:
	docker compose down

legado:           ## roda só o sistema legado localmente (sem Docker)
	uv run uvicorn legado_mock.server:app --port 8090 --reload

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

evals:            ## (Bloco 5) roda o dataset de avaliação e calcula o Agent Score
	uv run python -m evals.run

simulate:         ## (Bloco 5) conversas com pacientes simulados
	uv run python -m evals.simulator
