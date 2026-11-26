"""Bate no legado REAL (com latência e falhas ligadas) e mostra como o adapter se comporta.

Uso:
    make legado                     # em outro terminal (ou `make up`)
    uv run python -m scripts.estresse_legado --n 40

Gera os números de resiliência que vão para o README.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import date, timedelta
from pathlib import Path

from app.adapters.legado import ErroLegado, LegadoClient, LegadoIndisponivel
from app.models import Especialidade

PACIENTES = json.loads(Path("data/pacientes.json").read_text(encoding="utf-8"))


async def main(n: int, url: str, timeout: float) -> None:
    cliente = LegadoClient(url, timeout=timeout, tentativas=3)
    ativos = [p for p in PACIENTES if p["situacao"] == "ATIVO"]
    ok = erros_negocio = indisponivel = 0
    latencias: list[float] = []

    async def uma(i: int):
        nonlocal ok, erros_negocio, indisponivel
        p = ativos[i % len(ativos)]
        t0 = time.perf_counter()
        try:
            await cliente.consultar_beneficiario(p["carteirinha"])
            esp = list(Especialidade)[i % len(Especialidade)]
            hs = await cliente.buscar_horarios(esp, date.today() + timedelta(days=1), dias=10)
            if hs:
                await cliente.agendar(
                    p["carteirinha"], hs[i % len(hs)].cod_medico, hs[i % len(hs)].data_hora
                )
            ok += 1
        except ErroLegado:
            erros_negocio += 1
        except LegadoIndisponivel:
            indisponivel += 1
        latencias.append(time.perf_counter() - t0)

    await asyncio.gather(*(uma(i) for i in range(n)))
    await cliente.aclose()

    latencias.sort()
    p95 = latencias[int(len(latencias) * 0.95) - 1]
    print(f"\nFluxos: {n}  (consultar beneficiário → buscar horários → agendar)")
    print(f"  concluídos:              {ok}")
    print(f"  erros de negócio:        {erros_negocio}  (ex.: horário pego por outro fluxo)")
    print(f"  legado indisponível:     {indisponivel}")
    print(f"  chamadas ao legado:      {cliente.stats['chamadas']}")
    print(f"  retries feitos:          {cliente.stats['retries']}")
    print(f"  falhas definitivas:      {cliente.stats['falhas_definitivas']}")
    print(f"  latência p95 por fluxo:  {p95:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--url", default="http://localhost:8090")
    ap.add_argument("--timeout", type=float, default=5.0)
    a = ap.parse_args()
    asyncio.run(main(a.n, a.url, a.timeout))
