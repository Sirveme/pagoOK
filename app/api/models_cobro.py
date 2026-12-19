"""Planes de PagoOK y órdenes de pago (zWeb-23). DDL: sql/planes_pagook_2026-12.sql."""
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.sql import func

from app.admin.db import Base

# Estados de la orden. Las "abiertas" todavía pueden recibir su pago.
ESPERANDO, POR_CONFIRMAR, PAGADA = "esperando", "por_confirmar", "pagada"
VENCIDA, RECHAZADA, CANCELADA = "vencida", "rechazada", "cancelada"
ABIERTAS = (ESPERANDO, POR_CONFIRMAR)


class PlanPagook(Base):
    __tablename__ = "plan_pagook"
    codigo = Column(String(20), primary_key=True)
    nombre = Column(String(40), nullable=False)
    precio = Column(Numeric(8, 2), nullable=False)
    dias = Column(Integer, nullable=False)
    orden = Column(Integer, nullable=False, default=0)
    activo = Column(Boolean, nullable=False, default=True)
    exige_comprobante = Column(Boolean, nullable=False, default=True)
    actualizado_en = Column(DateTime(timezone=True), server_default=func.now())


class OrdenPago(Base):
    __tablename__ = "orden_pago"
    id = Column(Integer, primary_key=True)
    codigo = Column(String(12), unique=True, nullable=False)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="SET NULL"))
    usuario_id = Column(Integer, ForeignKey("usuario.id", ondelete="SET NULL"))
    plan_codigo = Column(String(20), nullable=False)
    plan_nombre = Column(String(40), nullable=False)
    precio = Column(Numeric(8, 2), nullable=False)   # el cobrado; nunca se recalcula
    dias = Column(Integer, nullable=False)
    estado = Column(String(15), nullable=False, default=ESPERANDO)
    titular = Column(String(120))
    codigo_seguridad = Column(String(3))
    intentos_codigo = Column(Integer, nullable=False, default=0)
    creada_en = Column(DateTime(timezone=True), nullable=False)
    busqueda_desde = Column(DateTime(timezone=True), nullable=False)
    vence_en = Column(DateTime(timezone=True), nullable=False)
    revision_pedida_en = Column(DateTime(timezone=True))
    motivo = Column(String(300))
    pago_id = Column(Integer, ForeignKey("pago_detectado.id", ondelete="SET NULL"), unique=True)
    pagada_en = Column(DateTime(timezone=True))
    validada_por = Column(String(20))                # codigo | nombre | admin
    plan_hasta = Column(DateTime(timezone=True))
    # Comprobante (Facturalo)
    cpe_tipo = Column(String(10), nullable=False)    # boleta | factura | ninguno
    cpe_doc = Column(String(11))
    cpe_nombre = Column(String(200))
    cpe_direccion = Column(String(200))
    cpe_estado = Column(String(12), nullable=False, default="no_aplica")
    cpe_intentos = Column(Integer, nullable=False, default=0)
    cpe_proximo_en = Column(DateTime(timezone=True))
    cpe_tomado_en = Column(DateTime(timezone=True))
    cpe_id = Column(String(64))
    cpe_numero = Column(String(30))
    cpe_error = Column(String(300))
    cpe_emitido_en = Column(DateTime(timezone=True))
    cpe_sunat = Column(String(40))
    cpe_revisado_en = Column(DateTime(timezone=True))
