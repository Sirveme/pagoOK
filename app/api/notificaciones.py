"""Endpoints públicos del webhook de notificaciones.

POST /api/v1/notificaciones/inbound   <- celular envía
GET  /api/v1/pagos/buscar              <- PWA Caja consulta
GET  /api/v1/pagos/recientes           <- PWA Caja consulta últimos
POST /api/v1/pagos/{id}/consumir       <- marcar como usado en venta
GET  /api/v1/ping                       <- health check para el celular
"""
from fastapi import APIRouter, Request, Header, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import desc, and_, func
from datetime import datetime, timedelta
from decimal import Decimal
import logging

from app.admin.db import get_db
from app.admin.models import Empresa
from app.api.models_webhook import Dispositivo, NotificacionRaw, PagoDetectado
from app.api.parser import parsear
from app.api.deps_empresa import resolver_dispositivo
from app.services.log_seguro import donde_fallo as _donde_fallo, log_aviso

logger = logging.getLogger("pagook")
router = APIRouter(prefix="/api/v1", tags=["webhook"])

# La hora del celular (`timestamp_celular`) se acepta hasta UMBRAL_CELULAR hacia
# atrás: la app 1.8.4+ recupera los avisos que llegaron con el lector caído, en
# esa misma ventana de 6 h, y manda la hora real del aviso. TOLERANCIA_ADELANTO
# absorbe un reloj de celular algo adelantado (nunca se guarda una hora futura).
UMBRAL_CELULAR = timedelta(hours=6)
TOLERANCIA_ADELANTO = timedelta(minutes=2)

# Pagos de prueba (botón "Simular pago de prueba"): tope por dispositivo y hora.
MAX_PRUEBAS_POR_HORA = 10


def _pruebas_recientes(db: Session, dispositivo_id: int, desde: datetime) -> int:
    """Cuántos pagos de prueba generó este dispositivo desde `desde`."""
    return (
        db.query(func.count(PagoDetectado.id))
        .join(NotificacionRaw, PagoDetectado.notificacion_raw_id == NotificacionRaw.id)
        .filter(
            NotificacionRaw.dispositivo_id == dispositivo_id,
            PagoDetectado.es_prueba == True,  # noqa: E712
            PagoDetectado.recibido_en >= desde,
        )
        .scalar()
    ) or 0


def recibido_en_para(ts_celular_ms, servidor: datetime) -> datetime:
    """Hora que se guarda en `pago_detectado.recibido_en` (UTC naive): la HORA DEL PAGO.

    Usa la hora del CELULAR (`timestamp_celular`, epoch ms) si es válida y razonable:
      - no es futura (se tolera un reloj adelantado hasta TOLERANCIA_ADELANTO; en
        ese caso se guarda la hora del servidor, nunca una posterior), y
      - no es más vieja que UMBRAL_CELULAR (6 h) respecto a la recepción.
    Así un pago recuperado horas después (lector caído) conserva su hora real.
    Con Yape entregando tarde desde su cola, el celular marca la hora de ENTREGA:
    sigue siendo anterior o igual a la del servidor, o sea más cercana al pago.
    Si no cumple, la hora del servidor. La hora de recepción queda siempre en
    `notificacion_raw.timestamp_servidor`.
    """
    if ts_celular_ms:
        try:
            cel = datetime.utcfromtimestamp(float(ts_celular_ms) / 1000)
        except (TypeError, ValueError, OverflowError, OSError):
            cel = None
        if (cel is not None and cel <= servidor + TOLERANCIA_ADELANTO
                and (servidor - cel) < UMBRAL_CELULAR):
            return min(cel, servidor)
    return servidor


# =============================================================
# HEALTH CHECK (para que el celular pruebe conectividad)
# =============================================================

@router.get("/ping")
async def ping():
    return {"status": "ok", "servidor": "pagoOK", "hora": datetime.utcnow().isoformat()}


# =============================================================
# INBOUND (celular -> servidor)
# =============================================================

@router.post("/notificaciones/inbound")
async def inbound(
    request: Request,
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    db: Session = Depends(get_db),
):
    """Recibe una notificación del celular del dueño.

    Headers:
      X-Device-Token: tok_xxx  (identifica el dispositivo y por ende la empresa)

    Body JSON:
      {
        "package": "com.bcp.innovacxion.yapeapp",
        "titulo": "Yape!",
        "texto": "Juan Perez te yapeó S/ 15.00",
        "timestamp_celular": 1731600000000,   // opcional
        "sbn_key": "0|com.xxx|123|null|10001" // opcional, dedup
      }
    """
    # 1) Validar token -> dispositivo -> empresa (nunca desde el cliente).
    #    (Ya no se escribe parte del token en el log.)
    dispositivo = resolver_dispositivo(db, x_device_token)

    from app.api.tokens_legacy import advertir_si_token_legacy
    advertir_si_token_legacy(x_device_token, "notificaciones/inbound", logger)

    # 2) Leer JSON
    try:
        data = await request.json()
    except Exception as e:
        raise HTTPException(400, f"JSON inválido: {e}")

    package = (data.get("package") or "")[:200]
    titulo = data.get("titulo") or ""
    texto = data.get("texto") or ""
    sbn_key = (data.get("sbn_key") or "")[:200] or None
    ts_celular = data.get("timestamp_celular")
    # Contrato del botón "Simular pago de prueba": el único campo que marca el
    # aviso como prueba. Default false -> un aviso real sigue idéntico.
    es_prueba = bool(data.get("es_prueba"))
    if es_prueba:
        usados = _pruebas_recientes(db, dispositivo.id, datetime.utcnow() - timedelta(hours=1))
        if usados >= MAX_PRUEBAS_POR_HORA:
            raise HTTPException(429, f"Límite de pagos de prueba por hora alcanzado ({MAX_PRUEBAS_POR_HORA}).")

    # 3) Dedup por empresa + sbn_key + hora del celular (si la app reintenta y
    #    manda el mismo, no duplicamos; una clave reutilizada por el banco con
    #    otra hora es un aviso NUEVO). Ver app/services/dedup_aviso.py.
    from app.services.dedup_aviso import buscar_aviso_duplicado
    existente = buscar_aviso_duplicado(db, dispositivo, sbn_key, ts_celular, texto, package)
    if existente:
        logger.info(f"Dedup sbn_key={sbn_key}, ya existía como raw_id={existente.id}")
        return {"status": "duplicado", "raw_id": existente.id}

    # 4) Crear raw. `timestamp_servidor` = hora de RECEPCIÓN (la del pago va en
    #    pago_detectado.recibido_en y puede ser anterior si el aviso fue recuperado).
    recibido_servidor = datetime.utcnow()
    raw = NotificacionRaw(
        empresa_id=dispositivo.empresa_id,
        dispositivo_id=dispositivo.id,
        package_app=package,
        titulo=titulo[:1000] if titulo else None,
        texto=texto[:5000] if texto else None,
        sbn_key=sbn_key,
        timestamp_celular=ts_celular,
        timestamp_servidor=recibido_servidor,
    )
    db.add(raw)
    db.flush()
    hora_pago = recibido_en_para(ts_celular, recibido_servidor)

    # 5) Actualizar dispositivo (ping + contador)
    dispositivo.ultimo_ping = recibido_servidor
    dispositivo.total_notificaciones = (dispositivo.total_notificaciones or 0) + 1

    # 6) Parsear
    pago_creado = None
    pago = None
    try:
        parsed = parsear(package, titulo, texto)
        # zWeb-06: si la misma operación ya llegó por CORREO del banco (±3 min,
        # mismo tipo, monto y moneda), la notificación se vincula a ese registro
        # y no se crea otro. `pago` queda en None: sin push ni webhook repetidos.
        previo_correo = None
        if parsed and not es_prueba:
            from app.services.correo_entrante import vincular_notificacion_con_correo
            previo_correo = vincular_notificacion_con_correo(
                db, dispositivo.empresa_id, parsed, hora_pago)
        if parsed and previo_correo is not None:
            previo_correo.notificacion_raw_id = raw.id
            raw.estado_parseo = "parseada"
            raw.metodo_detectado = parsed["metodo"]
            pago_creado = previo_correo.id
            logger.info(f"Notificación vinculada al registro {previo_correo.id} que llegó antes por correo")
        elif parsed:
            # Detección de cuenta propia AL RECIBIR (solo sugerencia; el `tipo`
            # sigue siendo ingreso/egreso hasta que el usuario confirme).
            from app.services.deteccion_interno import es_posible_interno
            titular_parseado = parsed.get("titular") or ""
            try:
                posible_interno = es_posible_interno(
                    dispositivo.empresa_id, titular_parseado, db
                )
            except Exception as exc_det:
                posible_interno = False
                # Solo el tipo de error: el mensaje podría arrastrar el titular.
                logger.warning(f"Falló detección de interno: {type(exc_det).__name__} raw_id={raw.id}")

            pago = PagoDetectado(
                empresa_id=dispositivo.empresa_id,
                notificacion_raw_id=raw.id,
                metodo=parsed["metodo"],
                monto=parsed["monto"],
                moneda=parsed.get("moneda", "PEN"),
                titular=titular_parseado,
                titular_corto=parsed.get("titular_corto") or "",
                codigo_operacion=parsed.get("codigo_operacion"),
                codigo_seguridad=parsed.get("codigo_seguridad"),
                banco=parsed.get("banco"),
                tipo=parsed.get("tipo", "ingreso"),
                posible_interno=posible_interno,
                confirmacion_usuario=None,
                tipo_incierto=bool(parsed.get("tipo_incierto", False)),
                tipo_egreso=parsed.get("tipo_egreso"),
                tarjeta_ultimos4=parsed.get("tarjeta_ultimos4"),
                es_prueba=es_prueba,
                # Hora del pago: la del celular si es razonable; si no, la del servidor.
                recibido_en=hora_pago,
            )
            db.add(pago)
            db.flush()
            raw.estado_parseo = "parseada"
            raw.metodo_detectado = parsed["metodo"]
            pago_creado = pago.id
            # zWeb-12: ningún log lleva título, texto ni titular del aviso.
            logger.info(log_aviso(
                "Aviso parseado" + (" (tipo incierto, guardado como ingreso)" if parsed.get("tipo_incierto") else ""),
                dispositivo, package, raw.estado_parseo, texto, metodo=parsed["metodo"], pago_id=pago.id))
        else:
            raw.estado_parseo = "ignorada"
            logger.debug(log_aviso("Aviso sin match del parser", dispositivo, package, raw.estado_parseo, texto))
    except Exception as e:
        raw.estado_parseo = "fallida"
        raw.error_parseo = str(e)[:500]   # en la BD (se purga a los 90 días), no en el log
        logger.error(log_aviso("Error parseando aviso", dispositivo, package, raw.estado_parseo, texto,
                               error=_donde_fallo(e)))

    # Marca del último pago que el SERVIDOR capturó de este equipo (incidente
    # 06-11): sirve para ver equipos "verdes" que llevan mucho sin capturar.
    # Cuenta tanto un pago nuevo como la vinculación con uno que llegó por correo.
    if pago_creado is not None:
        dispositivo.ultimo_pago_capturado = recibido_servidor

    db.commit()

    # 6b) zWeb-23: ¿es el pago de un plan de PagoOK? Antes de avisar a otros
    #     sistemas, para que quede reclamado. Nunca afecta a la captura.
    if pago is not None:
        try:
            from app.services.cobros import al_llegar_pago
            al_llegar_pago(db, pago)
        except Exception as exc:
            db.rollback()
            logger.error(f"Planes: no se pudo revisar el pago {pago_creado} ({type(exc).__name__})")

    # 7) Enviar Web Push a receptores suscritos (best-effort, post-commit).
    #    Un pago de prueba NUNCA notifica (ni push ni, más abajo, webhook/evento).
    if pago is not None and not pago.es_prueba:
        try:
            from app.api.push_service import enviar_push_a_empresa, formatear_push_pago
            from app.admin.db import VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, VAPID_CLAIM_EMAIL

            slug_empresa = dispositivo.empresa.slug if dispositivo.empresa else ""
            titulo, cuerpo = formatear_push_pago(pago)
            resultado_push = enviar_push_a_empresa(
                db=db,
                empresa_id=pago.empresa_id,
                titulo=titulo,
                cuerpo=cuerpo,
                datos_extra={
                    "pago_id": pago.id,
                    "tipo": getattr(pago, "tipo", "ingreso"),
                    "monto": float(pago.monto) if pago.monto else 0,
                    "metodo": pago.metodo,
                    "titular": pago.titular,
                    "url_destino": f"/{slug_empresa}",
                },
                vapid_public_key=VAPID_PUBLIC_KEY,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_email=VAPID_CLAIM_EMAIL,
            )
            logger.info(f"Push enviado para pago {pago.id}: {resultado_push}")
        except Exception as exc:
            logger.exception(f"Error enviando push para pago {pago_creado}: {exc}")
            # NO relanzar - el pago ya está guardado, el push es best-effort

    # 8) Contrato de eventos: encolar pago.confirmado para los sistemas
    #    suscritos (best-effort; solo inserta en BD, el envío lo hace el worker).
    #    debe_emitir_pago_confirmado ya excluye los pagos de prueba.
    if pago is not None and not pago.es_prueba:
        try:
            from app.services.eventos import emitir_pago_confirmado
            emitir_pago_confirmado(db, pago)
        except Exception as exc:
            db.rollback()
            logger.exception(f"Error encolando pago.confirmado para pago {pago_creado}: {exc}")

    return {
        "status": "ok",
        "raw_id": raw.id,
        "pago_id": pago_creado,
        "estado": raw.estado_parseo,
    }


# =============================================================
# BUSCAR PAGOS (PWA Caja consulta)
# =============================================================

@router.get("/pagos/buscar")
async def buscar_pagos(
    request: Request,
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    monto: float | None = None,
    metodo: str | None = None,
    minutos: int = 30,
    incluir_consumidos: bool = False,
    db: Session = Depends(get_db),
):
    """La PWA Caja llama acá para verificar si llegó un pago.

    Params:
      monto: filtra por monto exacto (opcional)
      metodo: yape | plin | transferencia (opcional)
      minutos: ventana de búsqueda hacia atrás (default 30)
      incluir_consumidos: si false (default), solo pagos no asignados a venta
    """
    dispositivo = resolver_dispositivo(db, x_device_token)

    desde = datetime.utcnow() - timedelta(minutes=minutos)
    q = db.query(PagoDetectado).filter(
        PagoDetectado.empresa_id == dispositivo.empresa_id,
        PagoDetectado.tipo == "ingreso",  # la caja busca pagos recibidos, nunca egresos
        PagoDetectado.es_prueba == False,  # noqa: E712  (un pago de prueba no confirma ventas)
        PagoDetectado.recibido_en >= desde,
    )
    if not incluir_consumidos:
        q = q.filter(PagoDetectado.consumido == False)
    if monto is not None:
        q = q.filter(PagoDetectado.monto == Decimal(str(monto)))
    if metodo:
        q = q.filter(PagoDetectado.metodo == metodo)

    pagos = q.order_by(desc(PagoDetectado.recibido_en)).limit(20).all()

    return {
        "total": len(pagos),
        "pagos": [
            {
                "id": p.id,
                "metodo": p.metodo,
                "monto": float(p.monto),
                "moneda": p.moneda,
                "titular": p.titular,
                "titular_corto": p.titular_corto,
                "codigo_operacion": p.codigo_operacion,
                "banco": p.banco,
                "recibido_en": p.recibido_en.isoformat() if p.recibido_en else None,
                "consumido": p.consumido,
                "hace_segundos": int((datetime.utcnow() - p.recibido_en).total_seconds()) if p.recibido_en else None,
            }
            for p in pagos
        ],
    }


@router.get("/pagos/recientes")
async def pagos_recientes(
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    limit: int = 10,
    db: Session = Depends(get_db),
):
    """Últimos N pagos detectados (consumidos o no)."""
    dispositivo = resolver_dispositivo(db, x_device_token)

    pagos = db.query(PagoDetectado).filter(
        PagoDetectado.empresa_id == dispositivo.empresa_id,
        PagoDetectado.tipo == "ingreso",
        PagoDetectado.es_prueba == False,  # noqa: E712
    ).order_by(desc(PagoDetectado.recibido_en)).limit(min(limit, 50)).all()

    return {
        "pagos": [
            {
                "id": p.id,
                "metodo": p.metodo,
                "monto": float(p.monto),
                "titular_corto": p.titular_corto,
                "codigo_operacion": p.codigo_operacion,
                "recibido_en": p.recibido_en.isoformat() if p.recibido_en else None,
                "consumido": p.consumido,
            }
            for p in pagos
        ],
    }


@router.post("/pagos/{pago_id}/consumir")
async def consumir_pago(
    pago_id: int,
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    db: Session = Depends(get_db),
):
    """Marca un pago como consumido (asignado a una venta)."""
    dispositivo = resolver_dispositivo(db, x_device_token)

    pago = db.query(PagoDetectado).filter(
        PagoDetectado.id == pago_id,
        PagoDetectado.empresa_id == dispositivo.empresa_id,
        PagoDetectado.tipo == "ingreso",
        PagoDetectado.es_prueba == False,  # noqa: E712
    ).first()
    if not pago:
        raise HTTPException(404, "Pago no encontrado")

    pago.consumido = True
    pago.consumido_en = datetime.utcnow()
    db.commit()
    return {"status": "ok", "id": pago.id}
