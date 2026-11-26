"""SISAG 2.3: o "sistema legado" de agenda e cadastro das Clínicas Vale Serrano (fictício).

Ruim de propósito, como muitos sistemas reais que agentes de CX precisam integrar:
- XML em ISO-8859-1, nomes de campo crípticos, datas como texto (DDMMAAAA / AAAAMMDDHHMM)
- códigos de retorno no corpo (HTTP 200 mesmo quando a operação falha)
- latência alta e falhas aleatórias: 503, XML truncado e travamentos longos
- às vezes a escrita é efetivada e só DEPOIS a resposta falha (por isso o adapter usa
  chave de idempotência em `marcar`)

Configuração por variáveis de ambiente:
    LEGADO_LATENCIA_MIN / LEGADO_LATENCIA_MAX  (segundos)
    LEGADO_TAXA_ERRO                           (0.0 a 1.0)
    LEGADO_TRAVAMENTO_S                        (duração de um "travamento", padrão 12 s)
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

CD_PLANO = {"ESSENCIAL": "01", "INTEGRAL": "02"}
ST_BENEF = {"ATIVO": "A", "SUSPENSO": "S", "CANCELADO": "C"}


@dataclass
class Config:
    latencia_min: float = float(os.getenv("LEGADO_LATENCIA_MIN", "0.8"))
    latencia_max: float = float(os.getenv("LEGADO_LATENCIA_MAX", "2.5"))
    taxa_erro: float = float(os.getenv("LEGADO_TAXA_ERRO", "0.10"))
    travamento_s: float = float(os.getenv("LEGADO_TRAVAMENTO_S", "12"))


@dataclass
class Estado:
    hoje: date
    rede: dict
    pacientes: dict[str, dict]
    agendamentos: dict[str, dict] = field(default_factory=dict)
    protocolos: dict[str, str] = field(default_factory=dict)  # NR_PROT_CLI -> NR_AGEND
    seq: int = 7000

    def proximo_nr(self) -> str:
        self.seq += 1
        return f"AG{self.seq:07d}"


def carregar_estado(hoje: date | None = None) -> Estado:
    rede = json.loads((DATA_DIR / "rede.json").read_text(encoding="utf-8"))
    pacientes = json.loads((DATA_DIR / "pacientes.json").read_text(encoding="utf-8"))
    return Estado(
        hoje=hoje or date.today(),
        rede=rede,
        pacientes={p["carteirinha"]: p for p in pacientes},
    )


def criar_app(config: Config | None = None, estado: Estado | None = None) -> FastAPI:
    app = FastAPI(title="SISAG 2.3 (legado simulado)")
    app.state.config = config or Config()
    app.state.estado = estado or carregar_estado()

    # ------------------------------------------------------------------ helpers
    def xml(corpo: str) -> Response:
        doc = f'<?xml version="1.0" encoding="ISO-8859-1"?>\n<SISAG>{corpo}</SISAG>'
        return Response(
            content=doc.encode("iso-8859-1", errors="replace"),
            media_type="text/xml; charset=ISO-8859-1",
        )

    def ret(cod: str, msg: str = "") -> str:
        return f'<RET COD="{cod}" MSG="{escape(msg)}"/>'

    async def caos(request: Request) -> Response | None:
        """Latência + falhas. Retorna uma resposta de erro ou None (segue normal)."""
        cfg: Config = request.app.state.config
        if cfg.latencia_max > 0:
            await asyncio.sleep(random.uniform(cfg.latencia_min, cfg.latencia_max))
        if random.random() >= cfg.taxa_erro:
            return None
        tipo = random.random()
        if tipo < 0.5:
            return HTMLResponse(
                "<html><body><h1>503 Servico temporariamente indisponivel</h1></body></html>",
                status_code=503,
            )
        if tipo < 0.75:
            return Response(
                content=b'<?xml version="1.0" encoding="ISO-8859-1"?>\n<SISAG><RET COD="00"',
                media_type="text/xml; charset=ISO-8859-1",
            )
        await asyncio.sleep(cfg.travamento_s)
        return PlainTextResponse("ERRO INTERNO: TIMEOUT NO BANCO", status_code=500)

    def slots_do_medico(med: dict, dia: date) -> list[datetime]:
        if dia.weekday() not in med["dias_semana"]:
            return []
        inicio, fim = (8, 12) if med["turno"] == "manha" else (14, 18)
        base = datetime(dia.year, dia.month, dia.day, inicio)
        todos = [base + timedelta(minutes=30 * i) for i in range((fim - inicio) * 2)]
        # metade da agenda já vem "ocupada", de forma determinística por médico+dia
        rnd = random.Random(f"{med['cod']}-{dia.isoformat()}")
        return [s for s in todos if rnd.random() > 0.5]

    def ocupado(estado: Estado, cod_med: str, dt: datetime) -> bool:
        return any(
            a["CD_MED"] == cod_med and a["DT_HR"] == dt and a["ST"] == "M"
            for a in estado.agendamentos.values()
        )

    def medico(estado: Estado, cod: str) -> dict | None:
        return next((m for m in estado.rede["medicos"] if m["cod"] == cod), None)

    # ------------------------------------------------------------------ rotas
    @app.get("/status")
    async def status():
        return PlainTextResponse("SISAG 2.3 OK")

    @app.get("/cgi-bin/sisag/benef.xml")
    async def beneficiario(request: Request, NR_CART: str):
        if erro := await caos(request):
            return erro
        estado: Estado = request.app.state.estado
        p = estado.pacientes.get(NR_CART.strip().upper())
        if not p:
            return xml(ret("04", "BENEFICIARIO NAO LOCALIZADO"))
        nasc = date.fromisoformat(p["nascimento"])
        adesao = estado.hoje - timedelta(days=30 * p["meses_desde_adesao"])
        return xml(
            ret("00")
            + "<BENEF>"
            + f"<NR_CART>{p['carteirinha']}</NR_CART>"
            + f"<NM_BENEF>{escape(p['nome'].upper())}</NM_BENEF>"
            + f"<DT_NASC>{nasc:%d%m%Y}</DT_NASC>"
            + f"<CD_PLANO>{CD_PLANO[p['plano']]}</CD_PLANO>"
            + f"<FL_ODONTO>{'S' if p['odonto'] else 'N'}</FL_ODONTO>"
            + f"<DT_ADESAO>{adesao:%Y%m%d}</DT_ADESAO>"
            + f"<ST_BENEF>{ST_BENEF[p['situacao']]}</ST_BENEF>"
            + "</BENEF>"
        )

    @app.get("/cgi-bin/sisag/agenda.xml")
    async def agenda(
        request: Request,
        CD_ESPEC: str,
        DT_INI: str,
        QT_DIAS: int = 7,
        CD_UNID: str | None = None,
    ):
        if erro := await caos(request):
            return erro
        estado: Estado = request.app.state.estado
        try:
            ini = datetime.strptime(DT_INI, "%Y%m%d").date()
        except ValueError:
            return xml(ret("90", "PARAMETRO DT_INI INVALIDO"))
        meds = [
            m
            for m in estado.rede["medicos"]
            if m["especialidade"] == CD_ESPEC.upper() and (not CD_UNID or m["unidade"] == CD_UNID)
        ]
        if not meds:
            return xml(ret("20", "ESPECIALIDADE SEM PROFISSIONAL"))
        itens = []
        for d in range(min(QT_DIAS, 30)):
            dia = ini + timedelta(days=d)
            for m in meds:
                for s in slots_do_medico(m, dia):
                    if s > datetime.now() and not ocupado(estado, m["cod"], s):
                        itens.append(
                            "<HORARIO>"
                            f"<CD_MED>{m['cod']}</CD_MED>"
                            f"<NM_MED>{escape(m['nome'].upper())}</NM_MED>"
                            f"<CD_UNID>{m['unidade']}</CD_UNID>"
                            f"<DT_HR>{s:%Y%m%d%H%M}</DT_HR>"
                            "</HORARIO>"
                        )
        return xml(ret("00") + f"<QT_REG>{len(itens)}</QT_REG>" + "".join(itens))

    @app.post("/cgi-bin/sisag/marcar")
    async def marcar(
        request: Request,
        NR_CART: str = Form(...),
        CD_MED: str = Form(...),
        DT_HR: str = Form(...),
        NR_PROT_CLI: str = Form(""),
    ):
        cfg: Config = request.app.state.config
        estado: Estado = request.app.state.estado

        # Idempotência: o mesmo protocolo do cliente devolve o mesmo agendamento.
        if NR_PROT_CLI and NR_PROT_CLI in estado.protocolos:
            nr = estado.protocolos[NR_PROT_CLI]
            return xml(ret("00", "PROTOCOLO JA PROCESSADO") + f"<NR_AGEND>{nr}</NR_AGEND>")

        # Às vezes a escrita acontece e a resposta se perde no caminho.
        efetiva_antes_de_falhar = random.random() < 0.5

        def efetivar() -> str:
            p = estado.pacientes.get(NR_CART.strip().upper())
            if not p:
                return ret("04", "BENEFICIARIO NAO LOCALIZADO")
            if p["situacao"] != "ATIVO":
                return ret("11", f"BENEFICIARIO COM SITUACAO {ST_BENEF[p['situacao']]}")
            m = medico(estado, CD_MED)
            if not m:
                return ret("21", "PROFISSIONAL INEXISTENTE")
            try:
                dt = datetime.strptime(DT_HR, "%Y%m%d%H%M")
            except ValueError:
                return ret("90", "PARAMETRO DT_HR INVALIDO")
            if dt not in slots_do_medico(m, dt.date()) or ocupado(estado, CD_MED, dt):
                return ret("10", "HORARIO INDISPONIVEL")
            mesma_espec = [
                a
                for a in estado.agendamentos.values()
                if a["NR_CART"] == p["carteirinha"]
                and a["ST"] == "M"
                and a["DT_HR"] > datetime.now()
                and medico(estado, a["CD_MED"])["especialidade"] == m["especialidade"]
            ]
            if len(mesma_espec) >= 2:
                return ret("12", "LIMITE DE AGENDAMENTOS NA ESPECIALIDADE")
            nr = estado.proximo_nr()
            estado.agendamentos[nr] = {
                "NR_AGEND": nr,
                "NR_CART": p["carteirinha"],
                "CD_MED": CD_MED,
                "DT_HR": dt,
                "ST": "M",
            }
            if NR_PROT_CLI:
                estado.protocolos[NR_PROT_CLI] = nr
            return ret("00") + f"<NR_AGEND>{nr}</NR_AGEND>"

        if cfg.taxa_erro > 0 and efetiva_antes_de_falhar and random.random() < cfg.taxa_erro:
            efetivar()
            return HTMLResponse("<h1>502 Bad Gateway</h1>", status_code=502)
        if erro := await caos(request):
            return erro
        return xml(efetivar())

    @app.post("/cgi-bin/sisag/desmarcar")
    async def desmarcar(request: Request, NR_AGEND: str = Form(...)):
        if erro := await caos(request):
            return erro
        estado: Estado = request.app.state.estado
        a = estado.agendamentos.get(NR_AGEND.strip().upper())
        if not a:
            return xml(ret("30", "AGENDAMENTO NAO LOCALIZADO"))
        ocorrencia = a["ST"] == "M" and (a["DT_HR"] - datetime.now()) < timedelta(hours=24)
        a["ST"] = "C"  # idempotente: desmarcar de novo não dá erro
        return xml(ret("00") + f"<FL_OCORR>{'S' if ocorrencia else 'N'}</FL_OCORR>")

    @app.get("/cgi-bin/sisag/agendamentos.xml")
    async def agendamentos(request: Request, NR_CART: str):
        if erro := await caos(request):
            return erro
        estado: Estado = request.app.state.estado
        itens = []
        for a in estado.agendamentos.values():
            if a["NR_CART"] != NR_CART.strip().upper() or a["ST"] != "M":
                continue
            m = medico(estado, a["CD_MED"])
            itens.append(
                "<AGEND>"
                f"<NR_AGEND>{a['NR_AGEND']}</NR_AGEND>"
                f"<CD_MED>{m['cod']}</CD_MED>"
                f"<NM_MED>{escape(m['nome'].upper())}</NM_MED>"
                f"<CD_ESPEC>{m['especialidade']}</CD_ESPEC>"
                f"<CD_UNID>{m['unidade']}</CD_UNID>"
                f"<DT_HR>{a['DT_HR']:%Y%m%d%H%M}</DT_HR>"
                "</AGEND>"
            )
        return xml(ret("00") + "".join(itens))

    return app


app = criar_app()
