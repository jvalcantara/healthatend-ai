"""Tools dos agentes especialistas. Recebem `RunContext[DepsAtendimento]`.

Princípio: a tool é a fronteira de confiança. O LLM só passa tokens (`[CART_1]`) e
escolhas; identidade, confirmação prévia, idempotência e posse do agendamento são
verificadas AQUI, em código, e não dependem de o modelo "obedecer" ao prompt.
"""

from app.tools.deps import ColetorEventos, DepsAtendimento, EstadoConversa, HorarioProposto

__all__ = ["ColetorEventos", "DepsAtendimento", "EstadoConversa", "HorarioProposto"]
