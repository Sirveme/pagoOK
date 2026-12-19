"""Registros viejos de un mismo teléfono (zWeb-23).

Al reinstalar la app, el celular se vincula otra vez y el registro anterior
queda activo sin reportar nunca más.

- `instalacion_id` es el único identificador que envía la app. Es aleatorio por
  instalación: si coincide, es con seguridad el mismo teléfono (se reemplaza
  solo); pero al desinstalar se pierde, así que una reinstalación NO coincide.
- Para ese caso solo se SUGIERE (misma marca y modelo, y el viejo dejó de
  reportar antes de que se vinculara el nuevo). Un negocio puede tener dos
  celulares iguales: lo confirma el dueño en el panel.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from app.api.models_device import DeviceEstadoActual
from app.api.models_webhook import Dispositivo

# Un celular que reportó hace menos de esto sigue en uso: no se sugiere nada.
SILENCIO_MINIMO = timedelta(minutes=45)


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def marcar_reemplazado(viejo: Dispositivo, nuevo: Dispositivo) -> None:
    """El registro viejo se desactiva (su token deja de servir) y deja de avisar.
    Conserva el nombre: si el nuevo no tiene, lo hereda."""
    viejo.activo = False
    viejo.reemplazado_por = nuevo.id
    viejo.reemplazado_en = datetime.now(timezone.utc)
    viejo.alerta_caida_en = None
    if viejo.alias and not nuevo.alias:
        nuevo.alias = viejo.alias


def reemplazar_misma_instalacion(db, nuevo: Dispositivo) -> int:
    """Otros registros activos de la MISMA instalación en la empresa."""
    if not nuevo.instalacion_id:
        return 0
    viejos = (
        db.query(Dispositivo)
        .filter(Dispositivo.empresa_id == nuevo.empresa_id, Dispositivo.id != nuevo.id,
                Dispositivo.instalacion_id == nuevo.instalacion_id,
                Dispositivo.activo == True)  # noqa: E712
        .all()
    )
    for v in viejos:
        marcar_reemplazado(v, nuevo)
    return len(viejos)


def _clave(d: Dispositivo, e: Optional[DeviceEstadoActual]) -> Optional[tuple[str, str]]:
    marca = (d.manufacturer or (e.manufacturer if e else None) or "").strip().casefold()
    modelo = (d.modelo or (e.modelo if e else None) or "").strip().casefold()
    return (marca, modelo) if marca and modelo else None


def sugerir_reemplazos(filas: Iterable[tuple[Dispositivo, Optional[DeviceEstadoActual]]],
                       ahora: datetime) -> dict[int, Dispositivo]:
    """{id del registro viejo: registro nuevo que parece el mismo teléfono}.
    `filas` son los dispositivos de UNA empresa."""
    ahora = _utc(ahora)
    activos = [(d, e, _clave(d, e)) for d, e in filas if d.activo]
    salida: dict[int, Dispositivo] = {}
    for viejo, e, clave in activos:
        ultimo = _utc(e.ultimo_heartbeat if e else None) or _utc(viejo.creado_en)
        if clave is None or ultimo is None or ahora - ultimo < SILENCIO_MINIMO:
            continue
        nuevos = [n for n, _, c in activos
                  if n.id != viejo.id and c == clave and n.creado_en is not None and _utc(n.creado_en) > ultimo]
        if nuevos:
            salida[viejo.id] = max(nuevos, key=lambda n: (_utc(n.creado_en), n.id))
    return salida
