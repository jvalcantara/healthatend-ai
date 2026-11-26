# Atende Saúde

Sistema multiagente de atendimento para uma rede de clínicas (fictícia): triagem, agendamento, dúvidas de cobertura e passagem para humano. Os agentes estão integrados a um sistema legado instável, os dados pessoais são mascarados antes de chegar ao LLM e a qualidade é medida a cada versão com um **Agent Score**.

> 🚧 Em construção. Status por etapa abaixo.

## Por que este projeto

Agentes de CX em empresas reais quase nunca falham por causa do modelo. Falham na **integração** (sistemas antigos, lentos, sem API decente), em **dados pessoais** vazando para logs e provedores, e na falta de **medição** (ninguém sabe se a versão nova é melhor que a anterior). Este projeto ataca esses três pontos.

## Arquitetura

```mermaid
flowchart LR
    U[Paciente<br/>web chat / Telegram] --> API[FastAPI /chat]
    API --> PII[Mascaramento de dados pessoais<br/>CPF, tel, e-mail, carteirinha]
    PII --> R{Agente roteador<br/>saída tipada}
    R --> AG[Agente de agendamento]
    R --> CO[Agente de cobertura<br/>RAG pgvector + CAG]
    R --> H[Passagem para humano<br/>com resumo]
    AG --> AD[Adapter do legado<br/>timeout, retry, idempotência]
    AD --> L[(SISAG 2.3<br/>legado XML latin-1)]
    API -.-> OBS[Logfire traces<br/>+ eventos no Postgres]
```

## Status

| Etapa | Status |
|---|---|
| Infra (uv, Docker Compose com pgvector, Makefile, CI) | ✅ |
| Dados fictícios (rede, 14 médicos, 20 pacientes, manual do plano) | ✅ |
| Sistema legado simulado (latência, 503, XML truncado, travamentos) | ✅ |
| Adapter resiliente (retry com backoff, idempotência, exceções de domínio) | ✅ |
| Guardrail de dados pessoais (LGPD) | ✅ |
| Agentes (roteador, agendamento, cobertura, handoff) | ⏳ |
| RAG/CAG + memória de conversa | ⏳ |
| Observabilidade (Logfire + métricas) | ⏳ |
| Evals, simulador de pacientes e Agent Score v1 → v2 | ⏳ |

## O legado é ruim de propósito

`legado_mock/` simula o tipo de sistema que agentes de CX realmente precisam integrar:

- XML em ISO-8859-1, campos como `NM_BENEF`, `DT_HR=202612011430`, `ST_BENEF=S`
- erro de negócio vem com HTTP 200 e código no corpo (`<RET COD="10"/>`)
- latência de 0,8–2,5 s, e ~10% das chamadas falham com 503, XML truncado ou travamento
- **o pior caso:** às vezes o agendamento é gravado e a resposta se perde (502)

O adapter (`app/adapters/legado.py`) resolve isso com retry com backoff exponencial e jitter, separação entre falha transitória (tenta de novo) e erro de negócio (não tenta), e **chave de idempotência** em toda escrita.

**Teste de estresse** (`scripts/estresse_legado.py`), com o legado falhando em 20% das chamadas:

| Métrica | Resultado |
|---|---|
| Fluxos completos (consultar → buscar horários → agendar) | 40 / 40 |
| Retries automáticos | 33 |
| Falhas que chegaram ao usuário | 0 |
| Agendamentos duplicados | 0 (40 no legado, como esperado) |

## Dados pessoais

`app/guardrails/pii.py` troca CPF, telefone, e-mail e carteirinha por tokens (`[CPF_1]`, `[CART_1]`) **antes** de qualquer texto ir ao LLM ou aos logs. As tools recuperam o valor real a partir de um cofre da conversa. Para 11 dígitos sem pontuação, os dígitos verificadores decidem se é CPF ou telefone.

Limitação conhecida: nomes próprios e datas de nascimento ainda não são mascarados.

## Como rodar

```bash
make setup     # dependências (uv)
make up        # Postgres + legado via Docker   (ou: make legado, sem Docker)
make test      # testes (não chamam LLM)
uv run python -m scripts.estresse_legado --n 40
```

Copie `.env.example` para `.env` e preencha `ANTHROPIC_API_KEY` e `LOGFIRE_TOKEN`.

## Stack

Python 3.12 · uv · Pydantic / Pydantic AI · FastAPI · PostgreSQL + pgvector · Logfire · pydantic-evals · pytest · ruff · GitHub Actions · Docker Compose.

Desenvolvido com **Claude Code** (veja `CLAUDE.md`).

---
*Todos os dados, nomes e a rede de clínicas são fictícios.*
