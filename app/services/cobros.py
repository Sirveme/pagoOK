"""Órdenes de pago de los planes de PagoOK (zWeb-23).

El cliente paga con Yape o Plin al número de PERU SISTEMAS; el celular vinculado
a la empresa de cobro (PAGOOK_EMPRESA_COBRO_ID, 1 por defecto) captura el aviso
y aquí se busca el pago de cada orden.

Reglas:
  - Solo pagos de la empresa de cobro, posteriores a la orden, del MISMO monto
    exacto y que nadie haya reclamado (Club, alerta.pe, panel, otra orden).
  - Automático solo si es único: por el código de seguridad de Yape, o por
    monto + nombre del titular + 10 minutos. Con dos posibles, o un pago sin
    nombre, la orden queda "Por confirmar": no se adivina.
  - Reclamar el pago, sumar los días y marcar la orden pagada van en UNA
    transacción. El comprobante va después (comprobantes_planes.py).

Orden de los bloqueos, siempre el mismo: orden → empresa → pago.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.admin.models import Empresa
from app.api.models_cobro import (
    ABIERTAS, CANCELADA, ESPERANDO, PAGADA, POR_CONFIRMAR, RECHAZADA, VENCIDA, OrdenPago, PlanPagook,
)
from app.api.models_pago_uso import PagoUso
from app.api.models_webhook import PagoDetectado
from app.services import comprobantes_planes, cuenta_empresa, ruc_club
from app.services.conciliacion import _tokens, reclamar_fila
from app.services.cuenta_empresa import _aware

logger = logging.getLogger("pagook")

PRODUCTO = "PagoOK (planes)"
VENTANA = timedelta(minutes=10)
VIGENCIA = timedelta(hours=24)
MAX_ORDENES_DIA = 10
MAX_INTENTOS_CODIGO = 5
BOLETA, FACTURA, NINGUNO = "boleta", "factura", "ninguno"


class CobroError(Exception):
    """Motivo legible para el cliente."""


# =============================================================
# Configuración
# =============================================================

def empresa_cobro_id() -> int:
    try:
        return int(os.getenv("PAGOOK_EMPRESA_COBRO_ID", "").strip() or 1)
    except ValueError:
        return 1


def datos_cobro() -> dict:
    """Números a los que se paga. Sin valor por defecto: un número equivocado
    mandaría el dinero a otra persona."""
    medios = []
    for nombre, variable, qr in (("Yape", "PAGOOK_COBRO_YAPE", "qr-yape.png"),
                                 ("Plin", "PAGOOK_COBRO_PLIN", "qr-plin.png")):
        numero = re.sub(r"\D", "", os.getenv(variable, ""))
        if numero:
            medios.append({"nombre": nombre, "numero": numero,
                           "numero_texto": " ".join(re.findall(r"\d{1,3}", numero)),
                           "qr": f"/static/pagar/{qr}" if Path("static/pagar", qr).is_file() else None})
    return {"medios": medios, "titular": os.getenv("PAGOOK_COBRO_TITULAR", "").strip()}


def planes(db: Session) -> list[PlanPagook]:
    return db.query(PlanPagook).filter(PlanPagook.activo == True).order_by(PlanPagook.orden).all()  # noqa: E712


def soles(valor) -> str:
    """5.00 -> 'S/ 5'; 5.50 -> 'S/ 5.50'."""
    texto = f"{valor:.2f}"
    return "S/ " + (texto[:-3] if texto.endswith(".00") else texto)


# =============================================================
# Coincidencia del nombre
# =============================================================

def _palabra_calza(capturada: str, declarada: str) -> str | None:
    """Las billeteras cortan o abrevian ("Juan Per*", "Juan P."); lo que escribe
    el cliente no. Por eso el prefijo solo se acepta del lado capturado."""
    if capturada == declarada or (len(capturada) >= 3 and declarada.startswith(capturada)):
        return "completa"
    return "inicial" if len(capturada) == 1 and declarada.startswith(capturada) else None


def titular_coincide(capturado: str | None, declarado: str | None) -> bool | None:
    """True: al menos 2 palabras iguales y ninguna que contradiga (sin tildes,
    mayúsculas ni orden). False: es otra persona. None: el aviso no trae nombre
    o no alcanza para decidir."""
    cap, dec = _tokens(capturado), _tokens(declarado)
    if not cap or not dec:
        return None
    libres, completas, calzan = list(dec), 0, 0
    for c in sorted(cap, key=len, reverse=True):
        opciones = {d: _palabra_calza(c, d) for d in libres}
        elegida = next((d for d, r in opciones.items() if d == c), None) or next(
            (d for d, r in opciones.items() if r), None)
        if elegida is None:
            continue
        libres.remove(elegida)
        calzan += 1
        completas += opciones[elegida] == "completa"
    if calzan < min(len(cap), len(dec)):
        return False
    return True if completas >= 2 else None


# =============================================================
# Búsqueda del pago
# =============================================================

def _naive(dt: datetime) -> datetime:
    """recibido_en se guarda en UTC sin zona."""
    return _aware(dt).astimezone(timezone.utc).replace(tzinfo=None)


def pagos_libres(db: Session, precio, desde: datetime) -> list[PagoDetectado]:
    """Pagos de la empresa de cobro, de ese monto exacto, que nadie usó."""
    return (
        db.query(PagoDetectado)
        .outerjoin(PagoUso, PagoUso.pago_id == PagoDetectado.id)
        .filter(
            PagoDetectado.empresa_id == empresa_cobro_id(),
            PagoDetectado.tipo == "ingreso",
            PagoDetectado.tipo_incierto == False,  # noqa: E712
            PagoDetectado.es_prueba == False,  # noqa: E712
            PagoDetectado.monto == precio,
            or_(PagoDetectado.moneda.is_(None), PagoDetectado.moneda == "PEN"),
            or_(PagoDetectado.confirmacion_usuario.is_(None),
                PagoDetectado.confirmacion_usuario != "confirmado_interno"),
            or_(PagoDetectado.consumido.is_(None), PagoDetectado.consumido == False),  # noqa: E712
            PagoDetectado.reclamado_por.is_(None),
            PagoDetectado.reclamo_producto.is_(None),
            PagoUso.id.is_(None),
            PagoDetectado.recibido_en >= _naive(desde),
        )
        .order_by(PagoDetectado.recibido_en)
        .all()
    )


def _codigo_calza(pago: PagoDetectado, codigo: str) -> bool:
    if pago.metodo != "yape":
        return False
    return codigo == pago.codigo_seguridad or (pago.codigo_operacion or "").strip()[-3:] == codigo


def _en_ventana(orden: OrdenPago, pago: PagoDetectado) -> bool:
    """Desde que se creó la orden hasta 10 minutos después ("Volver a intentar"
    da otros 10). Cuenta la hora del pago, no la de llegada: si el celular de
    cobro estuvo sin señal, el pago se reconoce igual cuando llega."""
    return _aware(orden.creada_en) <= _aware(pago.recibido_en) <= _aware(orden.busqueda_desde) + VENTANA


def _otra_orden_calza(db: Session, orden: OrdenPago, pago: PagoDetectado) -> bool:
    """Otra orden abierta, del mismo monto, que también reconocería este pago."""
    otras = db.query(OrdenPago).filter(OrdenPago.id != orden.id, OrdenPago.estado.in_(ABIERTAS),
                                       OrdenPago.precio == orden.precio).all()
    return any(_en_ventana(o, pago) and titular_coincide(pago.titular, o.titular) for o in otras)


def decidir(db: Session, orden: OrdenPago) -> tuple[PagoDetectado | None, str | None]:
    """(pago, "codigo"|"nombre") si es único; (None, motivo) si hay que
    confirmarlo a mano; (None, None) si todavía no hay nada."""
    libres = pagos_libres(db, orden.precio, orden.creada_en)
    codigo = orden.codigo_seguridad
    if codigo:
        calzan = [p for p in libres if _codigo_calza(p, codigo)]
        if len(calzan) == 1:
            return calzan[0], "codigo"
        if calzan:
            return None, "Más de un pago con ese monto y ese código."
        # Un Yape que trae OTRO código no es el suyo.
        libres = [p for p in libres if not (p.metodo == "yape" and (p.codigo_seguridad or p.codigo_operacion))]

    cerca = [p for p in libres if p.metodo in ("yape", "plin") and _en_ventana(orden, p)]
    evaluados = [(p, titular_coincide(p.titular, orden.titular)) for p in cerca]
    calzan = [p for p, r in evaluados if r]
    if len(calzan) > 1:
        return None, "Más de un pago con ese monto y ese nombre."
    if calzan:
        if _otra_orden_calza(db, orden, calzan[0]):
            return None, "Otra orden con el mismo monto y nombre también espera este pago."
        return calzan[0], "nombre"
    if any(r is None for _, r in evaluados):
        return None, "Llegó un pago de ese monto sin el nombre completo del pagador."
    return None, None


# =============================================================
# Validación (una sola transacción)
# =============================================================

def _bloquear(db: Session, orden_id: int) -> OrdenPago | None:
    return (db.query(OrdenPago).filter(OrdenPago.id == orden_id)
            .populate_existing().with_for_update().first())


def _validar(db: Session, orden: OrdenPago, pago: PagoDetectado, via: str, ahora: datetime) -> bool:
    """Reclama el pago, suma los días y cierra la orden. Con la orden ya
    bloqueada. False si otro producto reclamó el pago antes. Hace commit."""
    empresa = (db.query(Empresa).filter(Empresa.id == orden.empresa_id)
               .populate_existing().with_for_update().first())
    if empresa is None:
        raise CobroError("La empresa de esta orden ya no existe.")
    impedimento = cuenta_empresa.motivo_sin_pago(empresa)
    if impedimento:
        # P. ej. pasó a cortesía o la activaron a mano: sumar días le pondría fecha de fin.
        raise CobroError(f"No se puede sumar el plan: {impedimento}")
    if pago.empresa_id != empresa_cobro_id() or pago.monto != orden.precio:
        raise CobroError("El pago no es de ese monto o no llegó a la cuenta de cobro.")

    orden_id, pago_id = orden.id, pago.id
    if not reclamar_fila(db, pago_id, pago.empresa_id, PRODUCTO, orden.codigo):
        db.rollback()
        return False
    db.add(PagoUso(pago_id=pago_id, empresa_id=pago.empresa_id, cuenta_api_id=None,
                   sistema_que_uso=PRODUCTO, referencia_externa=orden.codigo))
    orden.plan_hasta = cuenta_empresa.sumar_plan(empresa, orden.plan_codigo, orden.dias, ahora)
    orden.estado, orden.pago_id, orden.pagada_en, orden.validada_por = PAGADA, pago_id, ahora, via
    orden.motivo = None
    if orden.cpe_tipo != NINGUNO:
        orden.cpe_estado, orden.cpe_proximo_en = comprobantes_planes.PENDIENTE, ahora
    try:
        db.commit()
    except IntegrityError:                      # UNIQUE(pago_id): alguien lo usó antes
        db.rollback()
        return False
    logger.info(f"Orden {orden.codigo} pagada: pago {pago_id}, vía {via}, id {orden_id}")
    despertar()
    return True


def evaluar(db: Session, orden_id: int, ahora: datetime | None = None) -> OrdenPago | None:
    """Busca el pago de una orden abierta y la deja en el estado que toca."""
    ahora = ahora or datetime.now(timezone.utc)
    orden = _bloquear(db, orden_id)
    if orden is None or orden.estado not in ABIERTAS or orden.empresa_id is None:
        db.commit()                             # suelta el bloqueo
        return orden
    pago, detalle = decidir(db, orden)
    if pago is not None:
        try:
            if _validar(db, orden, pago, detalle, ahora):
                return orden
            detalle = None                      # lo reclamaron en este instante: sigue esperando
        except CobroError as exc:
            detalle = str(exc)
        orden = _bloquear(db, orden_id)
        if orden is None or orden.estado not in ABIERTAS:
            db.commit()
            return orden
    if detalle:
        orden.estado = POR_CONFIRMAR
        if orden.motivo != detalle:
            orden.motivo = detalle[:300]
    elif orden.estado == ESPERANDO and _aware(orden.vence_en) <= ahora:
        orden.estado = VENCIDA
    db.commit()
    return orden


def al_llegar_pago(db: Session, pago: PagoDetectado) -> None:
    """La captura acaba de guardar un pago: ¿es de alguna orden?"""
    if pago.empresa_id != empresa_cobro_id() or pago.tipo != "ingreso" or pago.es_prueba:
        return
    ids = [i for (i,) in db.query(OrdenPago.id).filter(
        OrdenPago.estado.in_(ABIERTAS), OrdenPago.precio == pago.monto).order_by(OrdenPago.id)]
    for i in ids:
        evaluar(db, i)


# =============================================================
# Crear la orden y acciones del cliente
# =============================================================

def _limpio(valor, maximo: int) -> str:
    return re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(valor or ""))).strip()[:maximo]


def _dos_palabras(texto: str) -> bool:
    return len([p for p in _tokens(texto) if len(p) >= 2 and not p.isdigit()]) >= 2


def validar_comprobante(plan: PlanPagook, tipo, doc, nombre, direccion) -> dict:
    tipo = str(tipo or "").strip().lower()
    doc, nombre, direccion = re.sub(r"\s", "", str(doc or "")), _limpio(nombre, 200), _limpio(direccion, 200)
    if tipo == NINGUNO:
        if plan.exige_comprobante:
            raise CobroError("Este plan siempre lleva comprobante. Elige boleta o factura.")
        return {"cpe_tipo": NINGUNO, "cpe_doc": None, "cpe_nombre": None, "cpe_direccion": None}
    if tipo == BOLETA:
        if not (len(doc) == 8 and doc.isascii() and doc.isdigit()):
            raise CobroError("El DNI tiene 8 números. Revísalo.")
        if not _dos_palabras(nombre):
            raise CobroError("Escribe los nombres y apellidos completos para la boleta.")
        return {"cpe_tipo": BOLETA, "cpe_doc": doc, "cpe_nombre": nombre, "cpe_direccion": None}
    if tipo == FACTURA:
        if not ruc_club.ruc_valido(doc):
            raise CobroError("Ese RUC no es válido. Revisa los 11 números.")
        dato = ruc_club.consultar(doc)
        if dato["estado"] == "no_figura":
            raise CobroError("Ese RUC no figura en el padrón de SUNAT. Revísalo.")
        if dato["estado"] == "ok":
            nombre, direccion = dato["razon_social"], dato["direccion"] or direccion
        if len(nombre) < 3:
            raise CobroError("Escribe la razón social para la factura.")
        return {"cpe_tipo": FACTURA, "cpe_doc": doc, "cpe_nombre": nombre, "cpe_direccion": direccion or None}
    raise CobroError("Elige boleta o factura.")


def _codigo_nuevo(db: Session) -> str:
    for intento in range(60):
        n = 1000 + secrets.randbelow(9000) if intento < 30 else 10000 + secrets.randbelow(90000)
        codigo = f"PK-{n}"
        if db.query(OrdenPago.id).filter(OrdenPago.codigo == codigo).first() is None:
            return codigo
    raise CobroError("No pudimos crear tu orden. Inténtalo de nuevo.")


def orden_abierta(db: Session, empresa_id: int) -> OrdenPago | None:
    return (db.query(OrdenPago).filter(OrdenPago.empresa_id == empresa_id, OrdenPago.estado.in_(ABIERTAS))
            .order_by(OrdenPago.id.desc()).first())


def crear_orden(db: Session, empresa: Empresa, usuario_id: int, *, plan_codigo, titular, cpe_tipo,
                cpe_doc=None, cpe_nombre=None, cpe_direccion=None, ahora: datetime | None = None) -> OrdenPago:
    """Orden nueva, o la que la empresa ya tiene abierta si corresponde:
    - por confirmar: esa (primero se resuelve);
    - esperando el mismo plan y precio: esa misma, con los datos corregidos, para
      no perder un pago que ya se hizo con ella."""
    ahora = ahora or datetime.now(timezone.utc)
    impedimento = cuenta_empresa.motivo_sin_pago(empresa, cuenta_empresa.refrescar_estado(db, empresa, ahora))
    if impedimento:
        raise CobroError(impedimento)
    if not datos_cobro()["medios"]:
        raise CobroError("El pago en línea todavía no está disponible. Escríbenos y te ayudamos.")
    plan = db.get(PlanPagook, str(plan_codigo or ""))
    if plan is None or not plan.activo:
        raise CobroError("Elige un plan.")
    titular = _limpio(titular, 120)
    if not _dos_palabras(titular):
        raise CobroError("Escribe el nombre y apellido del titular del Yape o Plin con que vas a pagar.")
    datos = validar_comprobante(plan, cpe_tipo, cpe_doc, cpe_nombre, cpe_direccion)   # puede consultar el RUC

    previa = orden_abierta(db, empresa.id)
    if previa is not None:
        previa = evaluar(db, previa.id, ahora)
        if previa.estado in (PAGADA, POR_CONFIRMAR):
            return previa

    if previa is not None:
        previa = _bloquear(db, previa.id)
    db.query(Empresa.id).filter(Empresa.id == empresa.id).with_for_update().first()   # una a la vez por empresa
    abierta = orden_abierta(db, empresa.id)
    if abierta is not None and (previa is None or abierta.id != previa.id):
        db.commit()                             # otra pestaña la creó recién
        return abierta
    if previa is not None and previa.estado in (PAGADA, POR_CONFIRMAR):
        db.commit()
        return previa
    if previa is not None and previa.estado == ESPERANDO:
        if previa.plan_codigo == plan.codigo and previa.precio == plan.precio:
            previa.titular, previa.busqueda_desde = titular, ahora
            for campo, valor in datos.items():
                setattr(previa, campo, valor)
            db.commit()
            return previa
        previa.estado = CANCELADA
    if db.query(OrdenPago.id).filter(OrdenPago.empresa_id == empresa.id,
                                     OrdenPago.creada_en > ahora - VIGENCIA).count() >= MAX_ORDENES_DIA:
        db.rollback()
        raise CobroError("Creaste muchas órdenes hoy. Escríbenos y te ayudamos.")
    orden = OrdenPago(
        codigo=_codigo_nuevo(db), empresa_id=empresa.id, usuario_id=usuario_id, plan_codigo=plan.codigo,
        plan_nombre=plan.nombre, precio=plan.precio, dias=plan.dias, estado=ESPERANDO, titular=titular,
        creada_en=ahora, busqueda_desde=ahora, vence_en=ahora + VIGENCIA, **datos,
    )
    db.add(orden)
    try:
        db.commit()
    except IntegrityError:                      # el mismo código en el mismo instante
        db.rollback()
        raise CobroError("No pudimos crear tu orden. Inténtalo de nuevo.")
    return orden


def guardar_codigo(db: Session, orden_id: int, codigo, ahora: datetime | None = None) -> OrdenPago:
    codigo = str(codigo or "").strip()
    if not re.fullmatch(r"[0-9]{3}", codigo):
        raise CobroError("El código de seguridad tiene 3 números.")
    orden = _bloquear(db, orden_id)
    if orden is None or orden.estado not in ABIERTAS:
        db.commit()
        return orden
    if orden.codigo_seguridad != codigo:
        if orden.intentos_codigo >= MAX_INTENTOS_CODIGO:
            db.commit()
            raise CobroError("Ya probaste varios códigos. Toca «Ya pagué, revisen mi pago» y lo vemos nosotros.")
        orden.codigo_seguridad = codigo
        orden.intentos_codigo += 1
    db.commit()
    return evaluar(db, orden_id, ahora)


def pedir_revision(db: Session, orden_id: int, ahora: datetime | None = None) -> OrdenPago:
    """«Ya pagué, revisen mi pago». También rescata una orden vencida."""
    ahora = ahora or datetime.now(timezone.utc)
    orden = evaluar(db, orden_id, ahora)
    if orden is None or orden.estado not in (*ABIERTAS, VENCIDA):
        return orden
    orden = _bloquear(db, orden_id)
    if orden.estado in (*ABIERTAS, VENCIDA) and orden.revision_pedida_en is None:
        orden.estado, orden.revision_pedida_en = POR_CONFIRMAR, ahora
        orden.motivo = orden.motivo or "El cliente dice que ya pagó."
        logger.info(f"Orden {orden.codigo}: el cliente pide revisar su pago")
    db.commit()
    return orden


def volver_a_buscar(db: Session, orden_id: int, ahora: datetime | None = None) -> OrdenPago:
    ahora = ahora or datetime.now(timezone.utc)
    orden = _bloquear(db, orden_id)
    if orden is not None and orden.estado in ABIERTAS:
        orden.busqueda_desde = ahora
    db.commit()
    return evaluar(db, orden_id, ahora)


def cancelar(db: Session, orden_id: int) -> OrdenPago:
    """«No pagué, cancelar esta orden»."""
    orden = evaluar(db, orden_id)
    if orden is not None and orden.estado in ABIERTAS:
        orden = _bloquear(db, orden_id)
        if orden.estado in ABIERTAS:
            orden.estado = CANCELADA
        db.commit()
    return orden


# =============================================================
# Superadmin
# =============================================================

def candidatos_admin(db: Session, orden: OrdenPago, ahora: datetime) -> list[PagoDetectado]:
    """Mismo monto, sin reclamar, de las últimas 24 h (o desde la orden, si es más antigua)."""
    return pagos_libres(db, orden.precio, min(ahora - timedelta(hours=24), _aware(orden.creada_en)))


def confirmar_admin(db: Session, orden_id: int, pago_id: int, ahora: datetime | None = None) -> OrdenPago:
    """«Es este pago»: el mismo camino que la validación automática."""
    ahora = ahora or datetime.now(timezone.utc)
    orden = _bloquear(db, orden_id)
    if orden is None or orden.estado not in ABIERTAS:
        db.commit()
        raise CobroError("La orden ya no está por confirmar. Actualiza la página.")
    pago = next((p for p in candidatos_admin(db, orden, ahora) if p.id == pago_id), None)
    if pago is None:
        db.commit()
        raise CobroError("Ese pago ya fue usado o no es del mismo monto.")
    try:
        validada = _validar(db, orden, pago, "admin", ahora)
    except CobroError:
        db.rollback()
        raise
    if not validada:
        raise CobroError("Ese pago lo acaba de usar otra orden o producto.")
    return orden


def rechazar(db: Session, orden_id: int, motivo) -> OrdenPago:
    motivo = _limpio(motivo, 300)
    if len(motivo) < 5:
        raise CobroError("Escribe el motivo: el cliente lo va a leer.")
    orden = _bloquear(db, orden_id)
    if orden is None or orden.estado not in ABIERTAS:
        db.commit()
        raise CobroError("La orden ya no está por confirmar. Actualiza la página.")
    orden.estado, orden.motivo = RECHAZADA, motivo
    db.commit()
    return orden


# =============================================================
# Hilo de fondo
# =============================================================

INTERVALO_SEG = 30
_despertador = threading.Event()


def despertar() -> None:
    """Hay un comprobante por emitir: no esperar al siguiente ciclo."""
    _despertador.set()


def ciclo(db: Session, ahora: datetime | None = None) -> None:
    ahora = ahora or datetime.now(timezone.utc)
    for (i,) in db.query(OrdenPago.id).filter(OrdenPago.estado.in_(ABIERTAS)).order_by(OrdenPago.id).all():
        evaluar(db, i, ahora)
    comprobantes_planes.ciclo(db, ahora)


def _loop() -> None:
    from app.admin.db import SessionLocal
    while True:
        espera = INTERVALO_SEG
        db = SessionLocal()
        try:
            ciclo(db)
        except ProgrammingError:
            logger.warning("Cobros: falta correr sql/planes_pagook_2026-12.sql")
            espera = 600
        except Exception as exc:
            logger.error(f"Cobros: falló el ciclo ({type(exc).__name__})")
        finally:
            db.close()
        _despertador.wait(espera)
        _despertador.clear()


def iniciar_cobros_background() -> threading.Thread:
    hilo = threading.Thread(target=_loop, name="cobros-planes", daemon=True)
    hilo.start()
    logger.info("Hilo de cobros de planes iniciado")
    return hilo
