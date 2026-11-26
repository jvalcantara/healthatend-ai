# Mesma versão de `.python-version` (3.13), usada no venv local e na Vercel.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --no-install-project

COPY . .
ENV PATH="/app/.venv/bin:$PATH"

# Usuário sem privilégios
RUN useradd --create-home --uid 1000 app && chown -R app /app
USER app

EXPOSE 8000 8090
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
