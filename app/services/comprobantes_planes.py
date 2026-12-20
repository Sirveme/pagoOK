"""Boleta o factura de los planes pagados (zWeb-23, punto 4).

Corre DESPUÉS de validar el pago y fuera de esa transacción: si Facturalo
falla, el plan ya está activo y la orden queda "Comprobante pendiente".

Nunca dos comprobantes para la misma orden:
  1. La orden se toma con un UPDATE condicional (un solo proceso a la vez).
  2. Antes de CADA intento se busca el número de orden (PK-1234) en Facturalo.
     Solo se emite si responde 404; con cualquier duda se deja para después.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.api.models_cobro import PAGADA, OrdenPago
from app.services import facturalo
from app.services.cuenta_empresa import TZ_LIMA

logger = logging.getLogger("pagook")

NO_APLICA, PENDIENTE, EMITIENDO, EMITIDO = "no_aplica", "pendiente", "emitiendo", "emitido"
ESPERAS_MIN = (2, 5, 15, 60)            # después, cada 6 horas
ESPERA_LARGA_MIN = 360
MAX_INTENTOS = 10                       # luego espera a «Reintentar» en /admin/cobros
TOMA_VENCE = timedelta(minutes=5)       # un proceso que murió a medias
TOMA_RECIENTE = timedelta(minutes=1)    # tras un corte, Facturalo aún puede estar guardando
SUNAT_FINAL = ("aceptado", "aceptado_con_observaciones", "rechazado", "anulado")
REVISAR_SUNAT_CADA = timedelta(minutes=10)
REVISAR_SUNAT_HASTA = timedelta(days=7)


def referencia(orden: OrdenPago) -> str:
    """El número de orden: único y nunca se reutiliza. No cambiarlo: los
    reintentos dejarían de encontrar lo ya emitido."""
    return orden.codigo


def descripcion(orden: OrdenPago) -> str:
    return f"PagoOK - Plan {orden.plan_nombre} - {orden.dias} días de servicio (orden {orden.codigo})"


def _tomable(ahora: datetime):
    """Pendiente a la que ya le toca, o tomada por un proceso que no terminó."""
    return and_(
        OrdenPago.estado == PAGADA,
        or_(and_(OrdenPago.cpe_estado == PENDIENTE, OrdenPago.cpe_intentos < MAX_INTENTOS,
                 or_(OrdenPago.cpe_proximo_en.is_(None), OrdenPago.cpe_proximo_en <= ahora)),
            and_(OrdenPago.cpe_estado == EMITIENDO, OrdenPago.cpe_tomado_en < ahora - TOMA_VENCE)),
    )


def emitir_pendiente(db: Session, orden_id: int, ahora: datetime | None = None) -> bool:
    """Un intento de emisión. True si la orden quedó con su comprobante."""
    ahora = ahora or datetime.now(timezone.utc)
    tomada = (
        db.query(OrdenPago).filter(OrdenPago.id == orden_id, _tomable(ahora))
        .update({OrdenPago.cpe_estado: EMITIENDO, OrdenPago.cpe_tomado_en: ahora,
                 OrdenPago.cpe_intentos: OrdenPago.cpe_intentos + 1}, synchronize_session=False)
    )
    db.commit()
    orden = db.get(OrdenPago, orden_id, populate_existing=True)
    if tomada != 1:
        return orden is not None and orden.cpe_estado == EMITIDO

    ref, error, comp, cuenta_intento = referencia(orden), None, None, True
    try:
        comp = facturalo.buscar_por_referencia(ref)
        if comp is None:
            comp = facturalo.emitir(
                tipo=orden.cpe_tipo, doc=orden.cpe_doc, nombre=orden.cpe_nombre, direccion=orden.cpe_direccion,
                descripcion=descripcion(orden), total=orden.precio, referencia=ref,
                fecha_lima=ahora.astimezone(TZ_LIMA))
    except facturalo.FacturaloSinConfigurar as exc:
        error, cuenta_intento = str(exc), False     # se arregla con las variables: no gasta intentos
    except facturalo.FacturaloError as exc:
        error = str(exc)
    except Exception as exc:                        # nunca dejar la orden tomada
        logger.exception(f"Comprobante de la orden {orden.codigo}: error inesperado")
        error = f"Error inesperado ({type(exc).__name__})."

    if comp is not None:
        orden.cpe_estado, orden.cpe_error, orden.cpe_proximo_en = EMITIDO, None, None
        orden.cpe_id, orden.cpe_numero = comp["id"][:64], str(comp.get("numero_formato") or "")[:30]
        orden.cpe_emitido_en, orden.cpe_sunat = ahora, str(comp.get("estado") or "")[:40]
        if float(comp.get("igv") or 0) != 0 or abs(float(comp.get("total") or orden.precio) - float(orden.precio)) > 0.005:
            orden.cpe_error = "REVISAR: el comprobante salió con IGV o con otro total."
            logger.error(f"Comprobante {orden.cpe_numero} de la orden {orden.codigo}: IGV o total inesperado")
        if orden.empresa_id is None:                # la empresa se eliminó mientras tanto
            orden.cpe_doc = orden.cpe_nombre = orden.cpe_direccion = None
        db.commit()
        logger.info(f"Comprobante {orden.cpe_numero} emitido para la orden {orden.codigo}")
        return True

    if not cuenta_intento:
        orden.cpe_intentos -= 1
    espera = ESPERAS_MIN[orden.cpe_intentos - 1] if 0 < orden.cpe_intentos <= len(ESPERAS_MIN) else ESPERA_LARGA_MIN
    if not cuenta_intento:
        espera = 15
    orden.cpe_estado, orden.cpe_error = PENDIENTE, error[:300]
    orden.cpe_proximo_en = ahora + timedelta(minutes=espera)
    db.commit()
    logger.warning(f"Comprobante pendiente de la orden {orden.codigo} (intento {orden.cpe_intentos}): {error}")
    return False


def reintentar(db: Session, orden_id: int, ahora: datetime | None = None) -> bool:
    """Botón «Reintentar»: reinicia los intentos y prueba ahora mismo."""
    ahora = ahora or datetime.now(timezone.utc)
    db.query(OrdenPago).filter(OrdenPago.id == orden_id, OrdenPago.cpe_estado == PENDIENTE,
                               or_(OrdenPago.cpe_tomado_en.is_(None), OrdenPago.cpe_tomado_en < ahora - TOMA_RECIENTE)).update(
        {OrdenPago.cpe_intentos: 0, OrdenPago.cpe_proximo_en: None}, synchronize_session=False)
    db.commit()
    return emitir_pendiente(db, orden_id, ahora)


def revisar_sunat(db: Session, orden: OrdenPago, ahora: datetime) -> None:
    """"Emitido" en Facturalo es "encolado": la respuesta de SUNAT llega después."""
    orden.cpe_revisado_en = ahora
    try:
        orden.cpe_sunat = str(facturalo.consultar(orden.cpe_id).get("estado") or "")[:40]
    except facturalo.FacturaloError as exc:
        logger.warning(f"Estado SUNAT de la orden {orden.codigo}: {exc}")
    db.commit()


def ciclo(db: Session, ahora: datetime | None = None, limite: int = 10) -> None:
    ahora = ahora or datetime.now(timezone.utc)
    ids = [i for (i,) in db.query(OrdenPago.id).filter(_tomable(ahora)).order_by(OrdenPago.id).limit(limite)]
    for i in ids:
        emitir_pendiente(db, i, ahora)
    por_revisar = (
        db.query(OrdenPago)
        .filter(OrdenPago.cpe_estado == EMITIDO,
                or_(OrdenPago.cpe_sunat.is_(None), OrdenPago.cpe_sunat.notin_(SUNAT_FINAL)),
                OrdenPago.cpe_emitido_en > ahora - REVISAR_SUNAT_HASTA,
                OrdenPago.cpe_emitido_en < ahora - timedelta(minutes=1),
                or_(OrdenPago.cpe_revisado_en.is_(None), OrdenPago.cpe_revisado_en < ahora - REVISAR_SUNAT_CADA))
        .order_by(OrdenPago.id).limit(limite).all()
    )
    for orden in por_revisar:
        revisar_sunat(db, orden, ahora)
