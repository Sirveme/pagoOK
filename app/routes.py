from fastapi import APIRouter, Depends, Request
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
import logging

from app.admin.db import get_db
from app.config import get_settings
from app.services import cobros

logger = logging.getLogger("pagook")
settings = get_settings()
templates = Jinja2Templates(directory="templates")
templates.env.filters["soles"] = cobros.soles

router = APIRouter()


# Los planes salen de plan_pagook. Si la base no responde, la página principal
# se muestra igual con estos (los de sql/planes_pagook_2026-12.sql).
PLANES_RESPALDO = (
    {"nombre": "Flash", "dias": 7, "precio": 2},
    {"nombre": "OK", "dias": 30, "precio": 5},
    {"nombre": "Sabio", "dias": 365, "precio": 50},
)


def planes_publicos(db: Session) -> list[dict]:
    try:
        return [{"nombre": p.nombre, "dias": p.dias, "precio": p.precio} for p in cobros.planes(db)]
    except SQLAlchemyError as exc:
        logger.warning(f"Página principal: planes de respaldo ({type(exc).__name__})")
        db.rollback()
        return list(PLANES_RESPALDO)


def contexto_base(request: Request) -> dict:
    return {
        "request": request,
        "whatsapp_link": settings.whatsapp_link,
        "whatsapp_mensaje": "Hola, quiero info sobre pagoOK",
        "email_contacto": settings.email_contacto,
        "api_base": settings.api_backend_browser,
    }


@router.get("/", response_class=HTMLResponse)
def landing(request: Request, db: Session = Depends(get_db)):
    contexto = contexto_base(request)
    contexto["planes"] = planes_publicos(db)
    return templates.TemplateResponse("landing.html", contexto)


@router.get("/videos", response_class=HTMLResponse)
async def videos(request: Request):
    return templates.TemplateResponse("videos.html", contexto_base(request))


@router.get("/qr/{codigo}")
async def proxy_qr(codigo: str, request: Request):
    """Proxy al tracking de Gestix."""
    return RedirectResponse(
        url=f"{settings.api_backend_server}/qr/{codigo}",
        status_code=302
    )


@router.get("/caja/{codigo}")
async def caja_vendedor(codigo: str):
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"/static/caja/index.html?codigo={codigo}", status_code=302)


@router.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok", "env": settings.env}