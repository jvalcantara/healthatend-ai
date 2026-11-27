"""SISAG 2.3: o "sistema legado" de agenda e cadastro da rede HealthAtend.AI (fictícia).

Ruim de propósito, como muitos sistemas reais que agentes de CX precisam integrar:
- XML em ISO-8859-1, nomes de campo crípticos, datas como texto (DDMMAAAA / AAAAMMDDHHMM)
- códigos de retorno no corpo (HTTP 200 mesmo quando a operação falha)
- latência alta e falhas aleatórias: 503, XML truncado e travamentos longos
- às vezes a escrita é efetivada e só DEPOIS a resposta falha (por isso o adapter usa
  chave de idempotência em `marcar`)

Configuração por variáveis de ambiente (lidas quando a `Config` é criada):
    LEGADO_LATENCIA_MIN / LEGADO_LATENCIA_MAX  (segundos; padrão 0.8 / 2.5)
    LEGADO_TAXA_ERRO                           (0.0 a 1.0; padrão 0.05)
    LEGADO_TRAVAMENTO_S                        (duração de um "travamento"; padrão 4 s)
    LEGADO_STORAGE                             (memoria | postgres; padrão memoria)
    DATABASE_URL                               (usado quando LEGADO_STORAGE=postgres)
    LEGADO_TOKEN                               (se definido, toda rota exceto /status exige
                                                o header `X-Legado-Token` com esse valor)

Caos: os padrões (5% de falhas, travamento de 4 s) são SEGUROS para a demo pública, em que
o legado roda no mesmo processo da API (`app/legado_local.py`) e cada travamento conta no
tempo da função serverless: 3 tentativas x (2,5 s + 4 s) cabem com folga no `maxDuration`.
Para estressar de verdade (Docker, `scripts/estresse_legado.py`), suba os valores por env
(o `docker-compose.yml` usa 10% e 12 s, o legado "ruim de propósito" original).

Segurança: o legado não tem autenticação de usuário (como muitos sistemas internos). Por isso
ele NÃO é exposto publicamente: em produção a API fala com ele dentro do processo (sem rede),
sem OpenAPI/docs, e `LEGADO_TOKEN` protege o caso em que ele roda separado (Docker).

Estado: agendamentos, protocolos de idempotência e a sequência de números ficam num
"store" plugável (`legado_mock/store.py`). Em memória para dev/testes; no Postgres
(`db/003_legado.sql`) no deploy serverless, onde a app é montada em `/legado` dentro da
app principal (nenhuma rota depende de estar na raiz). Rede e pacientes são estáticos e
vêm de `data/*.json`.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from app.relogio import agora
from app.relogio import hoje as hoje_sp
from legado_mock.store import StoreLegado, criar_store

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

CD_PLANO = {"ESSENCIAL": "01", "INTEGRAL": "02"}
ST_BENEF = {"ATIVO": "A", "SUSPENSO": "S", "CANCELADO": "C"}


def _env_float(nome: str, padrao: float) -> float:
    return float(os.getenv(nome) or padrao)


_CART_VISITANTE = re.compile(r"VS-\d{5,12}")


@dataclass
class Config:
    latencia_min: float = field(default_factory=lambda: _env_float("LEGADO_LATENCIA_MIN", 0.8))
    latencia_max: float = field(default_factory=lambda: _env_float("LEGADO_LATENCIA_MAX", 2.5))
    taxa_erro: float = field(default_factory=lambda: _env_float("LEGADO_TAXA_ERRO", 0.05))
    travamento_s: float = field(default_factory=lambda: _env_float("LEGADO_TRAVAMENTO_S", 4.0))
    # Demonstração: carteirinha fora do cadastro vira um beneficiário "visitante" (ativo,
    # Plano Essencial, sem carência), sem conferir nascimento. Assim qualquer pessoa testa o
    # fluxo completo no site. Determinístico e sem estado: funciona em serverless.
    cadastro_aberto: bool = field(
        default_factory=lambda: os.getenv("LEGADO_CADASTRO_ABERTO", "false").lower() == "true"
    )


@dataclass
class Estado:
    rede: dict
    pacientes: dict[str, dict]
    store: StoreLegado  # agendamentos + protocolos + sequência (memória ou Postgres)
    hoje_fixo: date | None = None  # só testes; None = data de hoje em São Paulo, NA HORA

    @property
    def hoje(self) -> date:
        # Não congela no import: uma instância serverless "quente" atravessa a meia-noite.
        return self.hoje_fixo or hoje_sp()


def carregar_estado(hoje: date | None = None, store: StoreLegado | None = None) -> Estado:
    """Dados estáticos de `data/*.json` + store escolhido por LEGADO_STORAGE (ou o dado)."""
    rede = json.loads((DATA_DIR / "rede.json").read_text(encoding="utf-8"))
    pacientes = json.loads((DATA_DIR / "pacientes.json").read_text(encoding="utf-8"))
    return Estado(
        rede=rede,
        pacientes={p["carteirinha"]: p for p in pacientes},
        store=store if store is not None else criar_store(),
        hoje_fixo=hoje,
    )


HEADER_TOKEN = "X-Legado-Token"
ROTAS_LIVRES = {"/status"}  # healthcheck do Docker; não expõe dado nenhum


def criar_app(config: Config | None = None, estado: Estado | None = None) -> FastAPI:
    # Sem /docs, /redoc e /openapi.json: não publicar o mapa das rotas do legado.
    app = FastAPI(
        title="SISAG 2.3 (legado simulado)", docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.config = config or Config()
    app.state.estado = estado or carregar_estado()

    @app.middleware("http")
    async def exigir_token(request: Request, call_next):
        """Com `LEGADO_TOKEN` definido, exige `X-Legado-Token` igual (comparação constante)."""
        esperado = os.getenv("LEGADO_TOKEN")
        caminho = request.scope["path"]
        raiz = request.scope.get("root_path", "")
        if raiz and caminho.startswith(raiz):  # montado em /legado: caminho relativo
            caminho = caminho[len(raiz) :]
        if esperado and caminho not in ROTAS_LIVRES:
            recebido = request.headers.get(HEADER_TOKEN, "")
            if not hmac.compare_digest(recebido.encode(), esperado.encode()):
                return PlainTextResponse("ACESSO NEGADO", status_code=401)
        return await call_next(request)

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

    def paciente(request: Request, nr_cart: str) -> dict | None:
        estado: Estado = request.app.state.estado
        chave = nr_cart.strip().upper()
        if p := estado.pacientes.get(chave):
            return p
        if request.app.state.config.cadastro_aberto and _CART_VISITANTE.fullmatch(chave):
            return {
                "carteirinha": chave,
                "nome": "Visitante",
                "nascimento": "1990-01-01",  # não é conferido (FL_DEMO=S)
                "plano": "ESSENCIAL",
                "odonto": False,
                "meses_desde_adesao": 24,
                "situacao": "ATIVO",
                "demo": True,
            }
        return None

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
        p = paciente(request, NR_CART)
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
            + ("<FL_DEMO>S</FL_DEMO>" if p.get("demo") else "")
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
        n_dias = min(QT_DIAS, 30)
        ini_dt = datetime(ini.year, ini.month, ini.day)
        tomados = await estado.store.ocupados(
            [m["cod"] for m in meds], ini_dt, ini_dt + timedelta(days=max(n_dias, 0))
        )
        itens = []
        for d in range(n_dias):
            dia = ini + timedelta(days=d)
            for m in meds:
                for s in slots_do_medico(m, dia):
                    if s > agora() and (m["cod"], s) not in tomados:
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
        if NR_PROT_CLI and (nr := await estado.store.por_protocolo(NR_PROT_CLI)):
            return xml(ret("00", "PROTOCOLO JA PROCESSADO") + f"<NR_AGEND>{nr}</NR_AGEND>")

        # Às vezes a escrita acontece e a resposta se perde no caminho.
        efetiva_antes_de_falhar = random.random() < 0.5

        async def efetivar() -> str:
            p = paciente(request, NR_CART)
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
            if dt not in slots_do_medico(m, dt.date()):
                return ret("10", "HORARIO INDISPONIVEL")
            r = await estado.store.marcar(
                nr_cart=p["carteirinha"],
                cd_med=CD_MED,
                dt_hr=dt,
                prot=NR_PROT_CLI,
                cods_mesma_espec=[
                    x["cod"]
                    for x in estado.rede["medicos"]
                    if x["especialidade"] == m["especialidade"]
                ],
                agora=agora(),
            )
            if r.cod == "10":
                return ret("10", "HORARIO INDISPONIVEL")
            if r.cod == "12":
                return ret("12", "LIMITE DE AGENDAMENTOS NA ESPECIALIDADE")
            if r.ja_processado:
                return ret("00", "PROTOCOLO JA PROCESSADO") + f"<NR_AGEND>{r.nr}</NR_AGEND>"
            return ret("00") + f"<NR_AGEND>{r.nr}</NR_AGEND>"

        if cfg.taxa_erro > 0 and efetiva_antes_de_falhar and random.random() < cfg.taxa_erro:
            await efetivar()
            return HTMLResponse("<h1>502 Bad Gateway</h1>", status_code=502)
        if erro := await caos(request):
            return erro
        return xml(await efetivar())

    @app.post("/cgi-bin/sisag/desmarcar")
    async def desmarcar(request: Request, NR_AGEND: str = Form(...)):
        if erro := await caos(request):
            return erro
        estado: Estado = request.app.state.estado
        # idempotente: desmarcar de novo não dá erro (devolve a linha como estava antes)
        a = await estado.store.cancelar(NR_AGEND.strip().upper())
        if not a:
            return xml(ret("30", "AGENDAMENTO NAO LOCALIZADO"))
        ocorrencia = a["ST"] == "M" and (a["DT_HR"] - agora()) < timedelta(hours=24)
        return xml(ret("00") + f"<FL_OCORR>{'S' if ocorrencia else 'N'}</FL_OCORR>")

    @app.get("/cgi-bin/sisag/agendamentos.xml")
    async def agendamentos(request: Request, NR_CART: str):
        if erro := await caos(request):
            return erro
        estado: Estado = request.app.state.estado
        itens = []
        for a in await estado.store.ativos_do_benef(NR_CART.strip().upper()):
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


# app usada pela API (in-process): cadastro aberto por padrão, para a demonstração no site.
app = criar_app(
    Config(cadastro_aberto=os.getenv("LEGADO_CADASTRO_ABERTO", "true").lower() == "true")
)
