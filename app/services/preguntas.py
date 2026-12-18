"""Guarda preguntas anonimizadas y arma su resumen para el superadmin (zWeb-22)."""
from __future__ import annotations

import re
import threading
import uuid
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.admin.models import Empresa
from app.api.models_consulta_ia import ConsultaIA
from app.api.models_pregunta import PreguntaAnonima
from app.api.models_webhook import Dispositivo
from app.services.anonimizar import anonimizar
from app.services.interprete_ia import INTENCIONES

MAX_TEXTO = 300
TOPE_DIARIO = 500          # por celular, contra abusos
DIAS_ATRAS = 30            # una pregunta en cola puede llegar días después
MAX_LISTA = 50

# El conteo vive en memoria: en la base sería un vínculo celular-preguntas.
_lock = threading.Lock()
_conteo: dict = {"dia": None, "por_dispositivo": {}}


def hay_cupo(dispositivo_id: int, cuantas: int, hoy: date) -> bool:
    with _lock:
        if _conteo["dia"] != hoy:
            _conteo.update(dia=hoy, por_dispositivo={})
        usadas = _conteo["por_dispositivo"].get(dispositivo_id, 0)
        if usadas + cuantas > TOPE_DIARIO:
            return False
        _conteo["por_dispositivo"][dispositivo_id] = usadas + cuantas
        return True


def reiniciar_cupo() -> None:
    with _lock:
        _conteo.update(dia=None, por_dispositivo={})


def origen(db: Session, dispositivo: Dispositivo) -> dict:
    """País y versión salen de la credencial, no de lo que mande el cliente."""
    pais = db.query(Empresa.pais_codigo).filter(Empresa.id == dispositivo.empresa_id).scalar()
    return {"pais": pais, "app_version": dispositivo.app_version}


def idioma_valido(idioma: Optional[str]) -> str:
    i = (idioma or "").strip()
    return i if re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", i) else "es"


def fecha_valida(fecha: Optional[date], hoy: date) -> date:
    return fecha if fecha and hoy - timedelta(days=DIAS_ATRAS) <= fecha <= hoy else hoy


def nueva(texto: str, *, pais: str, app_version: Optional[str], idioma: str, via: str, entendido: bool,
          intencion: Optional[str], fecha: date, persona: Optional[str] = None,
          id: Optional[uuid.UUID] = None) -> Optional[PreguntaAnonima]:
    """Fila lista para guardar, o None si no hay nada útil que guardar."""
    if len(texto) > MAX_TEXTO:
        return None
    limpio = anonimizar(texto, persona)
    if not limpio:
        return None
    return PreguntaAnonima(
        id=id or uuid.uuid4(), texto=limpio, pais=pais, idioma=idioma, app_version=app_version, via=via,
        entendido=entendido, intencion=intencion if entendido and intencion in INTENCIONES else None, fecha=fecha)


def desvincular_consultas(db: Session, hoy: date) -> int:
    """consulta_ia solo necesita el celular para el tope del día. Después se
    olvida, para que no se pueda cruzar con las preguntas. Sin commit."""
    return (db.query(ConsultaIA)
            .filter(ConsultaIA.fecha < hoy, ConsultaIA.dispositivo_id.isnot(None))
            .update({ConsultaIA.dispositivo_id: None}, synchronize_session=False))


def resumen(db: Session, desde: date, pais: Optional[str]) -> dict:
    base = db.query(PreguntaAnonima).filter(PreguntaAnonima.fecha >= desde)
    paises = [p for (p,) in base.with_entities(PreguntaAnonima.pais).distinct().order_by(PreguntaAnonima.pais)]
    if pais:
        base = base.filter(PreguntaAnonima.pais == pais)

    def agrupar(q) -> list[dict]:
        n = func.count(PreguntaAnonima.id)
        return [{"texto": t, "pais": p, "veces": v, "ultima": u.strftime("%d/%m/%Y")} for t, p, v, u in
                q.with_entities(PreguntaAnonima.texto, PreguntaAnonima.pais, n, func.max(PreguntaAnonima.fecha))
                .group_by(PreguntaAnonima.texto, PreguntaAnonima.pais)
                .order_by(n.desc(), PreguntaAnonima.texto).limit(MAX_LISTA)]

    por_via = dict(base.with_entities(PreguntaAnonima.via, func.count(PreguntaAnonima.id))
                   .group_by(PreguntaAnonima.via).all())
    return {"pais": pais, "paises": paises, "reglas": por_via.get("reglas", 0), "ia": por_via.get("ia", 0),
            "frecuentes": agrupar(base),
            "no_entendidas": agrupar(base.filter(PreguntaAnonima.entendido.is_(False)))}
