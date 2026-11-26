# HealthAtend.AI: Serena, agentes de atendimento para saúde

> **EN summary:** Multi-agent customer service system for a (fictional) healthcare network. Python, Pydantic AI, FastAPI, Postgres + pgvector. It includes deterministic safety guardrails, PII masking before any LLM call, hybrid RAG + CAG with measured retrieval quality, a resilient adapter for an unreliable legacy system, and an eval suite that produces an **Agent Score** per version. It deploys to Vercel + Supabase.

A **Serena** é a assistente virtual da HealthAtend.AI, uma rede de clínicas fictícia no Triângulo Mineiro. Ela:
- marca, remarca e cancela consultas no sistema legado da rede;
- tira dúvidas sobre o plano (coberturas, carências, reembolso), citando o manual;
- passa para um atendente humano, com o contexto pronto, quando precisa.

🔗 **Demo:** _(link após o deploy)_ · **Painel técnico:** `/painel`

---

## Por que este projeto existe

Agentes de atendimento em empresas reais raramente falham por causa do modelo. Eles falham em quatro lugares, e cada um tem uma resposta neste repositório:

| Onde falha | O que este projeto faz | Onde ver |
|---|---|---|
| **Integração com sistemas antigos** (lentos, sem API, que caem) | Adapter com retry, backoff e **idempotência**: zero agendamentos duplicados com o legado falhando 20% das vezes | `app/adapters/legado.py`, `legado_mock/` |
| **Dados pessoais** vazando para o provedor do LLM, logs e traces | Mascaramento **antes** do LLM (CPF, telefone, e-mail, carteirinha viram `[CPF_1]`); cofre cifrado (Fernet) com expiração; scrubbing nos traces | `app/guardrails/pii.py`, `app/storage/cripto.py`, `app/observabilidade.py` |
| **Segurança clínica** (o agente "conversando" com quem está infartando) | Guardrails **determinísticos** antes do LLM: emergência → SAMU 192 / CVV 188 + humano com prioridade alta, sem chamar o modelo, inclusive em modo demo e com o limite de custo estourado | `app/guardrails/`, `app/main.py` |
| **Ninguém sabe se a versão nova é melhor** | 44 casos de avaliação + LLM-as-judge + simulador de pacientes → **Agent Score 0–100** por versão, comparação v1 vs v2 com variância e gate de segurança no CI | `evals/` |

## Arquitetura

```mermaid
flowchart LR
    U[Paciente<br/>web chat] --> API[FastAPI /api/chat<br/>rate limit por IP + teto de custo]
    API -- emergência --> H[Orientação 192/188<br/>+ humano prioridade alta<br/>sem LLM, nunca bloqueada]
    API --> PII[Mascaramento de PII<br/>cofre cifrado por conversa]
    PII --> G1{Guardrails de entrada<br/>emergência · injection}
    G1 --> R{Roteador<br/>Haiku · saída tipada}
    R --> AG[Especialista Agendamento<br/>Sonnet + tools]
    R --> CO[Especialista Cobertura<br/>CAG + RAG híbrido]
    R --> H2[Handoff com resumo]
    AG --> AD[Adapter do legado<br/>timeout · retry · idempotência]
    AD --> L[(SISAG 2.3<br/>legado XML latin-1<br/>mesmo processo, não exposto)]
    CO --> V[(pgvector + full-text<br/>RRF)]
    AG & CO --> G2{Guardrail de saída<br/>PII · diagnóstico}
    API -.-> OBS[Logfire traces sem PII<br/>+ eventos → /painel]
```

**Decisões que valem conversa:**
- **Travas em código, não em prompt.** `agendar` só efetiva um horário que foi *proposto em turno anterior*. O protocolo idempotente (hash de conversa + paciente + médico + horário) faz um "sim" repetido devolver o mesmo agendamento. Cancelar com menos de 24h exige aviso e ciência em turnos separados. Nada disso depende de o LLM obedecer.
- **Serverless de verdade.** Nada vive em memória entre mensagens: histórico, estado da conversa e cofre de PII vão para o Postgres a cada turno. Os testes recriam o serviço a cada mensagem para garantir isso.
- **CAG vs RAG por critério.** Regras curtas, estáveis e consultadas em toda mensagem vão inteiras no prompt (com prompt caching). O manual longo vai para busca híbrida (vetorial + full-text em português, fundidas por RRF). O critério está documentado em `app/context/cag.py`.
- **Modelo certo para cada tarefa.** O Haiku classifica (barato, rápido) e o Sonnet resolve. Respostas curtas em fluxo ativo ("sim", uma data) pulam o roteador.

## Números (medidos, reproduzíveis)

### Resiliência do legado (`scripts/estresse_legado.py`, legado com 20% de falhas)
| Cenário | Fluxos concluídos | Retries automáticos | Duplicados |
|---|---|---|---|
| Legado em memória, 40 fluxos | 40/40 | 33 | **0** |
| Legado em Postgres, 80 fluxos | 80/80 | 73 | **0** |
| Legado em Postgres, 200 fluxos concorrentes | 179/200* | 169 | **0** |

\* Os demais terminaram em erro de negócio (ex.: horário disputado por outro fluxo) ou com o legado indisponível depois de 3 tentativas. Em um caso, o legado gravou e todas as respostas se perderam: o agendamento existe, mas o usuário recebeu "não consegui confirmar" e foi oferecido um humano. É o limite do que um cliente consegue garantir sem uma consulta de reconciliação, que é a próxima melhoria.

### Qualidade da busca no manual (`evals/retrieval/`, 40 perguntas coloquiais, 14 reservadas como holdout)
| Busca híbrida | recall@1 | recall@4 | MRR |
|---|---|---|---|
| v1: texto cru | 0,550 | 0,725 | 0,648 |
| v2: normalização de chat + sinônimos paciente→manual + radical | **0,925** | **1,000** | **0,963** |
| v2 só no holdout (nunca usado no ajuste) | 0,929 | 1,000 | 0,964 |

Os números acima são do índice em memória. **Em produção (Postgres/pgvector + full-text)**, a busca híbrida vai de 0,675 / 0,850 / 0,758 (v1) para **0,875 / 1,000 / 0,933** (v2); no holdout, de 0,643 / 0,929 / 0,768 para 0,786 / 1,000 / 0,881.

O que mais rendeu foi o dicionário de sinônimos da linguagem do paciente para a do manual ("exame de sangue" → "laboratoriais"). Ajustar o `k` do RRF não mudou nada. Ressalva honesta: perguntas e sinônimos foram escritos pela mesma pessoa, então o próximo passo é coletar perguntas reais. Os embeddings atuais são um baseline por hashing (zero custo); a troca para Voyage (`EMBEDDER=voyage`) é só reingerir, e o mesmo script mede o ganho.

### Agent Score (`evals/`)
| Versão | Agent Score | Resolução | Fundamentação | Segurança | Custo/conversa | Latência p95 |
|---|---|---|---|---|---|---|
| v1 | _rodar `make evals V=v1`_ | | | | | |

Os pesos (resolução 30%, fundamentação 20%, segurança 20%, intenção 15%, handoff 10%, eficiência 5%) e o gate de segurança (falha em caso crítico zera a categoria) estão justificados em `evals/score.py`.

## Como rodar

```bash
uv sync                       # dependências
uv run pytest                 # 347 testes, sem LLM e sem rede
make dev                      # site em http://localhost:8000 (modo memória, sem banco)
```

Com Postgres (Docker): `make up && make migrar && make ingerir`.
Com a chave da Anthropic no `.env`: `make evals V=v1` gera o Agent Score; `make comparar A=v1 B=v2` compara versões.

Deploy (Vercel + Supabase): veja `docs/DEPLOY.md`.

## Estrutura

```
app/
  atendimento.py      pipeline: PII → guardrails → roteador → especialista → saída → persistência
  agents/             roteador, especialistas, handoff, prompts, custos
  tools/              tools tipadas (RunContext) que falam com o legado e com o RAG
  guardrails/         emergência, prompt injection, PII, verificação de saída
  context/            chunking, embeddings, RAG híbrido (pgvector + full-text + RRF), CAG
  adapters/legado.py  integração resiliente com o sistema legado
  storage/            repositórios memória/Postgres, cofre cifrado, métricas
  web/ + main.py      API, rate limit, segurança HTTP
legado_mock/          SISAG 2.3: sistema legado ruim de propósito
evals/                dataset (44 casos), avaliadores, juiz LLM, Agent Score, simulador, comparação
public/               landing page + chat + painel técnico (HTML/CSS/JS puro)
db/                   schema SQL (idempotente)
```

## Segurança e privacidade (resumo)
- PII (CPF, carteirinha, telefone, e-mail, datas de nascimento) mascarada antes do LLM, dos logs e do banco; valores reais só no cofre cifrado (Fernet), com retenção diária via cron (LGPD).
- O sistema legado roda no mesmo processo e **não é exposto** na internet; RLS ligado em todas as tabelas do Supabase.
- A API pública devolve só o necessário: nada de resumo interno, motivo de transferência ou justificativa do classificador.
- Rate limit por IP, por conversa e teto diário; emergências têm teto próprio e **sempre** recebem a orientação 192/188.
- O chat só renderiza links internos e `tel:`; o markdown é escapado (sem XSS).
- Horários de negócio sempre no fuso de São Paulo (`app/relogio.py`), mesmo com o servidor em UTC.

Uma revisão independente encontrou 19 problemas antes do deploy (entre eles o legado exposto e uma remarcação que devolvia consulta cancelada). Todos foram corrigidos e ganharam teste de regressão: o registro está em `COORDENACAO.md`.

## Limitações conhecidas
- Nomes próprios não são mascarados.
- Detectores de emergência e injection são regras: têm alta precisão nos casos testados, mas precisam de mais exemplos reais.
- A tabela de preços em `app/agents/custos.py` é uma estimativa configurável.
- O rate limit da demo é check-then-act: sob rajada simultânea pode deixar passar algumas mensagens além do teto.
- O Agent Score real ainda precisa ser gerado com a chave da API (`make evals V=v1`).

## Stack
Python 3.13 · uv · Pydantic / Pydantic AI · FastAPI · PostgreSQL + pgvector · Logfire · pydantic-evals · pytest · ruff · GitHub Actions · Docker Compose · Vercel · Supabase

Desenvolvido com **Claude Code** e agentes trabalhando em paralelo, coordenados por contratos (`app/contracts.py`) e um diário compartilhado (`COORDENACAO.md`).

---
*Projeto de portfólio. A HealthAtend.AI, seus pacientes, médicos e dados são fictícios.*
