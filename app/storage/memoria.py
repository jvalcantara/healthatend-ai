"""Repositório em memória: dev local e testes. NÃO use em serverless (nada persiste
entre requisições na Vercel). Implementa o Protocol `app.contracts.Repositorio` inteiro.
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from app.contracts import Evento, Mensagem, Metricas, TicketHumano, TipoEvento
from app.relogio import agora as agora_sp
from app.storage.base import DIAS_RETENCAO, TTL_COFRE_S, com_fuso, numero, percentil


class RepositorioMemoria:
    def __init__(self, *, ttl_cofre_s: float = TTL_COFRE_S):
        self.ttl_cofre_s = ttl_cofre_s
        self.mensagens: dict[str, list[Mensagem]] = defaultdict(list)
        self.eventos: list[Evento] = []
        self.tickets: dict[str, TicketHumano] = {}
        # conversa -> token -> (valor, expira_em monotônico)
        self._cofre: dict[str, dict[str, tuple[str, float]]] = defaultdict(dict)

    # ---------------------------------------------------------------- conversa
    async def salvar_mensagem(self, msg: Mensagem) -> None:
        self.mensagens[msg.conversa_id].append(msg.model_copy())

    async def historico(self, conversa_id: str, limite: int = 20) -> list[Mensagem]:
        """Últimas `limite` mensagens, em ordem cronológica (mais antiga primeiro)."""
        if limite <= 0:
            return []
        return [m.model_copy() for m in self.mensagens.get(conversa_id, [])[-limite:]]

    async def registrar_evento(self, evento: Evento) -> None:
        self.eventos.append(evento.model_copy(deep=True))

    async def salvar_ticket(self, ticket: TicketHumano) -> None:
        self.tickets[ticket.id] = ticket.model_copy()

    # ---------------------------------------------------------------- cofre PII
    async def salvar_cofre(self, conversa_id: str, tokens: dict[str, str]) -> None:
        """Mescla (upsert) os tokens e renova a expiração deles."""
        expira = time.monotonic() + self.ttl_cofre_s
        for token, valor in tokens.items():
            self._cofre[conversa_id][token] = (valor, expira)

    async def carregar_cofre(self, conversa_id: str) -> dict[str, str]:
        agora = time.monotonic()
        return {t: v for t, (v, exp) in self._cofre.get(conversa_id, {}).items() if exp > agora}

    async def limpar_cofre_expirado(self) -> int:
        agora = time.monotonic()
        n = 0
        for conversa in list(self._cofre):
            for token, (_, exp) in list(self._cofre[conversa].items()):
                if exp <= agora:
                    del self._cofre[conversa][token]
                    n += 1
        return n

    async def aplicar_retencao(self, dias_mensagens: int = DIAS_RETENCAO) -> dict[str, int]:
        """Mesma semântica da função SQL `aplicar_retencao` (cofre vencido + msgs/tickets)."""
        corte = com_fuso(agora_sp() - timedelta(days=dias_mensagens))
        n_cofre = await self.limpar_cofre_expirado()
        n_msgs = 0
        for conversa in list(self.mensagens):
            antes = len(self.mensagens[conversa])
            self.mensagens[conversa] = [
                m for m in self.mensagens[conversa] if com_fuso(m.criado_em) >= corte
            ]
            n_msgs += antes - len(self.mensagens[conversa])
            if not self.mensagens[conversa]:
                del self.mensagens[conversa]
        velhos = [i for i, t in self.tickets.items() if com_fuso(t.criado_em) < corte]
        for i in velhos:
            del self.tickets[i]
        return {"cofre": n_cofre, "mensagens": n_msgs, "tickets": len(velhos)}

    # ---------------------------------------------------------------- métricas
    async def metricas(self) -> Metricas:
        """Calculada a partir dos eventos. Chaves de `dados` lidas: ver `app/storage/base.py`."""
        conversas = {e.conversa_id for e in self.eventos}
        com_handoff = {e.conversa_id for e in self.eventos if e.tipo == TipoEvento.HANDOFF}
        por_tipo = Counter(e.tipo for e in self.eventos)
        respostas = [e.dados for e in self.eventos if e.tipo == TipoEvento.RESPOSTA_ENVIADA]

        def valores(chave: str) -> list[float]:
            return [v for d in respostas if (v := numero(d.get(chave))) is not None]

        latencias = valores("latencia_ms")
        custos = valores("custo_usd")
        intencoes = Counter(
            str(e.dados["intencao"])
            for e in self.eventos
            if e.tipo == TipoEvento.INTENCAO_DETECTADA and e.dados.get("intencao") is not None
        )
        return Metricas(
            conversas=len(conversas),
            mensagens=por_tipo[TipoEvento.MENSAGEM_RECEBIDA],
            resolvidas_sem_humano_pct=(
                100.0 * (len(conversas) - len(com_handoff)) / len(conversas) if conversas else 0.0
            ),
            handoffs=por_tipo[TipoEvento.HANDOFF],
            agendamentos=por_tipo[TipoEvento.AGENDAMENTO_CRIADO],
            guardrails_acionados=por_tipo[TipoEvento.GUARDRAIL_ACIONADO],
            latencia_media_ms=sum(latencias) / len(latencias) if latencias else 0.0,
            latencia_p95_ms=percentil(latencias, 0.95),
            custo_medio_usd=sum(custos) / len(custos) if custos else 0.0,
            legado_chamadas=int(sum(valores("legado_chamadas"))),
            legado_retries=int(sum(valores("legado_retries"))),
            legado_falhas_para_usuario=por_tipo[TipoEvento.ERRO_LEGADO],
            intencoes=dict(intencoes),
        )

    async def contar_msgs(self, visitante: str | None = None, desde: datetime | None = None) -> int:
        """Conta eventos MENSAGEM_RECEBIDA (filtro por `dados.visitante` e `criado_em >= desde`)."""
        limite = com_fuso(desde) if desde else None
        return sum(
            1
            for e in self.eventos
            if e.tipo == TipoEvento.MENSAGEM_RECEBIDA
            and (visitante is None or e.dados.get("visitante") == visitante)
            and (limite is None or com_fuso(e.criado_em) >= limite)
        )
