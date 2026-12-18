"""Preguntas anonimizadas de «Pregúntale a PagoOK» (zWeb-22).

A propósito NO tiene dispositivo, empresa ni hora, y su id es aleatorio: el orden
de las filas no debe servir para deducir quién preguntó.

Tabla creada por sql/pregunta_anonima_2026-12.sql.
"""
import uuid

from sqlalchemy import Boolean, Column, Date, Index, String, Uuid

from app.admin.db import Base


class PreguntaAnonima(Base):
    __tablename__ = "pregunta_anonima"
    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    texto = Column(String(400), nullable=False)      # siempre pasa por app/services/anonimizar.py
    pais = Column(String(3), nullable=False)
    idioma = Column(String(10), nullable=False)
    app_version = Column(String(30))
    via = Column(String(10), nullable=False)         # reglas | ia
    entendido = Column(Boolean, nullable=False)
    intencion = Column(String(20))                   # NULL si no se entendió
    fecha = Column(Date, nullable=False)             # día de Lima

    __table_args__ = (Index("ix_pregunta_anonima_fecha_pais", "fecha", "pais"),)
