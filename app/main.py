from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse, HTMLResponse
from fastapi.requests import Request
from fastapi.templating import Jinja2Templates
from contextlib import asynccontextmanager
from pathlib import Path
import logging

from app.config import get_settings
from app.routes import router as public_router
from app.admin import router as admin_router
from app.admin.deps import NoAutenticado
from app.api import webhook_router, admin_dispositivos_router, api_v1_publica_router
from app.api.router_demo import router as router_demo
from app.api.router_push import router as router_push
from app.api.router_internos import router as router_internos
from app.api.router_device import router as router_device
from app.api.router_testers import router as router_testers
from app.api.router_webhook_ejemplo import router as router_webhook_ejemplo
from app.api.publica_v1_consulta import router as router_consulta_pagos
from app.api.router_vinculacion import router as router_vinculacion
from app.api.router_acceso_app import router as router_acceso_app
from app.api.router_registros_admin import router as router_registros_admin
from app.api.router_embudo_admin import router as router_embudo_admin
from app.api.router_uso_testers import router as router_uso_testers
from app.api.router_avisos_admin import router as router_avisos_admin
from app.api.router_interpretar import router as router_interpretar
from app.api.router_panel import router as router_panel
from app.api.router_pagar import router as router_pagar
from app.api.router_cobros_admin import router as router_cobros_admin
from app.api.router_cuentas_admin import router as router_cuentas_admin
from app.api.router_privacidad import router as router_privacidad
from app.api.router_terminos import router as router_terminos
from app.api.router_correo import router as router_correo
from app.api.router_propuestas import router as router_propuestas
from app.middleware.security import SecurityScanBlockMiddleware

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("pagook")

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"pagoOK arrancando en modo {settings.env}")
    logger.info(f"Backend Gestix: {settings.gestix_api_url}")
    if settings.database_url:
        logger.info(f"BD pagoOK conectada")
    else:
        logger.warning("DATABASE_URL no configurado")
    # Thread de consolidación horaria de estado de dispositivos (best-effort).
    try:
        from app.services.consolidacion_heartbeat import iniciar_consolidacion_background
        iniciar_consolidacion_background()
    except Exception as exc:
        logger.warning(f"No se pudo iniciar la consolidación de heartbeats: {exc}")
    # Worker de webhooks salientes (contrato de eventos v1).
    try:
        from app.services.eventos import iniciar_worker_eventos
        iniciar_worker_eventos()
    except Exception as exc:
        logger.warning(f"No se pudo iniciar el worker de webhooks: {exc}")
    # Aviso al dueño si su celular deja de conectarse (best-effort; dormido sin WhatsApp).
    try:
        from app.services.alerta_dispositivos import iniciar_alertas_background
        iniciar_alertas_background()
    except Exception as exc:
        logger.warning(f"No se pudo iniciar las alertas de dispositivos: {exc}")
    # Planes: busca los pagos de las órdenes y emite sus comprobantes (zWeb-23).
    try:
        from app.services.cobros import iniciar_cobros_background
        iniciar_cobros_background()
    except Exception as exc:
        logger.warning(f"No se pudo iniciar el hilo de cobros: {exc}")
    yield
    logger.info("pagoOK apagando")


app = FastAPI(
    title="pagoOK",
    description="Validacion de pagos Yape y Plin en tiempo real",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs" if settings.debug else None,
    redoc_url=None,
)

# Middleware de seguridad: DEBE ir ANTES de cualquier otro middleware para
# cortar los escaneos de rutas maliciosas (backups, wp-admin, .env, dumps...)
# como el punto más externo de la cadena.
app.add_middleware(SecurityScanBlockMiddleware)

app.mount("/static", StaticFiles(directory="static"), name="static")


@app.exception_handler(NoAutenticado)
async def no_autenticado_handler(request: Request, exc: NoAutenticado):
    return RedirectResponse(url="/admin/login", status_code=303)


@app.get("/robots.txt", include_in_schema=False)
async def robots():
    return FileResponse("static/robots.txt", media_type="text/plain")


@app.get("/llms.txt", include_in_schema=False)
async def llms_txt():
    return FileResponse("static/llms.txt", media_type="text/plain")


@app.get("/sitemap.xml", include_in_schema=False)
async def sitemap():
    return FileResponse("static/sitemap.xml", media_type="application/xml")


@app.get("/sw.js", include_in_schema=False)
def serve_service_worker():
    """Sirve el Service Worker desde la raíz con scope amplio."""
    return FileResponse(
        Path("static/js/sw.js"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


app.include_router(public_router)
app.include_router(admin_router)
app.include_router(admin_dispositivos_router)
app.include_router(webhook_router)

# Heartbeat de dispositivos + dashboard admin de estado.
# Después de notificaciones y antes del catch-all /{slug} de router_demo.
app.include_router(router_device)
app.include_router(router_testers)   # zWeb-12: /admin/testers-metricas (solo lectura)

# API publica v1 (consumidores externos del ecosistema, ej. alerta.pe).
# Auth por X-API-Key. Rutas /api/v1/pagos y /api/v1/pagos/{id}/reclamar:
# multi-segmento, NO colisionan con el catch-all /{slug} de router_demo ni
# con los /api/v1/pagos/{buscar,recientes,{id}/consumir} del webhook (X-Device-Token).
app.include_router(api_v1_publica_router)

# API publica v1 — consulta de pagos (pull) + marcar-usado. Auth X-API-Key.
# POST /api/v1/pagos/consultar y /api/v1/pagos/{id}/marcar-usado: no chocan con
# /pagos/{id}/reclamar ni con /pagos/{buscar,recientes,{id}/consumir}.
app.include_router(router_consulta_pagos)

# Receptor de EJEMPLO del contrato de eventos (webhooks salientes firmados).
# Ruta multi-segmento /api/v1/webhooks/receptor-ejemplo: no choca con /{slug}.
app.include_router(router_webhook_ejemplo)

# Multi-empresa (zWeb-04): vinculación por código, catálogo de bancos,
# ampliación de prueba y panel con sesión (/panel, /unirse/{token}).
# ANTES de router_push / router_internos / router_demo: "/panel" y "/unirse"
# los capturaría el comodín /{slug}.
app.include_router(router_vinculacion)
# zWeb-14: entrar con el número desde la app + autorregistro, y /admin/registros.
app.include_router(router_acceso_app)
app.include_router(router_registros_admin)
# zWeb-18: /admin/embudo y /admin/marcas (solo superadmin, solo lectura).
app.include_router(router_embudo_admin)
# zWeb-19: /admin/testers-uso (calificación por uso, solo superadmin).
app.include_router(router_uso_testers)
# zWeb-21: /admin/avisos (avisos por WhatsApp de celular sin escuchar, solo superadmin).
app.include_router(router_avisos_admin)
# zWeb-22: /api/v1/app/interpretar (preguntas con IA) y /admin/consultas-ia.
app.include_router(router_interpretar)
app.include_router(router_panel)
# zWeb-23: /pagar, /panel/comprobantes y /admin/cobros, también antes de /{slug}.
app.include_router(router_pagar)
app.include_router(router_cobros_admin)
# /admin/cuentas (cobro por contrato, panel avanzado) y /admin/promociones.
app.include_router(router_cuentas_admin)
# /privacidad, /privacidad.txt, /eliminar-cuenta, /panel/eliminar, /admin/eliminaciones
# (también ANTES del comodín /{slug}).
app.include_router(router_privacidad)
# /terminos, /terminos.txt (Condiciones del Servicio), también antes de /{slug}.
app.include_router(router_terminos)
# Canal de correo bancario + /admin/bancos (zWeb-06), también antes de /{slug}.
app.include_router(router_correo)
# Propuestas comerciales /propuestas/{codigo} + /admin/propuestas (zWeb-07).
app.include_router(router_propuestas)

# router_push y router_internos ANTES de router_demo: sus rutas /{slug}/...
# (receptores, ingresos, egresos, config) deben resolverse antes que el
# catch-all /{slug} de router_demo.
app.include_router(router_push)
app.include_router(router_internos)
app.include_router(router_demo)
