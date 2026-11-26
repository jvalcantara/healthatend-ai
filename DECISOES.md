# Decisões do projeto

Preencha ou ajuste cada item. Onde já há algo escrito, é a recomendação; se concordar, deixe como está.
Os agentes que constroem o projeto leem este arquivo antes de começar.

## 1. Ambiente (Windows)
- [ ] Tenho **WSL2 (Ubuntu)** instalado? → sim / não
  - Recomendado: rodar o projeto dentro do WSL2. `make`, Docker e os scripts funcionam igual a Linux. A vaga pede Linux, então isso também conta a favor.
- [ ] Tenho **Docker Desktop** (com integração WSL2)? → sim / não
- [ ] Tenho **Claude Code** instalado? → sim / não

## 2. Chaves e custo
- [ ] `ANTHROPIC_API_KEY` criada → coloque **só no arquivo `.env`**, nunca cole no chat
- [ ] Limite de gasto definido no console da Anthropic: **US$ 20**
- [ ] Conta gratuita no **Logfire** criada e `LOGFIRE_TOKEN` no `.env`

## 3. Tecnologia
- Framework de agentes: **Pydantic AI** (requisito explícito da vaga) | alternativa: Agno
- Modelo do roteador e do simulador: **claude-haiku-5-5** (barato e rápido)
- Modelo dos especialistas: **claude-sonnet-5-5**
- Banco: **Postgres + pgvector** no Docker
- Embeddings para o RAG: **modelo local gratuito (fastembed)**, sem custo de API

## 4. Marca e página web ✅ decidido
- Nome da empresa/site fictício: **HealthAtend.AI**
- Nome da assistente virtual: **Serena** (ou outro: ________)
- Cores: **verde-sálvia + off-white** (ou: ________)
- Não usar nome, logo ou cores da KHAL na página. A KHAL aparece só no README, como motivação.
- Páginas:
  - `/`: landing page da HealthAtend.AI com o **chat flutuante** da Serena
  - `/painel`: painel técnico com métricas ao vivo, Agent Score v1 vs v2 e links para traces

## 5. Hospedagem ✅ decidido: tudo na Vercel + banco no Supabase
- **Vercel (plano Hobby, grátis):** landing page, painel e o backend FastAPI (como Vercel Functions), tudo num link só, ex.: `healthatend.vercel.app`
- **Supabase (grátis):** Postgres + pgvector (memória das conversas, RAG, eventos, métricas e o estado do "sistema legado")
- O "sistema legado" roda como rota separada do mesmo deploy (`/legado/...`), com estado salvo no Postgres
- Chaves (`ANTHROPIC_API_KEY`, `LOGFIRE_TOKEN`, `DATABASE_URL`) ficam nas **Environment Variables da Vercel**, nunca no código
- Proteção de custo: limite de mensagens por visitante + teto diário; ao bater o teto, a página mostra um vídeo da demo
- Desenvolvimento local continua com Docker Compose (mostra que roda em container também)
- Domínio próprio (`healthatend.ai`) é opcional e pago; o subdomínio da Vercel é grátis

## 6. Canais
- Web chat: **sim** (principal)
- Telegram: **sim, se sobrar tempo**
- WhatsApp (Evolution API): **não** nesta versão

## 7. GitHub
- Usuário do GitHub: ________
- Nome do repositório: **atende-saude**
- Visibilidade: **público**
- Idioma do README: **português, com resumo em inglês no topo** (a KHAL está expandindo para fora do Brasil)

## 8. Prazo
- Entrega desejada: ________ (data/hora)
- Se apertar, corte nesta ordem: Telegram → deploy público → simulador de personas → painel bonito (mantenha: evals + Agent Score v1→v2 + tracing + README com números)
