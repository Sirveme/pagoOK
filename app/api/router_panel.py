"""Panel web multi-empresa: ingreso con OTP por WhatsApp, equipo, dispositivos.

Ingreso:
  POST /panel/login/otp        {celular}           -> misma respuesta exista o no
  POST /panel/login/verificar  {celular, codigo}   -> cookie de sesión (30 días)
  POST /panel/empresa          {empresa_id}        -> cambia de empresa (varias membresías)
  POST /panel/logout

Páginas: /panel (simple: cobrado hoy, estado del celular, últimos pagos, Mi plan),
         /panel/mas (Más opciones), /panel/buscar, /panel/avisos, /panel/login,
         /panel/elegir-empresa, /panel/dispositivos, /panel/equipo,
         /panel/api-keys (solo se enlaza en modo avanzado), /unirse/{token}
         /panel/promocion/{id}/imagen
         /panel/app y /panel/app/... : las mismas páginas para la app Android, sin
         Pagar, «Mi plan», precios ni enlaces a planes (Google Play). Ver
         docs/panel-app-especificacion.md

API del panel (cookie de sesión; permisos por rol en el backend):
  GET    /api/v1/panel/yo
  GET    /api/v1/panel/pagos/hoy                 ver_pagos
  POST   /api/v1/panel/pagos/buscar              buscar_pago (almacén: sin listado)
  POST   /api/v1/panel/pagos/{id}/marcar-usado   marcar_usado
  GET    /api/v1/panel/reportes/movimientos.csv  reportes
  GET    /api/v1/panel/dispositivos              administrar
  POST   /api/v1/panel/dispositivos/codigo       administrar
  POST   /api/v1/panel/dispositivos/{id}/desactivar  administrar (zWeb-21)
  POST   /api/v1/panel/dispositivos/{id}/nombre  {nombre}  administrar (zWeb-23)
  POST   /api/v1/panel/dispositivos/{id}/reemplazado  administrar (zWeb-23)
  POST   /api/v1/panel/avisos  {whatsapp}         administrar (zWeb-21; aceptación zWeb-23)
  POST   /api/v1/panel/avanzado  {activo}         administrar
  POST   /api/v1/panel/invitaciones              administrar
  GET    /api/v1/panel/equipo                    administrar
  DELETE /api/v1/panel/equipo/{usuario_id}       administrar
  GET/POST/DELETE /api/v1/panel/api-keys         administrar
  POST   /api/v1/panel/api-keys/{id}/rotar       administrar

Con la cuenta vencida o suspendida el panel es de SOLO LECTURA (402 en las
acciones que cambian datos; quitar acceso y cerrar sesión siguen permitidos).
"""
from __future__ import annotations

import csv
import io
import logging
import os
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.models import Empresa
from app.api.deps_empresa import (
    PERMISOS, SesionCtx, borrar_cookie, crear_sesion, exigir_cuenta_activa, poner_cookie,
    requiere, revocar_sesiones, sesion_opcional, usuario_y_empresa_desde_sesion,
)
from app.api.models_cuenta import CuentaApi, generar_api_key, hash_api_key, prefijo_visible
from app.api.models_device import DeviceEstadoActual
from app.api.models_mi_plan import Promocion
from app.api.models_multiempresa import (
    ROLES, CodigoVinculacion, Invitacion, Membresia, Usuario,
)
from app.api.models_webhook import Dispositivo, PagoDetectado
from app.services import ayuda, celulares, cuenta_empresa, mi_plan
from app.services.conciliacion import (
    PagoNoEncontrado, PagoYaUsado, consultar_pago, marcar_usado_panel, serializar_pago,
)
from app.services.eventos import TZ_LIMA, a_iso_lima, monto_texto
from app.services import alerta_dispositivos, revision
from app.services.otp import OtpDemasiados, OtpNoDisponible, emitir_otp, obtener_enviador, verificar_otp
from app.services.whatsapp import limpiar_variable
from app.services.secretos import (
    generar_codigo_vinculacion, generar_token, hash_codigo, hash_token,
    normalizar_celular, normalizar_codigo_vinculacion,
)

logger = logging.getLogger("pagook")
router = APIRouter(tags=["panel"])
templates = Jinja2Templates(directory="templates")

VIGENCIA_CODIGO_VINCULACION = timedelta(minutes=10)
VIGENCIA_INVITACION = timedelta(hours=24)
MENSAJE_OTP_ENVIADO = "Si el número está registrado, te enviaremos un código por WhatsApp."
MENSAJE_OTP_INVALIDO = "Código incorrecto o vencido."
MENSAJE_OTP_FALLO_ENVIO = ("No pudimos enviarte el código por WhatsApp. Inténtalo de nuevo en unos "
                           "minutos; si sigue fallando, escríbenos.")

ETIQUETA_ROL = {"dueno": "Dueño", "cajero": "Cajero", "almacen": "Almacén", "contador": "Contador"}


def url_publica() -> str:
    return os.getenv("PAGOOK_URL_PUBLICA", "https://pagook.pro").rstrip("/")


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---- Límite simple por IP para el ingreso (en memoria) ----
_lock_ip = threading.Lock()
_intentos_ip: dict[str, list[float]] = {}
LIMITES_IP = {"otp": (10, 600), "verificar": (20, 600)}


def _ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    return xff.split(",")[0].strip() if xff else (request.client.host if request.client else "?")


def _limitar_ip(request: Request, accion: str) -> None:
    maximo, ventana = LIMITES_IP[accion]
    clave, ahora = f"{accion}:{_ip(request)}", time.time()
    with _lock_ip:
        lista = [t for t in _intentos_ip.get(clave, []) if t > ahora - ventana]
        lista.append(ahora)
        _intentos_ip[clave] = lista
    if len(lista) > maximo:
        raise HTTPException(429, "Demasiados intentos. Espera unos minutos.")


def reiniciar_limites_panel() -> None:
    with _lock_ip:
        _intentos_ip.clear()


def _membresias_activas(db: Session, usuario_id: int) -> list[Membresia]:
    return (
        db.query(Membresia)
        .join(Empresa, Empresa.id == Membresia.empresa_id)
        .filter(Membresia.usuario_id == usuario_id, Membresia.activo == True,  # noqa: E712
                Empresa.archivada_en.is_(None))                                # las archivadas no se ofrecen
        .order_by(Membresia.id)
        .all()
    )


def _empresas_de(db: Session, usuario_id: int) -> list[dict]:
    salida = []
    for m in _membresias_activas(db, usuario_id):
        e = db.get(Empresa, m.empresa_id)
        if e is not None:
            salida.append({"empresa_id": e.id, "nombre": e.nombre_comercial or e.razon_social,
                           "rol": m.rol, "rol_etiqueta": ETIQUETA_ROL.get(m.rol, m.rol)})
    return salida


def _celular_o_400(valor) -> str:
    cel = normalizar_celular(str(valor or ""))
    if cel is None:
        raise HTTPException(400, "Celular inválido. Escríbelo con código de país, ej. +51987654321.")
    return cel


# =============================================================
# INGRESO CON OTP
# =============================================================

@router.post("/panel/login/otp")
def login_otp(request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    _limitar_ip(request, "otp")
    celular = _celular_o_400(payload.get("celular"))

    # Acceso de revisión de Google Play: celular ficticio con código fijo, sin
    # WhatsApp. El código se valida en /verificar. Un solo camino de acceso.
    # `modo` le dice al front que la casilla es alfanumérica y larga (no 6 dígitos).
    if revision.es_celular_revision(celular):
        return {"ok": True, "mensaje": "Ingresa el código de revisión.", "modo": "revision"}

    try:
        enviador = obtener_enviador()  # 503 ANTES de mirar el celular: no revela nada
    except OtpNoDisponible:
        return JSONResponse({"detail": "otp_no_disponible"}, status_code=503)

    usuario = db.query(Usuario).filter(Usuario.celular == celular, Usuario.activo == True).first()  # noqa: E712
    if usuario is not None and _membresias_activas(db, usuario.id):
        try:
            emitir_otp(db, celular, "login", enviador)
        except OtpDemasiados:
            logger.warning("Login OTP: demasiados códigos pedidos para un celular registrado")
        except Exception as exc:  # el envío falló de verdad: avisar claro (1.4)
            logger.error(f"Login OTP: no se pudo enviar ({type(exc).__name__})")
            return JSONResponse({"detail": MENSAJE_OTP_FALLO_ENVIO}, status_code=502)
    # Misma respuesta exista o no el celular.
    return {"ok": True, "mensaje": MENSAJE_OTP_ENVIADO}


@router.post("/panel/login/verificar")
def login_verificar(request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    _limitar_ip(request, "verificar")
    celular = _celular_o_400(payload.get("celular"))
    codigo = str(payload.get("codigo") or "")
    # Acceso de revisión: código fijo (hash) en vez del OTP de WhatsApp. El rol
    # (contador = solo lectura) sale de la membresía sembrada en revision-play.
    # Candado propio por IP (5 fallos/10 min), ya que el código es fijo.
    if revision.es_celular_revision(celular):
        clave_fallos = _ip(request)
        if revision.panel_bloqueado(clave_fallos):
            raise HTTPException(429, "Demasiados intentos. Espera unos minutos.")
        if not revision.codigo_revision_valido(codigo):
            revision.registrar_fallo_panel(clave_fallos)
            raise HTTPException(400, MENSAJE_OTP_INVALIDO)
        revision.limpiar_fallos_panel(clave_fallos)
    elif not verificar_otp(db, celular, codigo, "login"):
        raise HTTPException(400, MENSAJE_OTP_INVALIDO)
    usuario = db.query(Usuario).filter(Usuario.celular == celular, Usuario.activo == True).first()  # noqa: E712
    empresas = _empresas_de(db, usuario.id) if usuario else []
    if not empresas:
        raise HTTPException(400, MENSAJE_OTP_INVALIDO)
    token = crear_sesion(db, usuario.id, empresas[0]["empresa_id"])
    varias = len(empresas) > 1
    resp = JSONResponse({
        "ok": True,
        "empresas": empresas,
        "requiere_elegir": varias,
        "redirigir": "/panel/elegir-empresa" if varias else "/panel",
    })
    poner_cookie(resp, token)
    return resp


@router.post("/panel/empresa")
def cambiar_empresa(
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(usuario_y_empresa_desde_sesion),
    db: Session = Depends(get_db),
):
    try:
        empresa_id = int(payload.get("empresa_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "empresa_id inválido")
    if empresa_id not in {e["empresa_id"] for e in _empresas_de(db, ctx.usuario.id)}:
        raise HTTPException(403, "sin_permiso")
    ctx.sesion.revocada_en = _ahora()
    db.commit()
    resp = JSONResponse({"ok": True, "redirigir": "/panel"})
    poner_cookie(resp, crear_sesion(db, ctx.usuario.id, empresa_id))
    return resp


@router.post("/panel/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is not None:
        ctx.sesion.revocada_en = _ahora()
        db.commit()
    resp = JSONResponse({"ok": True, "redirigir": "/panel/login"})
    borrar_cookie(resp)
    return resp


# =============================================================
# API DEL PANEL
# =============================================================

def es_vista_app(request: Request | None) -> bool:
    """La pidió la app Android. Va en la dirección y no en una cookie: el
    navegador es el mismo, y quien entra a /panel por su cuenta sí ve Pagar."""
    return request is not None and (request.url.path + "/").startswith("/panel/app/")


def enlace_ayuda(usuario: Usuario, empresa: Empresa) -> str:
    return ayuda.enlace(usuario.nombre, empresa.nombre_comercial or empresa.razon_social, empresa.id)


def _yo(ctx: SesionCtx, db: Session, request: Request | None = None) -> dict:
    app = es_vista_app(request)
    dueno = ctx.puede("administrar") and not app          # en la app, nada de planes
    return {
        "app": app, "base": "/panel/app" if app else "/panel",
        "usuario": {"id": ctx.usuario.id, "nombre": ctx.usuario.nombre},
        "empresa": {
            "id": ctx.empresa.id, "slug": ctx.empresa.slug,
            "nombre": ctx.empresa.nombre_comercial or ctx.empresa.razon_social,
            "razon_social": ctx.empresa.razon_social, "id_fiscal": ctx.empresa.id_fiscal,
            "id_fiscal_tipo": ctx.empresa.id_fiscal_tipo or ("RUC" if (ctx.empresa.pais_codigo or "PE") == "PE" else "N.º"),
            "pais": ctx.empresa.pais_codigo,
        },
        "rol": ctx.rol,
        "rol_etiqueta": ETIQUETA_ROL.get(ctx.rol, ctx.rol),
        "permisos": sorted(p for p in PERMISOS if ctx.puede(p)),
        "cuenta": cuenta_empresa.info_cuenta(db, ctx.empresa),
        "usa_planes": dueno and cuenta_empresa.usa_planes(ctx.empresa),
        "puede_pagar": dueno and cuenta_empresa.motivo_sin_pago(ctx.empresa, ctx.estado_cuenta) is None,
        "avanzado": bool(ctx.empresa.panel_avanzado),
        "ayuda": enlace_ayuda(ctx.usuario, ctx.empresa),
        "solo_lectura": ctx.bloqueada,
        "varias_empresas": len(_empresas_de(db, ctx.usuario.id)) > 1,
    }


@router.get("/api/v1/panel/yo")
def api_yo(ctx: SesionCtx = Depends(usuario_y_empresa_desde_sesion), db: Session = Depends(get_db)):
    return _yo(ctx, db)


def _rango_dia_lima(dia: date) -> tuple[datetime, datetime]:
    """Inicio y fin del día en Lima, como UTC naive (así se guarda recibido_en)."""
    inicio = datetime.combine(dia, dtime.min, tzinfo=TZ_LIMA).astimezone(timezone.utc).replace(tzinfo=None)
    return inicio, inicio + timedelta(days=1)


@router.get("/api/v1/panel/pagos/hoy")
def pagos_hoy(ctx: SesionCtx = Depends(requiere("ver_pagos")), db: Session = Depends(get_db)):
    desde, hasta = _rango_dia_lima(datetime.now(TZ_LIMA).date())
    pagos = (
        db.query(PagoDetectado)
        .filter(PagoDetectado.empresa_id == ctx.empresa.id, PagoDetectado.tipo == "ingreso",
                PagoDetectado.tipo_incierto == False,  # noqa: E712
                PagoDetectado.recibido_en >= desde, PagoDetectado.recibido_en < hasta)
        .order_by(PagoDetectado.recibido_en.desc())
        .all()
    )
    # La lista muestra también los pagos de prueba (con etiqueta "PRUEBA"), pero
    # el total e importe del día NO los cuentan (no son ingresos de negocio).
    total = sum((Decimal(str(p.monto)) for p in pagos if not p.es_prueba), Decimal("0"))
    reales = sum(1 for p in pagos if not p.es_prueba)
    de_prueba = sum(1 for p in pagos if p.es_prueba)

    def _fila(p):
        return {**serializar_pago(p), "es_prueba": bool(p.es_prueba)}

    return {"pagos": [_fila(p) for p in pagos], "cantidad": reales,
            "total": monto_texto(total), "de_prueba": de_prueba}


@router.post("/api/v1/panel/pagos/buscar")
def buscar_pago(
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("buscar_pago")),
    db: Session = Depends(get_db),
):
    try:
        monto = Decimal(str(payload.get("monto", "")).strip().replace(",", "."))
        if not monto.is_finite() or monto <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise HTTPException(400, "Monto inválido")
    fecha = payload.get("fecha_hora")
    try:
        cuando = datetime.fromisoformat(str(fecha).replace("Z", "+00:00")) if fecha else datetime.now(TZ_LIMA)
    except ValueError:
        raise HTTPException(400, "Fecha y hora inválidas")
    try:
        ventana = max(1, min(1440, int(payload.get("ventana_minutos") or 30)))
    except (TypeError, ValueError):
        ventana = 30
    r = consultar_pago(
        db, empresa_id=ctx.empresa.id, cuenta_id=None, monto=monto, fecha_hora_declarada=cuando,
        ventana_minutos=ventana,
        nombre_pagador_declarado=payload.get("nombre_pagador_declarado"),
        codigo_operacion=payload.get("codigo_operacion"),
    )
    if not ctx.puede("ver_pagos"):
        # Almacén: solo si existe o no; sin listado, pagadores ni totales.
        return {"existe": r["nivel"] == "alta", "nivel": r["nivel"], "motivo": r["motivo"],
                "accion_sugerida": r["accion_sugerida"], "mensaje": r["mensaje"]}
    return r


@router.post("/api/v1/panel/pagos/{pago_id}/marcar-usado")
def panel_marcar_usado(
    pago_id: int,
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("marcar_usado")),
    db: Session = Depends(get_db),
):
    exigir_cuenta_activa(ctx)
    referencia = str(payload.get("referencia_externa") or "").strip()
    if not referencia:
        raise HTTPException(400, "Indica para qué usas el pago (referencia_externa)")
    try:
        return marcar_usado_panel(db, empresa_id=ctx.empresa.id, usuario_nombre=ctx.usuario.nombre,
                                  pago_id=pago_id, referencia_externa=referencia[:150])
    except PagoNoEncontrado:
        raise HTTPException(404, "Pago no encontrado")
    except PagoYaUsado as exc:
        raise HTTPException(409, str(exc))


@router.get("/api/v1/panel/reportes/movimientos.csv")
def reporte_csv(
    desde: str | None = None, hasta: str | None = None,
    ctx: SesionCtx = Depends(requiere("reportes")),
    db: Session = Depends(get_db),
):
    hoy = datetime.now(TZ_LIMA).date()
    try:
        d = date.fromisoformat(desde) if desde else hoy.replace(day=1)
        h = date.fromisoformat(hasta) if hasta else hoy
    except ValueError:
        raise HTTPException(400, "Fechas inválidas (usa AAAA-MM-DD)")
    ini, _ = _rango_dia_lima(d)
    _, fin = _rango_dia_lima(h)
    filas = (
        db.query(PagoDetectado)
        .filter(PagoDetectado.empresa_id == ctx.empresa.id, PagoDetectado.tipo_incierto == False,  # noqa: E712
                PagoDetectado.es_prueba == False,  # noqa: E712  (exportación de negocio: sin pruebas)
                PagoDetectado.recibido_en >= ini, PagoDetectado.recibido_en < fin)
        .order_by(PagoDetectado.recibido_en)
        .all()
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["fecha_hora", "tipo", "canal", "institucion", "contraparte", "monto", "moneda",
                "codigo_operacion", "cuenta_propia"])
    for p in filas:
        s = serializar_pago(p)
        w.writerow([s["fecha_hora"], p.tipo, s["canal"], s["institucion"], s["contraparte"], s["monto"],
                    s["moneda"], s["codigo_operacion"] or "",
                    "si" if p.confirmacion_usuario == "confirmado_interno" else "no"])
    nombre = f"pagook_{ctx.empresa.slug}_{d.isoformat()}_{h.isoformat()}.csv"
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


# ---- Dispositivos y vinculación (dueño) ----

ETIQUETA_ESTADO = {"verde": "Verde", "amarillo": "Amarillo", "rojo": "Rojo",
                   "inactivo": "Sin uso", "desactivado": "Desactivado", "reemplazado": "Reemplazado"}
MAX_NOMBRE_CELULAR = 30
# Desde aquí (= umbral amarillo del admin) el texto dice "Sin reportar desde…".
UMBRAL_TEXTO_SIN_REPORTE_MIN = 20


def _fila_dispositivo(d: Dispositivo, e: DeviceEstadoActual | None, no_reconocidos: int,
                      ahora: datetime, nuevo: Dispositivo | None = None) -> dict:
    """Estado con la hora del ÚLTIMO REPORTE y los mismos umbrales que
    /admin/dispositivos/estado (verde < 20 min, amarillo 20-45, rojo > 45,
    sin uso > 7 días), más un texto claro ("Sin reportar desde ayer 15:36").
    `nuevo`: el registro que parece ser este mismo teléfono vinculado otra vez."""
    from app.api.router_device import _estado_unico, _minutos_desde
    from app.services.alerta_dispositivos import diagnosticar, hora_relativa

    uh = e.ultimo_heartbeat if e else None
    diag = diagnosticar(ultimo_heartbeat=uh, creado_en=d.creado_en,
                        listener_conectado=e.listener_conectado if e else None,
                        permiso_notificaciones=e.permiso_notificaciones if e else None,
                        sin_escucha_desde=d.sin_escucha_desde, ahora=ahora)
    estado, motivo = _estado_unico(_minutos_desde(uh), e.estado if e else None,
                                   e.listener_conectado if e else None, no_reconocidos,
                                   e.permiso_notificaciones if e else None)
    if not d.activo and d.reemplazado_por is not None:
        estado, motivo = "reemplazado", "Este teléfono se volvió a vincular con otro registro"
    elif not d.activo:
        estado, motivo = "desactivado", "Desactivado: ya no envía pagos"
    elif diag.inactivo:
        estado, motivo = "inactivo", "Más de 7 días sin reportar. Si ya no lo usas, desactívalo."

    if uh is None:
        texto = "Nunca reportó"
    elif diag.causa == "sin_permiso":
        texto = f"Sin permiso de notificaciones desde {hora_relativa(diag.desde, ahora)}"
    elif diag.causa == "lector_desconectado":
        texto = f"No escucha notificaciones desde {hora_relativa(diag.desde, ahora)}"
    elif _minutos_desde(uh) >= UMBRAL_TEXTO_SIN_REPORTE_MIN:
        texto = f"Sin reportar desde {hora_relativa(uh, ahora)}"
    else:
        texto = f"Último reporte: {hora_relativa(uh, ahora)}"
    return {
        "id": d.id, "nombre": d.nombre_visible(e), "alias": d.alias, "equipo": d.nombre,
        "activo": bool(d.activo),
        "reemplazo": {"id": nuevo.id, "nombre": nuevo.nombre_visible(),
                      "vinculado": hora_relativa(nuevo.creado_en, ahora)} if nuevo is not None else None,
        "estado": estado, "estado_texto": ETIQUETA_ESTADO.get(estado, estado),
        "motivo": motivo, "texto": texto,
        "ultimo_heartbeat": a_iso_lima(uh) if uh else None,
        "app_version": (e.app_version if e else None) or d.app_version,
    }


def _filas_dispositivos(db: Session, empresa: Empresa) -> list[dict]:
    from app.api.router_device import _conteo_no_reconocido
    filas = (
        db.query(Dispositivo, DeviceEstadoActual)
        .outerjoin(DeviceEstadoActual, DeviceEstadoActual.dispositivo_id == Dispositivo.id)
        .filter(Dispositivo.empresa_id == empresa.id)
        .order_by(Dispositivo.id.desc())
        .all()
    )
    no_rec = _conteo_no_reconocido(db, [d.id for d, _ in filas if d.activo])
    ahora = _ahora()
    nuevos = celulares.sugerir_reemplazos(filas, ahora)
    return [_fila_dispositivo(d, e, no_rec.get(d.id, 0), ahora, nuevos.get(d.id)) for d, e in filas]


@router.get("/api/v1/panel/dispositivos")
def panel_dispositivos(ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    return {
        "empresa": ctx.empresa.nombre_comercial or ctx.empresa.razon_social,
        **_avisos_wa(ctx.empresa),
        "dispositivos": _filas_dispositivos(db, ctx.empresa),
    }


def _linea_celulares(filas: list[dict]) -> dict | None:
    """Los celulares en una sola línea para el Inicio: si uno falla, ese. Los que
    llevan más de 7 días sin uso no cuentan si hay otro en uso. None: no hay
    ninguno vinculado."""
    activos = [f for f in filas if f["activo"]]
    if not activos:
        return None
    en_uso = [f for f in activos if f["estado"] != "inactivo"] or activos
    for estado in ("rojo", "inactivo", "amarillo"):
        malo = next((f for f in en_uso if f["estado"] == estado), None)
        if malo is not None:
            que = {"rojo": "dejó de escuchar pagos", "inactivo": "no se conecta hace más de 7 días",
                   "amarillo": "necesita revisión"}[estado]
            quien = "Tu celular" if len(en_uso) == 1 else malo["nombre"]
            return {"color": "amarillo" if estado == "amarillo" else "rojo", "texto": f"{quien} {que}",
                    "detalle": malo["texto"]}
    return {"color": "verde", "detalle": None, "texto": "Tu celular está escuchando pagos" if len(en_uso) == 1
            else f"Tus {len(en_uso)} celulares están escuchando pagos"}


def tarjeta_urgente(celus: dict | None, plan: dict | None) -> str | None:
    """La ÚNICA tarjeta Urgente del Inicio (la del único botón amarillo), por
    orden: sin celular vinculado, celular en rojo, plan vencido o con 3 días o
    menos. None: nada urgente."""
    if celus is None:
        return "vincular"
    if celus["color"] == "rojo":
        return "celular"
    if plan and plan["urgente"]:
        return "plan"
    return None


def _avisos_wa(empresa: Empresa) -> dict:
    activos = alerta_dispositivos.avisos_aceptados(empresa)
    return {"avisos_whatsapp": activos,
            "avisos_numero": empresa.avisos_wa_numero if activos else None,
            "avisos_desde": a_iso_lima(empresa.avisos_wa_aceptado_en) if activos else None}


def _celular_de_la_empresa(db: Session, ctx: SesionCtx, dispositivo_id: int) -> Dispositivo:
    d = (db.query(Dispositivo)
         .filter(Dispositivo.id == dispositivo_id, Dispositivo.empresa_id == ctx.empresa.id).first())
    if d is None:
        raise HTTPException(404, "Celular no encontrado")
    return d


@router.post("/api/v1/panel/dispositivos/{dispositivo_id}/nombre")
def panel_nombrar_dispositivo(
    dispositivo_id: int,
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    """Nombre que el dueño le pone al celular (ej. "Caja 1"). Vacío o null lo borra."""
    exigir_cuenta_activa(ctx)
    valor = payload.get("nombre")
    if valor is not None and not isinstance(valor, str):
        raise HTTPException(400, "El nombre debe ser un texto")
    nombre = limpiar_variable(valor) if (valor or "").strip() else None
    if nombre and len(nombre) > MAX_NOMBRE_CELULAR:
        raise HTTPException(400, f"El nombre puede tener hasta {MAX_NOMBRE_CELULAR} caracteres")
    d = _celular_de_la_empresa(db, ctx, dispositivo_id)
    d.alias = nombre
    db.commit()
    return {"ok": True, "id": d.id, "alias": d.alias,
            "nombre": d.nombre_visible(db.get(DeviceEstadoActual, d.id))}


@router.post("/api/v1/panel/dispositivos/{dispositivo_id}/reemplazado")
def panel_marcar_reemplazado(
    dispositivo_id: int,
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    """El dueño confirma la sugerencia: este registro es el mismo teléfono que
    otro más nuevo. Como desactivar, permitido aun con la cuenta vencida."""
    d = _celular_de_la_empresa(db, ctx, dispositivo_id)
    filas = (
        db.query(Dispositivo, DeviceEstadoActual)
        .outerjoin(DeviceEstadoActual, DeviceEstadoActual.dispositivo_id == Dispositivo.id)
        .filter(Dispositivo.empresa_id == ctx.empresa.id, Dispositivo.activo == True)  # noqa: E712
        .all()
    )
    nuevo = celulares.sugerir_reemplazos(filas, _ahora()).get(d.id)
    if nuevo is None:
        raise HTTPException(409, "Este celular ya no figura como repetido. Actualiza la página.")
    celulares.marcar_reemplazado(d, nuevo)
    db.commit()
    logger.info(f"Dispositivo {d.id} reemplazado por {nuevo.id} desde el panel (empresa {ctx.empresa.id}, "
                f"usuario {ctx.usuario.id})")
    return {"ok": True, "id": d.id, "reemplazado_por": nuevo.id}


@router.post("/api/v1/panel/dispositivos/{dispositivo_id}/desactivar")
def panel_desactivar_dispositivo(
    dispositivo_id: int,
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    """Desactiva un celular de la empresa: su token deja de servir y no envía
    más pagos. Permitido aun con la cuenta vencida (es una medida de
    seguridad). Para volver, se vincula de nuevo con el flujo normal."""
    d = _celular_de_la_empresa(db, ctx, dispositivo_id)
    if d.activo:
        d.activo = False
        d.alerta_caida_en = None
        db.commit()
        logger.info(f"Dispositivo {d.id} desactivado desde el panel (empresa {ctx.empresa.id}, "
                    f"usuario {ctx.usuario.id})")
    return {"ok": True, "id": d.id, "activo": False}


@router.post("/api/v1/panel/avisos")
def panel_avisos(
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    """Casilla «Avisarme por WhatsApp si un celular deja de escuchar pagos» y
    botones de la tarjeta del Inicio. true = acepta (queda la fecha y el número
    de quien acepta, que es a donde se envía); false = baja o «Ahora no».
    Permitido aun con la cuenta vencida."""
    if not isinstance(payload.get("whatsapp"), bool):
        raise HTTPException(400, "Falta 'whatsapp' (true o false)")
    alerta_dispositivos.registrar_respuesta(ctx.empresa, payload["whatsapp"], ctx.usuario.celular, "panel")
    db.commit()
    logger.info(f"Avisos por WhatsApp {'aceptados' if payload['whatsapp'] else 'rechazados o dados de baja'} "
                f"(empresa {ctx.empresa.id}, usuario {ctx.usuario.id})")
    return {"ok": True, **_avisos_wa(ctx.empresa)}


@router.post("/api/v1/panel/avanzado")
def panel_avanzado(
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    if not isinstance(payload.get("activo"), bool):
        raise HTTPException(400, "Falta 'activo' (true o false)")
    ctx.empresa.panel_avanzado = payload["activo"]
    db.commit()
    return {"ok": True, "activo": payload["activo"]}


@router.post("/api/v1/panel/dispositivos/codigo")
def panel_codigo_vinculacion(ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    exigir_cuenta_activa(ctx)
    codigo = generar_codigo_vinculacion()
    expira = _ahora() + VIGENCIA_CODIGO_VINCULACION
    db.add(CodigoVinculacion(
        empresa_id=ctx.empresa.id, creado_por=ctx.usuario.id, expira_en=expira,
        codigo_hash=hash_codigo(normalizar_codigo_vinculacion(codigo), "vinculacion"),
    ))
    db.commit()
    return {"codigo": codigo, "url_qr": f"pagook://vincular?c={codigo}",
            "expira_en": a_iso_lima(expira), "vigencia_minutos": 10}


# ---- Equipo e invitaciones (dueño) ----

@router.post("/api/v1/panel/invitaciones")
def panel_invitar(
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    exigir_cuenta_activa(ctx)
    rol = str(payload.get("rol") or "").strip().lower()
    if rol not in ROLES:
        raise HTTPException(400, f"Rol inválido. Usa uno de: {', '.join(ROLES)}")
    token = generar_token()
    expira = _ahora() + VIGENCIA_INVITACION
    db.add(Invitacion(empresa_id=ctx.empresa.id, token_hash=hash_token(token), rol=rol,
                      creado_por=ctx.usuario.id, expira_en=expira))
    db.commit()
    return {"url": f"{url_publica()}/unirse/{token}", "rol": rol, "expira_en": a_iso_lima(expira)}


@router.get("/api/v1/panel/equipo")
def panel_equipo(ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    filas = (
        db.query(Membresia, Usuario)
        .join(Usuario, Usuario.id == Membresia.usuario_id)
        .filter(Membresia.empresa_id == ctx.empresa.id, Membresia.activo == True)  # noqa: E712
        .order_by(Membresia.id)
        .all()
    )
    return {"miembros": [{
        "usuario_id": u.id, "nombre": u.nombre, "celular": u.celular, "rol": m.rol,
        "rol_etiqueta": ETIQUETA_ROL.get(m.rol, m.rol), "es_yo": u.id == ctx.usuario.id,
    } for m, u in filas]}


@router.delete("/api/v1/panel/equipo/{usuario_id}")
def panel_quitar_acceso(
    usuario_id: int,
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    # Permitido aun con la cuenta vencida: quitar acceso es una medida de seguridad.
    if usuario_id == ctx.usuario.id:
        raise HTTPException(400, "No puedes quitarte el acceso a ti mismo.")
    m = (
        db.query(Membresia)
        .filter(Membresia.usuario_id == usuario_id, Membresia.empresa_id == ctx.empresa.id,
                Membresia.activo == True)  # noqa: E712
        .first()
    )
    if m is None:
        raise HTTPException(404, "Miembro no encontrado")
    m.activo = False
    m.revocado_en = _ahora()
    db.commit()
    sesiones = revocar_sesiones(db, usuario_id, ctx.empresa.id)
    return {"ok": True, "sesiones_cerradas": sesiones}


# ---- API keys de la empresa (dueño) ----

@router.get("/api/v1/panel/api-keys")
def panel_api_keys(ctx: SesionCtx = Depends(requiere("administrar")), db: Session = Depends(get_db)):
    cuentas = db.query(CuentaApi).filter(CuentaApi.empresa_id == ctx.empresa.id).order_by(CuentaApi.id).all()
    return {"api_keys": [{"id": c.id, "nombre": c.nombre, "prefijo": c.prefijo, "activa": bool(c.activa)}
                         for c in cuentas]}


@router.post("/api/v1/panel/api-keys")
def panel_crear_api_key(
    payload: dict = Body(...),
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    exigir_cuenta_activa(ctx)
    nombre = str(payload.get("nombre") or "").strip()[:150]
    if not nombre:
        raise HTTPException(400, "Ponle un nombre (ej. el sistema que la usará)")
    clave = generar_api_key()
    c = CuentaApi(empresa_id=ctx.empresa.id, nombre=nombre, api_key_hash=hash_api_key(clave),
                  prefijo=prefijo_visible(clave), activa=True)
    db.add(c)
    db.commit()
    return {"id": c.id, "nombre": c.nombre, "api_key": clave,
            "aviso": "Guárdala ahora: no se volverá a mostrar."}


@router.post("/api/v1/panel/api-keys/{cuenta_id}/rotar")
def panel_rotar_api_key(
    cuenta_id: int,
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    """Regenera la clave de una cuenta API existente (misma cuenta, clave nueva).
    La anterior deja de servir al instante; la nueva se muestra una sola vez.
    El filtro por empresa_id impide tocar las claves de otra empresa."""
    exigir_cuenta_activa(ctx)
    c = db.query(CuentaApi).filter(CuentaApi.id == cuenta_id, CuentaApi.empresa_id == ctx.empresa.id).first()
    if c is None:
        raise HTTPException(404, "API key no encontrada")
    clave = generar_api_key()
    c.api_key_hash = hash_api_key(clave)
    c.prefijo = prefijo_visible(clave)
    c.activa = True
    db.commit()
    return {"id": c.id, "nombre": c.nombre, "api_key": clave,
            "aviso": "Guárdala ahora: no se volverá a mostrar."}


@router.delete("/api/v1/panel/api-keys/{cuenta_id}")
def panel_desactivar_api_key(
    cuenta_id: int,
    ctx: SesionCtx = Depends(requiere("administrar")),
    db: Session = Depends(get_db),
):
    c = db.query(CuentaApi).filter(CuentaApi.id == cuenta_id, CuentaApi.empresa_id == ctx.empresa.id).first()
    if c is None:
        raise HTTPException(404, "API key no encontrada")
    c.activa = False
    db.commit()
    return {"ok": True}


# =============================================================
# UNIRSE CON UNA INVITACIÓN
# =============================================================

def _invitacion_vigente(db: Session, token: str) -> Invitacion | None:
    inv = db.query(Invitacion).filter(Invitacion.token_hash == hash_token(token or "")).first()
    if inv is None or inv.usado_en is not None or _aware(inv.expira_en) < _ahora():
        return None
    return inv


@router.post("/unirse/{token}/otp")
def unirse_otp(token: str, request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    _limitar_ip(request, "otp")
    if _invitacion_vigente(db, token) is None:
        raise HTTPException(400, "La invitación no es válida o ya venció. Pide una nueva.")
    if not str(payload.get("nombre") or "").strip():
        raise HTTPException(400, "Escribe tu nombre")
    celular = _celular_o_400(payload.get("celular"))
    try:
        emitir_otp(db, celular, "invitacion")
    except OtpNoDisponible:
        return JSONResponse({"detail": "otp_no_disponible"}, status_code=503)
    except OtpDemasiados:
        raise HTTPException(429, "Ya pediste varios códigos. Espera unos minutos.")
    except RuntimeError:
        raise HTTPException(502, "No pudimos enviar el código por WhatsApp. Inténtalo de nuevo.")
    return {"ok": True, "mensaje": "Te enviamos un código por WhatsApp."}


@router.post("/unirse/{token}/verificar")
def unirse_verificar(token: str, request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    _limitar_ip(request, "verificar")
    nombre = str(payload.get("nombre") or "").strip()[:150]
    celular = _celular_o_400(payload.get("celular"))
    inv = _invitacion_vigente(db, token)
    if inv is None:
        raise HTTPException(400, "La invitación no es válida o ya venció. Pide una nueva.")
    if not verificar_otp(db, celular, str(payload.get("codigo") or ""), "invitacion"):
        raise HTTPException(400, MENSAJE_OTP_INVALIDO)

    usuario = db.query(Usuario).filter(Usuario.celular == celular).first()
    if usuario is None:
        if not nombre:
            raise HTTPException(400, "Escribe tu nombre")
        usuario = Usuario(nombre=nombre, celular=celular, activo=True)
        db.add(usuario)
        db.flush()
    # Un solo uso, atómico: dos personas con el mismo enlace -> solo una entra.
    res = db.execute(
        update(Invitacion)
        .where(Invitacion.id == inv.id, Invitacion.usado_en.is_(None))
        .values(usado_en=_ahora(), usuario_id=usuario.id)
    )
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(400, "La invitación ya fue usada.")
    memb = (
        db.query(Membresia)
        .filter(Membresia.usuario_id == usuario.id, Membresia.empresa_id == inv.empresa_id)
        .first()
    )
    if memb is None:
        db.add(Membresia(usuario_id=usuario.id, empresa_id=inv.empresa_id, rol=inv.rol, activo=True))
    else:  # vuelve a la empresa (p. ej. tras quitarle el acceso) con el rol nuevo
        memb.rol, memb.activo, memb.revocado_en = inv.rol, True, None
    db.commit()
    resp = JSONResponse({"ok": True, "rol": inv.rol, "redirigir": "/panel"})
    poner_cookie(resp, crear_sesion(db, usuario.id, inv.empresa_id))
    return resp


# =============================================================
# PÁGINAS HTML
# =============================================================

def _pagina(request: Request, plantilla: str, ctx: SesionCtx | None, db: Session, **extra):
    datos = {"request": request, "yo": _yo(ctx, db, request) if ctx else None, **extra}
    return templates.TemplateResponse(f"panel/{plantilla}", datos)


@router.get("/panel/login", response_class=HTMLResponse)
def pagina_login(request: Request, db: Session = Depends(get_db)):
    if sesion_opcional(request, db) is not None:
        app = request.query_params.get("siguiente", "").startswith("/panel/app")
        return RedirectResponse("/panel/app" if app else "/panel", status_code=303)
    return _pagina(request, "login.html", None, db)


def _a_login(request: Request) -> RedirectResponse:
    """Al ingresar vuelve a la misma página (y la app, a su vista)."""
    ruta = request.url.path
    return RedirectResponse("/panel/login" + ("" if ruta == "/panel" else f"?siguiente={ruta}"), status_code=303)


def _al_inicio(request: Request) -> RedirectResponse:
    return RedirectResponse("/panel/app" if es_vista_app(request) else "/panel", status_code=303)


@router.get("/panel", response_class=HTMLResponse)
@router.get("/panel/app", response_class=HTMLResponse)
def pagina_inicio(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    if not ctx.puede("administrar"):
        return _pagina(request, "inicio.html", ctx, db, urgente=None)
    plan = None if es_vista_app(request) else mi_plan.tarjeta(db, ctx.empresa)
    celus = _linea_celulares(_filas_dispositivos(db, ctx.empresa))
    return _pagina(request, "inicio.html", ctx, db, plan=plan, celulares=celus,
                   tarjeta_avisos=alerta_dispositivos.mostrar_tarjeta(ctx.empresa),
                   urgente=tarjeta_urgente(celus, plan))


@router.get("/panel/mas", response_class=HTMLResponse)
@router.get("/panel/app/mas", response_class=HTMLResponse)
def pagina_mas(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    return _pagina(request, "mas.html", ctx, db)


@router.get("/panel/buscar", response_class=HTMLResponse)
@router.get("/panel/app/buscar", response_class=HTMLResponse)
def pagina_buscar(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    return _pagina(request, "buscar.html", ctx, db)


@router.get("/panel/avisos", response_class=HTMLResponse)
@router.get("/panel/app/avisos", response_class=HTMLResponse)
def pagina_avisos(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    if not ctx.puede("administrar"):
        return _al_inicio(request)
    return _pagina(request, "avisos.html", ctx, db, celular=_avisos_wa(ctx.empresa))


@router.get("/panel/promocion/{promocion_id}/imagen")
def imagen_promocion(promocion_id: int, request: Request, db: Session = Depends(get_db)):
    """Con cualquier sesión del panel, o la de superadmin (para verla en /admin)."""
    if sesion_opcional(request, db) is None and not superadmin.sesion_valida(request):
        raise HTTPException(401, "sesion_requerida")
    p = db.get(Promocion, promocion_id)
    if p is None or not p.imagen_tipo:
        raise HTTPException(404, "Sin imagen")
    return Response(p.imagen, media_type=p.imagen_tipo,
                    headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


@router.get("/panel/elegir-empresa", response_class=HTMLResponse)
@router.get("/panel/app/elegir-empresa", response_class=HTMLResponse)
def pagina_elegir(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    empresas = _empresas_de(db, ctx.usuario.id)
    # zWeb-14: con una sola empresa no hay nada que elegir: directo al Inicio.
    if len(empresas) <= 1:
        return _al_inicio(request)
    return _pagina(request, "elegir_empresa.html", ctx, db, empresas=empresas)


@router.get("/panel/dispositivos", response_class=HTMLResponse)
@router.get("/panel/app/dispositivos", response_class=HTMLResponse)
def pagina_dispositivos(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    if not ctx.puede("administrar"):
        return _al_inicio(request)
    return _pagina(request, "dispositivos.html", ctx, db)


@router.get("/panel/equipo", response_class=HTMLResponse)
@router.get("/panel/app/equipo", response_class=HTMLResponse)
def pagina_equipo(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    if not ctx.puede("administrar"):
        return _al_inicio(request)
    return _pagina(request, "equipo.html", ctx, db, roles=[(r, ETIQUETA_ROL[r]) for r in ROLES])


@router.get("/panel/api-keys", response_class=HTMLResponse)
def pagina_api_keys(request: Request, db: Session = Depends(get_db)):
    ctx = sesion_opcional(request, db)
    if ctx is None:
        return _a_login(request)
    if not ctx.puede("administrar"):
        return _al_inicio(request)
    return _pagina(request, "api_keys.html", ctx, db)


@router.get("/unirse/{token}", response_class=HTMLResponse)
def pagina_unirse(token: str, request: Request, db: Session = Depends(get_db)):
    inv = _invitacion_vigente(db, token)
    empresa = db.get(Empresa, inv.empresa_id) if inv else None
    return _pagina(
        request, "unirse.html", None, db, token=token, valida=inv is not None,
        empresa_nombre=(empresa.nombre_comercial or empresa.razon_social) if empresa else None,
        rol_etiqueta=ETIQUETA_ROL.get(inv.rol, inv.rol) if inv else None,
    )
