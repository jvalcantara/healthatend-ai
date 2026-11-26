# Decisões do projeto

Registro das decisões tomadas antes e durante a construção.

## Ambiente
- Desenvolvimento em Windows com `uv` (WSL2 e Docker são opcionais: o Postgres pode ser o do Supabase).
- Python 3.13 (`.python-version`).

## Tecnologia
- Framework de agentes: **Pydantic AI** (slim, só o provedor Anthropic).
- Roteador e juiz dos evals: **claude-haiku-5-5**; especialistas: **claude-sonnet-5-5**.
- Banco: **Postgres + pgvector** (Supabase em produção, Docker ou local em dev).
- Embeddings: **hash** (baseline sem custo, v1) → **Voyage** (produção, opcional).

## Marca e página web
- Nome da empresa/site fictício: **HealthAtend.AI**
- Nome da assistente virtual: **Serena**
- Cores: **verde-sálvia + off-white**
- Marca 100% fictícia: nenhuma marca, logo ou cor de empresa real.
- Páginas:
  - `/`: landing page da HealthAtend.AI com o **chat flutuante** da Serena
  - `/painel`: painel técnico com métricas ao vivo, Agent Score v1 vs v2 e links para traces

## Hospedagem: tudo na Vercel + banco no Supabase
- **Vercel (plano Hobby, grátis):** landing page, painel e o backend FastAPI (como Vercel Functions), tudo num link só, ex.: `healthatend.vercel.app`
- **Supabase (grátis):** Postgres + pgvector (memória das conversas, RAG, eventos, métricas e o estado do "sistema legado")
- O "sistema legado" roda no mesmo processo, com estado salvo no Postgres
- Chaves ficam nas **Environment Variables da Vercel**, nunca no código (ver `docs/DEPLOY.md`)
- Proteção de custo: limite por IP, por conversa e teto diário
- Desenvolvimento local continua com Docker Compose (mostra que roda em container também)
- Domínio próprio (`healthatend.ai`) é opcional e pago; o subdomínio da Vercel é grátis

## Canais
- Web chat (principal). Telegram e WhatsApp ficaram fora desta versão.

## Mudanças após a revisão independente
- O legado passou a rodar **no mesmo processo** (sem rota pública `/legado`, sem invocação extra na Vercel).
- Relógio único em America/Sao_Paulo (`app/relogio.py`).
- API pública com DTO enxuto (sem dados internos de triagem).
