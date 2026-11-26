# O que você (João) precisa criar e conectar

Tudo o que é código já está feito. Aqui está só o que depende de você: contas, chaves e cliques.
Faça na ordem. Tempo total: uns 40 minutos. **Nunca cole chaves no chat ou no código**: elas vão só nos lugares indicados.

---

## 1. GitHub: guardar o código (5 min)
1. Em https://github.com/new crie o repositório **`atende-saude`**, **público**, sem README (já temos um).
2. No seu PC, instale o **Git** (https://git-scm.com/download/win), aceitando as opções padrão.
3. Abra o PowerShell na pasta do projeto e rode (troque `SEU_USUARIO`):
   ```
   cd "C:\Users\conta\OneDrive\Desktop\Projeto KHAL\atende-saude"
   git init
   git add .
   git commit -m "HealthAtend.AI: primeira versão"
   git branch -M main
   git remote add origin https://github.com/SEU_USUARIO/atende-saude.git
   git push -u origin main
   ```

## 2. Anthropic: a chave que faz a Serena pensar (5 min)
1. Acesse https://console.anthropic.com, crie a conta e adicione créditos (US$ 5–20 bastam).
2. Em **Settings → Limits**, defina um limite mensal (ex.: US$ 20).
3. Em **API Keys → Create Key**, dê o nome `healthatend` e **copie a chave** (começa com `sk-ant-`). Ela só aparece uma vez.

## 3. Supabase: o banco de dados (10 min)
1. Acesse https://supabase.com e entre com o GitHub.
2. **New project**: nome `healthatend`, região **South America (São Paulo)**, crie uma senha forte e **guarde-a**.
3. Ative o pgvector: menu **Database → Extensions**, procure **vector** e ative.
4. Pegue o endereço do banco: botão **Connect** (topo) → **Connection string** → modo **Transaction pooler** (porta 6543). Copie e troque `[YOUR-PASSWORD]` pela senha do passo 2. Esse é o seu `DATABASE_URL`.

## 4. Logfire: o "raio-x" das conversas (5 min, opcional mas impressiona)
1. Acesse https://logfire.pydantic.dev e entre com o GitHub.
2. Crie um projeto `healthatend`.
3. Em **Settings → Write tokens**, crie um token e copie. Esse é o seu `LOGFIRE_TOKEN`.

## 5. Vercel: colocar no ar (10 min)
1. Acesse https://vercel.com e entre com o GitHub.
2. **Add New → Project**, importe o repositório `atende-saude`.
3. Antes de clicar em Deploy, abra **Environment Variables** e cadastre as variáveis da tabela abaixo.
4. Clique em **Deploy**. No fim, você recebe um link do tipo `atende-saude-xxxx.vercel.app`. Em **Settings → Domains** dá para trocar para `healthatend.vercel.app`, se estiver livre.
5. Depois do primeiro deploy, ajuste `LEGADO_URL` para o seu link + `/legado` e faça **Redeploy**.

| Variável | Valor |
|---|---|
| `ANTHROPIC_API_KEY` | a chave do passo 2 |
| `DATABASE_URL` | o endereço do passo 3 |
| `STORAGE` | `postgres` |
| `LEGADO_STORAGE` | `postgres` |
| `LEGADO_URL` | `https://SEU-LINK.vercel.app/legado` |
| `PII_CHAVE` | gerada pelo comando abaixo |
| `LOGFIRE_TOKEN` | o token do passo 4 (se fez) |
| `AMBIENTE` | `producao` |

Para gerar a `PII_CHAVE` (a chave que cifra os dados pessoais no banco), rode na pasta do projeto:
```
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## 6. Preparar o banco (uma vez, 3 min)
No PowerShell, dentro da pasta do projeto (troque pelo seu `DATABASE_URL`):
```
$env:DATABASE_URL="postgresql://..."
uv run python -m scripts.migrar
uv run python -m scripts.ingerir_manual
```
O primeiro cria as tabelas; o segundo coloca o manual do plano no banco para a Serena consultar.

## 7. Gerar o Agent Score de verdade (10 min, ~US$ 1–3)
Crie o arquivo `.env` (copie de `.env.example`), coloque sua `ANTHROPIC_API_KEY` e rode:
```
uv run python -m evals.run --versao v1 --subset all --saida evals/results/v1.json
```
Depois de uma melhoria, rode de novo com `--versao v2` e compare:
```
uv run python -m evals.comparar evals/results/v1.json evals/results/v2.json
```
Faça commit dos resultados (`git add evals/results`, `git commit`, `git push`): o painel do site mostra o gráfico v1 vs v2 automaticamente.

---

### Resumo do que você vai ter no fim
- Link público do site com a Serena funcionando
- Painel técnico em `/painel` com métricas e Agent Score
- Repositório público no GitHub para colocar no currículo
