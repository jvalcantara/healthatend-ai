# Deploy: Vercel + Supabase

Tudo roda num único deploy da Vercel: landing page, painel, API e o sistema legado (no mesmo processo, não exposto). O banco é o Postgres do Supabase com pgvector.

## 1. Supabase
1. Crie um projeto na região **South America (São Paulo)**.
2. **Database → Extensions**: ative `vector`.
3. **Connect → Connection string → Transaction pooler** (porta 6543): esse é o `DATABASE_URL`.
4. Prepare o banco **sem instalar nada**: no GitHub, cadastre o secret `DATABASE_URL` (Settings → Secrets and variables → Actions) e rode **Actions → "Preparar banco (Supabase)" → Run workflow**. Ele cria as tabelas (com RLS) e indexa o manual. Alternativa local: `make migrar && make ingerir`.

## 2. Vercel
1. **Add New → Project** e importe o repositório. O preset **FastAPI** é detectado sozinho; não mexa em Build/Output.
2. **Environment Variables** (Production e Preview):

| Variável | Valor |
|---|---|
| `ANTHROPIC_API_KEY` | chave da Anthropic (sem ela o site roda em modo demonstração) |
| `DATABASE_URL` | connection string do pooler do Supabase |
| `STORAGE` | `postgres` |
| `LEGADO_STORAGE` | `postgres` |
| `PII_CHAVE` | uma senha longa inventada (≥ 24 caracteres) ou uma chave Fernet |
| `VISITANTE_SAL` | qualquer texto longo aleatório |
| `CRON_SECRET` | qualquer texto longo aleatório (protege a limpeza diária LGPD) |
| `AMBIENTE` | `producao` |
| `LOGFIRE_TOKEN` | opcional: token de escrita do Logfire |
| `EMBEDDER` / `VOYAGE_API_KEY` | opcional: `voyage` + chave (depois, reingira o manual) |

**Não** defina `LEGADO_URL`, `LEGADO_TOKEN` nem `LEGADO_PUBLICO` na Vercel.

3. **Deploy**. Confira:
   - `/api/health` → `"modo_demo": false`, `"storage": "postgres"`, `"legado": "ok"`
   - `/` e `/painel` abrem
   - `/legado/status` → 404 (o legado não fica exposto)
   - mande uma mensagem no chat e veja o contador subir no painel

## 3. Depois do deploy
- Preencha o link do GitHub e do vídeo da demo em `public/assets/links.js`.
- Gere o Agent Score: cadastre o secret `ANTHROPIC_API_KEY` no GitHub e rode **Actions → "Agent Score" → Run workflow** (versão `v1`). O resultado é commitado sozinho e o painel atualiza no próximo deploy. Alternativa local: `make evals V=v1`.
- Cron de retenção: já configurado em `vercel.json` (diário às 03h de Brasília).
- Custo: defina um limite mensal no console da Anthropic; `LIMITE_MSGS_POR_VISITANTE` e `TETO_DIARIO_MSGS` controlam o uso da demo.
