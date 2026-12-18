"""Contador de consultas de «Pregúntale a PagoOK» que pasaron por la IA (zWeb-22).

Una fila por consulta enviada al modelo. A propósito NO guarda la pregunta, las
etiquetas ni la respuesta: solo fecha, dispositivo, si se entendió y cuánto tardó.
El dispositivo sirve para el tope del día; al día siguiente queda en NULL
(preguntas.desvincular_consultas).

Tabla creada por sql/consulta_ia_2026-12.sql.
"""
from sqlalchemy import Boolean, Column, Date, ForeignKey, Index, Integer

from app.admin.db import Base


class ConsultaIA(Base):
    __tablename__ = "consulta_ia"
    id = Column(Integer, primary_key=True)
    fecha = Column(Date, nullable=False)   # día de Lima (el tope diario se cuenta con este día)
    dispositivo_id = Column(Integer, ForeignKey("dispositivo.id", ondelete="CASCADE"))
    entendido = Column(Boolean, nullable=False, default=False)
    milisegundos = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        Index("ix_consulta_ia_disp_fecha", "dispositivo_id", "fecha"),
        Index("ix_consulta_ia_fecha", "fecha"),
    )
