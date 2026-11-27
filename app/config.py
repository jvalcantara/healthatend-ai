"""Configuração central (variáveis de ambiente / .env)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Identidade do produto (fictício)
    nome_empresa: str = "HealthAtend.AI"
    nome_assistente: str = "Serena"

    # LLM
    anthropic_api_key: str | None = None
    modelo_roteador: str = "anthropic:claude-haiku-5-5"
    modelo_especialista: str = "anthropic:claude-haiku-5-5"  # v2: era sonnet-5-5 (v1)
    modelo_juiz: str = "anthropic:claude-haiku-5-5"  # LLM-as-judge e simulador

    # Persistência: "memoria" (dev/testes) ou "postgres" (Supabase em produção)
    storage: str = "memoria"
    database_url: str = "postgresql://atende:atende@localhost:5432/atende"

    # Embeddings: "hash" (zero dependência, baseline v1) ou "voyage" (produção)
    embedder: str = "hash"
    voyage_api_key: str | None = None

    # Sistema legado: URL base. Em produção na Vercel aponta para a própria app (/legado).
    legado_url: str = "http://localhost:8090"

    # Chave Fernet que cifra o cofre de PII no banco (gere com Fernet.generate_key()).
    # Sem ela, só modo dev (chave derivada fixa, NUNCA use em produção).
    pii_chave: str | None = None
    legado_storage: str = "memoria"

    # Observabilidade
    logfire_token: str | None = None
    ambiente: str = "dev"

    # Proteção de custo da demo pública
    limite_msgs_por_visitante: int = 30
    teto_diario_msgs: int = 500


@lru_cache
def get_settings() -> Settings:
    return Settings()
