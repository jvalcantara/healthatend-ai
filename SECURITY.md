# Segurança

Encontrou uma falha? Não abra issue pública: escreva para joao-vitor-alcantara@hotmail.com
com os passos para reproduzir. Respondo em até 7 dias.

## O que já está protegido

| Risco | Proteção | Onde |
|---|---|---|
| Chave de API exposta | Chaves só em variáveis da Vercel e secrets do GitHub; `.env` no `.gitignore`; secret scanning e push protection do GitHub ligados | `.env.example`, `.gitignore` |
| Banco aberto pela Data API do Supabase | RLS ligado sem policies em todas as tabelas, privilégios de `anon`/`authenticated` revogados, funções sem `EXECUTE` público; auditoria automática | `db/`, `scripts/auditar_banco.py`, workflow "Auditar banco" |
| Rotas escondidas | `/docs`, `/redoc` e `/openapi.json` desligados em produção; legado simulado não exposto; cron protegido por `CRON_SECRET` | `app/main.py` |
| Abuso de tokens (custo) | Limite por visitante (IPv6 contado por rede /64), por conversa e teto diário global; mensagem até 1.000 caracteres; `max_tokens` por agente; emergência e injection respondidas sem IA | `app/main.py`, `app/web/seguranca.py`, `app/agents/` |
| Uso do chat fora do escopo, prompt injection, vazar o prompt | Detector de injection antes do LLM, roteador recusa assunto fora do atendimento, guardrail de saída | `app/guardrails/` |
| Ler a conversa de outra pessoa | `conversa_id` emitido pelo servidor e assinado (HMAC) com o visitante | `app/web/seguranca.py` |
| Dados pessoais no LLM e no banco | Mascaramento antes do modelo, cofre cifrado (Fernet) com expiração de 24 h, retenção de 30 dias por cron | `app/guardrails/pii.py`, `app/storage/` |
| XSS e páginas embutidas | Markdown escapado antes de formatar, links só internos, CSP sem hosts externos, `X-Frame-Options: DENY`, HSTS | `public/assets/chat.js`, `vercel.json` |
| Dados indo para terceiros pelo navegador | Sem cookies, sem analytics, fontes servidas pelo próprio site | `public/` |

Aviso de privacidade e termos de uso: [/privacidade](https://healthatend-ai.vercel.app/privacidade).
