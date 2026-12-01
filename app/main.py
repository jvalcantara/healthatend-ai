"""Aplicação FastAPI da HealthAtend.AI (entrypoint da Vercel: `app/main.py` exporta `app`).

Rotas:
    POST /api/chat          conversa com a Serena (rate limit por visitante + teto diário)
    GET  /api/metricas      métricas ao vivo para o /painel
    GET  /api/agent-score   Agent Score por versão (lê evals/results/*.json)
    GET  /api/health        liveness (+ legado ok/erro, sem detalhes)
    GET  /api/cron/retencao retenção LGPD (cron diário da Vercel; Bearer CRON_SECRET)
    /legado/...             legado simulado: SÓ com LEGADO_PUBLICO=true e fora de produção
    GET  /, /painel         páginas (na Vercel o CDN serve `public/` antes da função)
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import inspect
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.config import Settings
from app.contracts import Metricas, Papel, Repositorio, ServicoAtendimento
from app.guardrails.emergencia import detectar_emergencia, resposta_emergencia
from app.relogio import FUSO, inicio_do_dia
from app.web.agent_score import carregar_agent_score
from app.web.deps import obter_repositorio, obter_servico, obter_settings
from app.web.schemas import AgentScore, PedidoChat, RespostaChat
from app.web.seguranca import (
    HeadersSeguranca,
    conversa_do_visitante,
    nova_conversa_id,
    visitante_da_requisicao,
)

log = logging.getLogger("atende.web")

PUBLIC = Path(__file__).resolve().parent.parent / "public"
VERSAO = "0.1.0"

# Em produção a API não publica /docs, /redoc nem /openapi.json: o mapa de rotas não
# precisa estar à mão de quem procura o que atacar. Em dev continuam disponíveis.
_PRODUCAO = os.getenv("VERCEL_ENV") == "production"

app = FastAPI(
    title="HealthAtend.AI: API da Serena",
    version=VERSAO,
    description="Projeto de portfólio. Empresa e dados fictícios.",
    docs_url=None if _PRODUCAO else "/docs",
    redoc_url=None if _PRODUCAO else "/redoc",
    openapi_url=None if _PRODUCAO else "/openapi.json",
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

# Mensagens de emergência são registradas com este "visitante" para que o teto diário de
# emergência seja contável com `contar_msgs` e para que emergências não consumam o teto normal.
VISITANTE_EMERGENCIA = "emergencia"


def _config_int(settings: Settings, nome: str, padrao: int) -> int:
    """Settings (se o ORQUESTRADOR adicionar o campo) > env > padrão."""
    valor = getattr(settings, nome, None)
    if valor is None:
        valor = os.getenv(nome.upper(), padrao)
    try:
        return int(valor)
    except (TypeError, ValueError):
        return padrao


def _inicio_do_dia() -> datetime:
    """Meia-noite de HOJE em São Paulo, com fuso (a Vercel roda em UTC: um datetime ingênuo
    seria lido como meia-noite UTC = 21h de Brasília e o teto "zeraria" à noite)."""
    return inicio_do_dia().replace(tzinfo=FUSO)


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
    if tipo == "conversa":
        return (
            "Esta conversa chegou ao limite de mensagens da demonstração. Clique em "
            '"Nova conversa" para começar outra ou veja o painel técnico em /painel.'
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


async def _msgs_da_conversa(repo: Repositorio, conversa_id: str, limite: int) -> int:
    """Mensagens do paciente já gravadas na conversa (até `limite`, basta saber se chegou)."""
    hist = await repo.historico(conversa_id, limite=limite * 2 + 10)
    return sum(1 for m in hist if m.papel == Papel.USUARIO)


async def _tipo_limite(
    repo: Repositorio, settings: Settings, visitante: str, conversa_id: str, nova: bool
) -> str | None:
    desde = _inicio_do_dia()
    total = await repo.contar_msgs(desde=desde)
    emergencias = await repo.contar_msgs(visitante=VISITANTE_EMERGENCIA, desde=desde)
    if total - emergencias >= settings.teto_diario_msgs:
        return "global"
    por_visitante = await repo.contar_msgs(visitante=visitante, desde=desde)
    if por_visitante >= settings.limite_msgs_por_visitante:
        return "visitante"
    lim_conversa = _config_int(settings, "limite_msgs_por_conversa", 40)
    if not nova and await _msgs_da_conversa(repo, conversa_id, lim_conversa) >= lim_conversa:
        return "conversa"
    return None


async def _checar_legado() -> bool:
    """Liveness do legado pelo MESMO cliente que a Serena usa (`app.legado_local`: no mesmo
    processo por padrão; HTTP só com LEGADO_URL explícito, ex.: Docker). Só devolve ok/erro."""
    cliente = None
    try:
        from app.legado_local import criar_cliente_legado

        cliente = criar_cliente_legado(timeout=3.0, tentativas=1)
        r = await asyncio.wait_for(cliente._http.get("/status"), timeout=4)
        return r.status_code == 200
    except Exception:  # noqa: BLE001
        log.warning("legado indisponível no health", exc_info=True)
        return False
    finally:
        if cliente is not None:
            with contextlib.suppress(Exception):
                await cliente.aclose()


# ------------------------------------------------------------------ API
@app.get("/api/health")
async def health(settings: SettingsDep) -> dict:
    return {
        "status": "ok",
        "versao": VERSAO,
        "ambiente": settings.ambiente,
        "modo_demo": not settings.anthropic_api_key,
        "storage": settings.storage,
        "legado": "ok" if await _checar_legado() else "erro",
    }


@app.post("/api/chat", response_model=RespostaChat)
async def chat(
    pedido: PedidoChat,
    request: Request,
    settings: SettingsDep,
    servico: ServicoDep,
    repo: RepoDep,
):
    visitante = visitante_da_requisicao(request)
    # Só continua uma conversa cujo id foi emitido para este visitante; qualquer outro id
    # (inventado, de outra pessoa ou de outra rede) começa uma conversa nova.
    if pedido.conversa_id and conversa_do_visitante(pedido.conversa_id, visitante):
        nova, conversa_id = False, pedido.conversa_id
    else:
        nova, conversa_id = True, nova_conversa_id(visitante)

    # SEGURANÇA PRIMEIRO: emergência recebe SEMPRE a orientação (192/188), mesmo em modo
    # demonstração ou com os limites estourados. Há um teto diário PRÓPRIO e alto para o
    # caminho completo (que grava mensagens, eventos e ticket), para que "emergências" não
    # sirvam para encher o banco; acima dele, resposta fixa determinística SEM gravar nada.
    emergencia = detectar_emergencia(pedido.mensagem)
    if emergencia is not None:
        if settings.anthropic_api_key:
            teto = _config_int(settings, "teto_diario_emergencia", 200)
            try:
                n = await repo.contar_msgs(visitante=VISITANTE_EMERGENCIA, desde=_inicio_do_dia())
            except Exception:  # noqa: BLE001
                log.exception("falha ao contar emergências; usando resposta fixa")
                n = teto
            if n < teto:
                try:
                    resposta = await _chamar_servico(
                        servico, conversa_id, pedido.mensagem, VISITANTE_EMERGENCIA
                    )
                    return RespostaChat.de_atendimento(resposta)
                except Exception:  # noqa: BLE001
                    log.exception("falha no atendimento de emergência; usando resposta fixa")
            else:
                log.warning("teto diário de emergência atingido; resposta fixa sem gravar")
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

    try:
        tipo_limite = await _tipo_limite(repo, settings, visitante, conversa_id, nova)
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
    return RespostaChat.de_atendimento(resposta)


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


@app.get("/api/cron/retencao", include_in_schema=False)
async def cron_retencao(request: Request, repo: RepoDep):
    """Retenção LGPD (cofre vencido, mensagens/tickets antigos). Chamado pelo cron da Vercel,
    que envia `Authorization: Bearer <CRON_SECRET>`. Sem CRON_SECRET a rota não existe."""
    segredo = os.getenv("CRON_SECRET", "")
    if not segredo:
        raise HTTPException(404)
    recebido = request.headers.get("authorization", "")
    if not hmac.compare_digest(recebido.encode(), f"Bearer {segredo}".encode()):
        raise HTTPException(401)
    aplicar = getattr(repo, "aplicar_retencao", None)
    if not callable(aplicar):
        raise HTTPException(501, "retenção não implementada neste repositório")
    try:
        removidos = await aplicar()
    except Exception as e:  # noqa: BLE001
        log.exception("falha na retenção")
        raise HTTPException(503, "retenção falhou") from e
    corpo = {"ok": True, "removidos": removidos}
    return JSONResponse(corpo, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ legado (sub-app)
def legado_publico_habilitado(env: dict | None = None) -> bool:
    """O legado simulado NÃO tem autenticação (lê cadastro, cancela consulta de qualquer um).

    Só é exposto em `/legado` com `LEGADO_PUBLICO=true` (dev local, para curiosos) e NUNCA
    em produção na Vercel (`VERCEL_ENV=production`). A Serena usa o legado pelo cliente local,
    no mesmo processo, sem depender desta rota.
    """
    env = os.environ if env is None else env
    if env.get("VERCEL_ENV") == "production":
        return False
    return env.get("LEGADO_PUBLICO", "").strip().lower() in ("1", "true", "sim", "yes")


def montar_legado(alvo: FastAPI, env: dict | None = None) -> bool:
    if not legado_publico_habilitado(env):
        return False
    try:
        from legado_mock.server import app as legado_app

        alvo.mount("/legado", legado_app)
        log.warning("legado simulado exposto em /legado (LEGADO_PUBLICO=true): só para dev")
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("legado não montado: %s", e)
        return False


montar_legado(app)


# ------------------------------------------------------------------ páginas e estáticos
# Na Vercel, `public/` é servido pelo CDN (não usamos app.mount nele, como pede a doc);
# estas rotas atendem o desenvolvimento local e servem de fallback.
@app.get("/", include_in_schema=False)
async def pagina_inicial():
    return FileResponse(PUBLIC / "index.html")


@app.get("/painel", include_in_schema=False)
async def pagina_painel():
    return FileResponse(PUBLIC / "painel.html")


@app.get("/privacidade", include_in_schema=False)
async def pagina_privacidade():
    return FileResponse(PUBLIC / "privacidade.html")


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
