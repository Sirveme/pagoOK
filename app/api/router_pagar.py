"""Pago de los planes de PagoOK desde la web (zWeb-23).

Páginas (nunca dentro de la app Android: Google Play no permite cobrar así):
  GET /pagar                          elegir plan y comprobante   (dueño con sesión)
  GET /pagar/{codigo}                 una orden. Sin sesión: solo estado y a dónde pagar
  GET /pagar/{codigo}/estado          fragmento htmx, cada 5 s (204 si no cambió nada)
  GET /pagar/{codigo}/comprobante.pdf boleta o factura            (dueño de esa empresa)
  GET /panel/comprobantes             Mis comprobantes            (dueño)

API (sesión del panel, permiso administrar):
  POST /api/v1/pagar/orden                      {plan, titular, cpe_tipo, cpe_doc, cpe_nombre, cpe_direccion}
  POST /api/v1/pagar/orden/{codigo}/codigo      {codigo}  código de seguridad de Yape
  POST /api/v1/pagar/orden/{codigo}/revision    «Ya pagué, revisen mi pago»
  POST /api/v1/pagar/orden/{codigo}/reintentar  «Volver a intentar»
  POST /api/v1/pagar/orden/{codigo}/cancelar
  GET  /api/v1/pagar/ruc/{ruc}                  razón social y dirección (nuestra API)

La empresa sale SIEMPRE de la sesión. La orden de otra empresa responde 404 en
la API. La lógica está en app/services/cobros.py.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.admin.db import get_db
from app.api.deps_empresa import SesionCtx, requiere, sesion_opcional
from app.api.models_cobro import ABIERTAS, ESPERANDO, PAGADA, POR_CONFIRMAR, OrdenPago
from app.services import cobros, comprobantes_planes, cuenta_empresa, facturalo, ruc_club, vitrina_pagar

router = APIRouter(tags=["pagar"])
templates = Jinja2Templates(directory="templates")
templates.env.filters["soles"] = cobros.soles
templates.env.filters["fecha_lima"] = cuenta_empresa.fecha_lima

MAX_RUC_HORA = 20
_consultas_ruc: dict[int, list[float]] = {}
_lock_ruc = threading.Lock()
SIN_CACHE = {"Cache-Control": "no-store"}


def reiniciar_limite_ruc() -> None:
    with _lock_ruc:
        _consultas_ruc.clear()


def _orden_por_codigo(db: Session, codigo: str) -> OrdenPago | None:
    codigo = (codigo or "").strip().upper()
    if not re.fullmatch(r"PK-[0-9]{4,6}", codigo):
        return None
    return db.query(OrdenPago).filter(OrdenPago.codigo == codigo).first()


def _es_de(ctx: SesionCtx | None, orden: OrdenPago) -> bool:
    return ctx is not None and ctx.puede("administrar") and orden.empresa_id == ctx.empresa.id


def _orden_propia(db: Session, codigo: str, ctx: SesionCtx) -> OrdenPago:
    orden = _orden_por_codigo(db, codigo)
    if orden is None or not _es_de(ctx, orden):
        raise HTTPException(404, "No encontramos esa orden.")
    return orden


def _datos_estado(db: Session, orden: OrdenPago, propia: bool) -> dict:
    """Lo que muestra el fragmento. `clave` cambia solo si cambia lo que se ve:
    así el refresco no borra lo que el cliente está escribiendo."""
    sin_encontrar = (orden.estado == ESPERANDO and datetime.now(timezone.utc)
                     >= cuenta_empresa._aware(orden.busqueda_desde) + cobros.VENTANA)
    cpe_listo = orden.cpe_estado == comprobantes_planes.EMITIDO
    # La respuesta de SUNAT llega unos minutos después de la boleta.
    sunat_espera = cpe_listo and orden.cpe_sunat not in comprobantes_planes.SUNAT_FINAL
    validado = vitrina_pagar.datos_validado(db, orden) if propia and orden.estado == PAGADA else None
    return {
        "orden": orden, "propia": propia, "sin_encontrar": sin_encontrar,
        "abierta": orden.estado in ABIERTAS, "por_confirmar": orden.estado == POR_CONFIRMAR,
        "pagada": orden.estado == PAGADA, "cpe_listo": cpe_listo,
        "cpe_espera": orden.estado == PAGADA and orden.cpe_estado in ("pendiente", "emitiendo"),
        "quedan_codigos": orden.intentos_codigo < cobros.MAX_INTENTOS_CODIGO,
        "cobro": cobros.datos_cobro(), "sunat_espera": sunat_espera, "validado": validado,
        "clave": f"{orden.estado}-{int(sin_encontrar)}-{int(cpe_listo)}-{int(bool(orden.revision_pedida_en))}"
                 f"-{orden.intentos_codigo}" + (f"-{orden.cpe_sunat}" if cpe_listo else ""),
    }


def _aviso(request: Request, mensaje: str, status_code: int = 200) -> HTMLResponse:
    return templates.TemplateResponse("pagar/aviso.html", {"request": request, "mensaje": mensaje},
                                      status_code=status_code, headers=SIN_CACHE)


# =============================================================
# PÁGINAS
# =============================================================

@router.get("/pagar", response_class=HTMLResponse)
def pagina_pagar(request: Request, cambiar: int = 0, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return RedirectResponse("/panel/login?siguiente=/pagar", status_code=303)
    if not cuenta_empresa.usa_planes(ctx.empresa):
        return RedirectResponse("/panel", status_code=303)     # cortesía y cuentas sin vencimiento
    if not ctx.puede("administrar"):
        return _aviso(request, "Solo el dueño de la cuenta puede elegir el plan.")
    impedimento = cuenta_empresa.motivo_sin_pago(ctx.empresa, ctx.estado_cuenta)
    if impedimento:
        return _aviso(request, impedimento)
    if not cobros.datos_cobro()["medios"]:
        return _aviso(request, "El pago en línea todavía no está disponible. Escríbenos y te ayudamos.")

    abierta = cobros.orden_abierta(db, ctx.empresa.id)
    if abierta is not None and (abierta.estado == POR_CONFIRMAR or not cambiar):
        return RedirectResponse(f"/pagar/{abierta.codigo}", status_code=303)
    ultima = (db.query(OrdenPago).filter(OrdenPago.empresa_id == ctx.empresa.id)
              .order_by(OrdenPago.id.desc()).first())
    con_cpe = (db.query(OrdenPago).filter(OrdenPago.empresa_id == ctx.empresa.id, OrdenPago.cpe_doc.isnot(None))
               .order_by(OrdenPago.id.desc()).first())
    previo = {
        "titular": (ultima.titular if ultima else None) or "",
        "tipo": con_cpe.cpe_tipo if con_cpe else "boleta",
        "doc": con_cpe.cpe_doc if con_cpe else "",
        "nombre": con_cpe.cpe_nombre if con_cpe else "",
        "direccion": (con_cpe.cpe_direccion if con_cpe else None) or "",
    }
    planes = vitrina_pagar.tarjetas(cobros.planes(db))
    codigos = [p["codigo"] for p in planes]
    cuenta = cuenta_empresa.info_cuenta(db, ctx.empresa)
    return templates.TemplateResponse("pagar/elegir.html", {
        "request": request, "planes": planes, "previo": previo,
        "plan_elegido": vitrina_pagar.PLAN_DESTACADO if vitrina_pagar.PLAN_DESTACADO in codigos
        else (codigos[0] if codigos else ""),
        "le_quedan_dias": bool(cuenta.get("activa_hasta") or cuenta["dias_restantes"]),
        "escenas": vitrina_pagar.escenas(), "testimonio": vitrina_pagar.testimonio(),
        "negocios": vitrina_pagar.prueba_social(db), "insignia": vitrina_pagar.insignia(db),
    }, headers=SIN_CACHE)


@router.get("/pagar/{codigo}", response_class=HTMLResponse)
def pagina_orden(codigo: str, request: Request, db: Session = Depends(get_db)):
    orden = _orden_por_codigo(db, codigo)
    if orden is None:
        return _aviso(request, "No encontramos esa orden. Revisa el código.", 404)
    propia = _es_de(sesion_opcional(request, db), orden)
    if propia:
        orden = cobros.evaluar(db, orden.id)
    return templates.TemplateResponse("pagar/orden.html", {"request": request, **_datos_estado(db, orden, propia)},
                                      headers=SIN_CACHE)


@router.get("/pagar/{codigo}/estado", response_class=HTMLResponse)
def fragmento_estado(codigo: str, request: Request, visto: str = "", db: Session = Depends(get_db)):
    orden = _orden_por_codigo(db, codigo)
    if orden is None:
        raise HTTPException(404, "No encontramos esa orden.")
    propia = _es_de(sesion_opcional(request, db), orden)
    if propia:      # sin sesión solo se lee: la búsqueda la hace el hilo de fondo
        orden = cobros.evaluar(db, orden.id)
    datos = _datos_estado(db, orden, propia)
    if visto == datos["clave"]:
        return Response(status_code=204, headers=SIN_CACHE)
    return templates.TemplateResponse("pagar/_estado.html", {"request": request, **datos}, headers=SIN_CACHE)


def respuesta_pdf(request: Request, orden: OrdenPago) -> Response:
    if orden.cpe_estado != comprobantes_planes.EMITIDO or not orden.cpe_id:
        return _aviso(request, "Tu comprobante todavía se está generando. Vuelve en unos minutos.")
    try:
        contenido = facturalo.pdf(orden.cpe_id)
    except facturalo.FacturaloError:
        return _aviso(request, "No pudimos descargar el comprobante ahora. Inténtalo en unos minutos.", 502)
    nombre = re.sub(r"[^A-Za-z0-9-]", "", orden.cpe_numero or orden.codigo)
    return Response(contenido, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nombre}.pdf"', **SIN_CACHE})


@router.get("/pagar/{codigo}/comprobante.pdf")
def descargar_comprobante(codigo: str, request: Request, ctx: SesionCtx = Depends(requiere("administrar")),
                          db: Session = Depends(get_db)):
    return respuesta_pdf(request, _orden_propia(db, codigo, ctx))


@router.get("/panel/comprobantes", response_class=HTMLResponse)
def pagina_comprobantes(request: Request, db: Session = Depends(get_db)):
    from app.api.router_panel import _pagina
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return RedirectResponse("/panel/login?siguiente=/panel/comprobantes", status_code=303)
    if not ctx.puede("administrar"):
        return RedirectResponse("/panel", status_code=303)
    ordenes = (db.query(OrdenPago).filter(OrdenPago.empresa_id == ctx.empresa.id, OrdenPago.estado == PAGADA)
               .order_by(OrdenPago.id.desc()).all())
    return _pagina(request, "comprobantes.html", ctx, db, compras=[{
        "codigo": o.codigo, "plan": o.plan_nombre, "dias": o.dias, "monto": cobros.soles(o.precio),
        "fecha": cuenta_empresa.fecha_lima(o.pagada_en), "tipo": o.cpe_tipo, "numero": o.cpe_numero,
        "listo": o.cpe_estado == comprobantes_planes.EMITIDO,
    } for o in ordenes])


# =============================================================
# API
# =============================================================

def _intentar(accion, *args, **kw) -> OrdenPago:
    try:
        return accion(*args, **kw)
    except cobros.CobroError as exc:
        raise HTTPException(409, str(exc))


@router.post("/api/v1/pagar/orden")
def crear(payload: dict = Body(...), ctx: SesionCtx = Depends(requiere("administrar")),
          db: Session = Depends(get_db)):
    orden = _intentar(
        cobros.crear_orden, db, ctx.empresa, ctx.usuario.id, plan_codigo=payload.get("plan"),
        titular=payload.get("titular"), cpe_tipo=payload.get("cpe_tipo"), cpe_doc=payload.get("cpe_doc"),
        cpe_nombre=payload.get("cpe_nombre"), cpe_direccion=payload.get("cpe_direccion"))
    return {"ok": True, "codigo": orden.codigo, "estado": orden.estado, "redirigir": f"/pagar/{orden.codigo}"}


@router.post("/api/v1/pagar/orden/{codigo}/codigo")
def ingresar_codigo(codigo: str, payload: dict = Body(...), ctx: SesionCtx = Depends(requiere("administrar")),
                    db: Session = Depends(get_db)):
    orden = _intentar(cobros.guardar_codigo, db, _orden_propia(db, codigo, ctx).id, payload.get("codigo"))
    return {"ok": True, "estado": orden.estado}


@router.post("/api/v1/pagar/orden/{codigo}/revision")
def revision(codigo: str, ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    return {"ok": True, "estado": cobros.pedir_revision(db, _orden_propia(db, codigo, ctx).id).estado}


@router.post("/api/v1/pagar/orden/{codigo}/reintentar")
def reintentar(codigo: str, ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    return {"ok": True, "estado": cobros.volver_a_buscar(db, _orden_propia(db, codigo, ctx).id).estado}


@router.post("/api/v1/pagar/orden/{codigo}/cancelar")
def cancelar(codigo: str, ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    return {"ok": True, "estado": cobros.cancelar(db, _orden_propia(db, codigo, ctx).id).estado}


@router.get("/api/v1/pagar/ruc/{ruc}")
def consultar_ruc(ruc: str, ctx: SesionCtx = Depends(requiere("administrar"))):
    if not ruc_club.ruc_valido(ruc):
        raise HTTPException(400, "Ese RUC no es válido. Revisa los 11 números.")
    ahora = time.time()
    with _lock_ruc:
        lista = [t for t in _consultas_ruc.get(ctx.empresa.id, []) if t > ahora - 3600]
        if len(lista) >= MAX_RUC_HORA:
            raise HTTPException(429, "Demasiadas consultas. Escribe los datos a mano.")
        _consultas_ruc[ctx.empresa.id] = [*lista, ahora]
    return ruc_club.consultar(ruc)
