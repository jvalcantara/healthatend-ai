"""Aplicação FastAPI da HealthAtend.AI (entrypoint da Vercel: `app/main.py` exporta `app`).

Rotas:
    POST /api/chat          conversa com a Serena (rate limit por visitante + teto diário)
    GET  /api/metricas      métricas ao vivo para o /painel
    GET  /api/agent-score   Agent Score por versão (lê evals/results/*.json)
    GET  /api/health        liveness
    /legado/...             sistema legado simulado (SISAG), montado como sub-app
    GET  /, /painel         páginas (na Vercel o CDN serve `public/` antes da função)
"""

from __future__ import annotations

import inspect
import logging
import os
import uuid
from datetime import date, datetime, time
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.config import Settings
from app.contracts import Metricas, Repositorio, ServicoAtendimento
from app.guardrails.emergencia import detectar_emergencia, resposta_emergencia
from app.web.agent_score import carregar_agent_score
from app.web.deps import obter_repositorio, obter_servico, obter_settings
from app.web.schemas import AgentScore, PedidoChat, RespostaChat
from app.web.seguranca import HeadersSeguranca, visitante_da_requisicao

log = logging.getLogger("atende.web")

PUBLIC = Path(__file__).resolve().parent.parent / "public"
VERSAO = "0.1.0"

app = FastAPI(
    title="HealthAtend.AI: API da Serena",
    version=VERSAO,
    description="Projeto de portfólio. Empresa e dados fictícios.",
)

# ------------------------------------------------------------------ observabilidade
try:  # módulo do agente INFRA; opcional para não derrubar a app
    from app.observabilidade import configurar, instrumentar_fastapi

    configurar()
    instrumentar_fastapi(app)
except Exception as e:  # noqa: BLE001
    log.info("observabilidade desativada: %s", e)

# ------------------------------------------------------------------ middlewares
_origens = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if os.getenv("VERCEL_PROJECT_PRODUCTION_URL"):
    _origens.append(f"https://{os.environ['VERCEL_PROJECT_PRODUCTION_URL']}")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origens or ["http://localhost:8000", "http://127.0.0.1:8000"],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    max_age=600,
)
app.add_middleware(HeadersSeguranca)

SettingsDep = Annotated[Settings, Depends(obter_settings)]
ServicoDep = Annotated[ServicoAtendimento, Depends(obter_servico)]
RepoDep = Annotated[Repositorio, Depends(obter_repositorio)]


def _inicio_do_dia() -> datetime:
    # Naive, no mesmo relógio de `datetime.now()` usado nos contratos.
    return datetime.combine(date.today(), time.min)


def _texto_demo(settings: Settings) -> str:
    return (
        f"Olá! Eu sou a {settings.nome_assistente}.\n\n"
        "No momento esta demonstração está em **modo demonstração**: a chave do modelo de "
        "linguagem não está configurada, então não consigo processar sua mensagem de verdade.\n\n"
        "Quando estou ativa, eu ajudo a **marcar, remarcar e cancelar consultas** no sistema "
        "da clínica e a tirar **dúvidas sobre o plano** (coberturas, carências, reembolso), "
        "sempre citando o manual do beneficiário. Casos sensíveis vão para um atendente humano."
    )


def _texto_limite(tipo: str, settings: Settings) -> str:
    if tipo == "visitante":
        return (
            f"Você chegou ao limite de {settings.limite_msgs_por_visitante} mensagens de hoje "
            "nesta demonstração. Obrigada por testar! Volte amanhã ou veja o painel técnico "
            "em /painel."
        )
    return (
        "A demonstração atingiu o limite de mensagens de hoje (é um projeto de portfólio com "
        "custo controlado). Volte amanhã ou veja o painel técnico em /painel."
    )


async def _chamar_servico(
    servico: ServicoAtendimento, conversa_id: str, texto: str, visitante: str
):
    """Passa `visitante` só se a implementação aceitar (o contrato base não exige)."""
    try:
        params = inspect.signature(servico.responder).parameters
    except (TypeError, ValueError):
        params = {}
    aceita = "visitante" in params or any(p.kind is p.VAR_KEYWORD for p in params.values())
    if aceita:
        return await servico.responder(conversa_id, texto, visitante=visitante)
    return await servico.responder(conversa_id, texto)


# ------------------------------------------------------------------ API
@app.get("/api/health")
async def health(settings: SettingsDep) -> dict:
    return {
        "status": "ok",
        "versao": VERSAO,
        "ambiente": settings.ambiente,
        "modo_demo": not settings.anthropic_api_key,
        "storage": settings.storage,
    }


@app.post("/api/chat", response_model=RespostaChat)
async def chat(
    pedido: PedidoChat,
    request: Request,
    settings: SettingsDep,
    servico: ServicoDep,
    repo: RepoDep,
):
    conversa_id = pedido.conversa_id or uuid.uuid4().hex
    visitante = visitante_da_requisicao(request)

    # SEGURANÇA PRIMEIRO: emergência é tratada SEMPRE, mesmo em modo demonstração ou com o
    # limite de custo estourado. O caminho de emergência é determinístico (não chama LLM).
    emergencia = detectar_emergencia(pedido.mensagem)
    if emergencia is not None:
        if settings.anthropic_api_key:
            try:
                resposta = await _chamar_servico(servico, conversa_id, pedido.mensagem, visitante)
                return RespostaChat(**resposta.model_dump())
            except Exception:  # noqa: BLE001
                log.exception("falha no atendimento de emergência; usando resposta fixa")
        return RespostaChat(
            conversa_id=conversa_id,
            texto=resposta_emergencia(emergencia, settings.nome_assistente),
            agente="guardrail",
            modo_demo=not settings.anthropic_api_key,
        )

    if not settings.anthropic_api_key:
        return RespostaChat(
            conversa_id=conversa_id, texto=_texto_demo(settings), agente="demo", modo_demo=True
        )

    desde = _inicio_do_dia()
    tipo_limite = None
    try:
        if await repo.contar_msgs(desde=desde) >= settings.teto_diario_msgs:
            tipo_limite = "global"
        elif (
            await repo.contar_msgs(visitante=visitante, desde=desde)
            >= settings.limite_msgs_por_visitante
        ):
            tipo_limite = "visitante"
    except Exception:  # noqa: BLE001
        # Sem contagem confiável, fecha a porta: protege o custo da demo pública.
        log.exception("falha ao contar mensagens")
        tipo_limite = "global"
    if tipo_limite:
        corpo = RespostaChat(
            conversa_id=conversa_id,
            texto=_texto_limite(tipo_limite, settings),
            agente="limite",
            limite_atingido=True,
            tipo_limite=tipo_limite,
        )
        return JSONResponse(status_code=429, content=corpo.model_dump(mode="json"))

    try:
        resposta = await _chamar_servico(servico, conversa_id, pedido.mensagem, visitante)
    except Exception:  # noqa: BLE001
        log.exception("falha no atendimento")
        corpo = RespostaChat(
            conversa_id=conversa_id,
            texto=(
                "Desculpe, tive um problema para responder agora. Tente de novo em instantes. "
                "Se for urgente, ligue para a central ou, em emergências, para o SAMU (192)."
            ),
            agente="erro",
        )
        return JSONResponse(status_code=503, content=corpo.model_dump(mode="json"))
    return RespostaChat(**resposta.model_dump())


@app.get("/api/metricas", response_model=Metricas)
async def metricas(repo: RepoDep):
    try:
        m = await repo.metricas()
    except Exception as e:  # noqa: BLE001
        log.exception("falha ao calcular métricas")
        raise HTTPException(503, "métricas indisponíveis") from e
    return JSONResponse(m.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@app.get("/api/agent-score", response_model=AgentScore)
async def agent_score() -> AgentScore:
    return carregar_agent_score()


# ------------------------------------------------------------------ legado (sub-app)
try:
    from legado_mock.server import app as legado_app

    app.mount("/legado", legado_app)
except Exception as e:  # noqa: BLE001
    log.warning("legado não montado: %s", e)


# ------------------------------------------------------------------ páginas e estáticos
# Na Vercel, `public/` é servido pelo CDN (não usamos app.mount nele, como pede a doc);
# estas rotas atendem o desenvolvimento local e servem de fallback.
@app.get("/", include_in_schema=False)
async def pagina_inicial():
    return FileResponse(PUBLIC / "index.html")


@app.get("/painel", include_in_schema=False)
async def pagina_painel():
    return FileResponse(PUBLIC / "painel.html")


@app.get("/assets/{caminho:path}", include_in_schema=False)
async def assets(caminho: str):
    base = (PUBLIC / "assets").resolve()
    alvo = (base / caminho).resolve()
    if not alvo.is_relative_to(base) or not alvo.is_file():
        raise HTTPException(404)
    return FileResponse(alvo)


@app.get("/favicon.svg", include_in_schema=False)
async def favicon():
    return FileResponse(PUBLIC / "favicon.svg", media_type="image/svg+xml")
