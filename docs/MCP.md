# Servidor MCP da Serena

`app/mcp_server.py` expõe as ferramentas de atendimento a qualquer cliente MCP (Claude Desktop, Claude Code, outros agentes). Usa o SDK oficial `mcp` 2.x (`MCPServer`, o antigo FastMCP) com transporte **stdio**. As ferramentas são as do núcleo `app/ferramentas/`, o mesmo usado pelo orquestrador LangGraph. Elas reusam o adapter do legado, o catálogo da rede, o RAG e as métricas, sem duplicar regra de negócio.

## O que expõe

| Ferramenta | Identidade | O que faz |
|---|---|---|
| `buscar_horarios(especialidade, a_partir_de?, dias=7, unidade?)` | não | Horários livres na agenda |
| `identificar_paciente(carteirinha, nascimento)` | sim | Confirma a identidade e devolve plano, situação e nome mascarado (`"Maria A."`) |
| `propor_agendamento(carteirinha, nascimento, cod_medico, data_hora)` | sim | Confere plano ativo e se o horário está livre. **Não agenda**: devolve `proposta_id` (vale 15 min) e o resumo |
| `confirmar_agendamento(proposta_id)` | via proposta | Agenda usando `proposta_id` como protocolo idempotente: repetir devolve o mesmo número |
| `listar_agendamentos(carteirinha, nascimento)` | sim | Consultas futuras |
| `cancelar_agendamento(carteirinha, nascimento, numero, ciente_ocorrencia=false)` | sim | Com menos de 24h e sem ciência, só avisa (`precisa_ciencia=true`) |
| `consultar_manual(pergunta, k=4)` | não | Trechos do manual + ids das fontes |
| `metricas()` | não | Métricas do painel, sem PII |

Resource: `serena://regras-atendimento`, as regras de conduta do CAG.

**Travas.** O servidor não guarda sessão, então toda ferramenta com dado do paciente confere carteirinha e nascimento no legado. Dado errado não diz qual campo falhou. Depois de 5 falhas, a carteirinha fica bloqueada por 24h. A proposta fica no cofre do `Repositorio` (cifrada, com TTL), então funciona tanto em memória quanto no Postgres (`STORAGE=postgres`).

**Limite honesto.** No servidor MCP, quem conversa com o paciente é o LLM do cliente. O mascaramento de PII da Serena não se aplica aqui: o cliente vê o que o usuário digitar. As saídas devolvem o mínimo (sem CPF, carteirinha ou nome completo). A "ciência em turno separado" do cancelamento também passa a depender do cliente, já que `ciente_ocorrencia` chega explícito.

## Como conectar

Requer o extra `frameworks` (já vem no `uv sync` de dev; a Vercel não instala).

**Claude Desktop** (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "serena": {
      "command": "uv",
      "args": ["--directory", "/caminho/para/atende-saude", "run", "python", "-m", "app.mcp_server"]
    }
  }
}
```

**Claude Code:**

```bash
claude mcp add serena -- uv --directory /caminho/para/atende-saude run python -m app.mcp_server
```

O legado roda no mesmo processo (simulado, dados fictícios). Para usar o banco, defina `STORAGE=postgres` e `DATABASE_URL` no `.env`.

## Exemplo de conversa

> **Você:** Sou a Maria, carteirinha VS-410727955, nasci em 07/06/1974. Quero cardiologia nesta semana.
>
> *(Claude chama `identificar_paciente` → confirmado, plano ESSENCIAL ativo; `buscar_horarios("cardiologia")`)*
>
> **Claude:** Encontrei: 1) sex 08:00, Dr(a). Bruno Carvalho, Unidade Santa Mônica; 2) sex 08:30… Qual prefere?
>
> **Você:** A primeira.
>
> *(Claude chama `propor_agendamento` → `proposta_id=PR…`, resumo)*
>
> **Claude:** Confirma sex 08:00 com Dr(a). Bruno Carvalho na Unidade Santa Mônica (Cardiologia)?
>
> **Você:** Sim.
>
> *(Claude chama `confirmar_agendamento(PR…)` → nº AG0000001; se repetir, devolve o mesmo número)*

Testes: `tests/test_ferramentas_mcp.py` usa o cliente em memória do SDK (`mcp.Client(servidor)`).
