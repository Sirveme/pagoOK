"""Registro de avisos por WhatsApp al dueño cuando un celular deja de escuchar
pagos (zWeb-21). Una fila por intento de envío (enviado o con error).

Tabla creada por sql/avisos_desconexion_2026-12.sql.
"""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from app.admin.db import Base


class AvisoDesconexion(Base):
    __tablename__ = "aviso_desconexion"
    id = Column(Integer, primary_key=True)
    dispositivo_id = Column(Integer, ForeignKey("dispositivo.id", ondelete="CASCADE"), nullable=False)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), nullable=False)
    # sin_heartbeat | lector_desconectado | sin_permiso
    causa = Column(String(30), nullable=False)
    # Desde cuándo el celular dejó de escuchar (inicio del incidente).
    desde = Column(DateTime(timezone=True))
    enviado_en = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    destino = Column(String(20))
    wa_message_id = Column(String(120))
    # enviado | error
    resultado = Column(String(20), nullable=False)
    detalle = Column(String(300))
