"""Promociones de la tarjeta «Mi plan». Tabla creada por sql/panel_simple_2026-12.sql."""
from sqlalchemy import Boolean, Column, Date, DateTime, Integer, LargeBinary, String
from sqlalchemy.orm import deferred
from sqlalchemy.sql import func

from app.admin.db import Base


class Promocion(Base):
    __tablename__ = "promocion"
    id = Column(Integer, primary_key=True)
    texto = Column(String(160))
    imagen = deferred(Column(LargeBinary))      # solo se lee al servir la imagen
    imagen_tipo = Column(String(20))            # image/png | image/jpeg | image/webp; NULL = sin imagen
    inicio = Column(Date, nullable=False)       # días de Lima, ambos incluidos
    fin = Column(Date, nullable=False)
    activa = Column(Boolean, nullable=False, default=True, server_default="true")
    creada_en = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
