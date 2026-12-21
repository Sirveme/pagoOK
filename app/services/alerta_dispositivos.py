"""Aviso por WhatsApp al dueño cuando un celular deja de escuchar pagos (zWeb-21).

Reemplaza al aviso de caída/regreso de octubre (WA_PLANTILLA_CAIDA /
WA_PLANTILLA_REGRESO), que nunca llegó a tener plantilla aprobada.

Cuándo se envía (revisar):
  - Un dispositivo ACTIVO lleva UMBRAL_AVISO (45 min) o más sin escuchar, por
    cualquiera de estas causas (diagnosticar):
      sin_heartbeat        no reporta hace más de 45 min (o nunca reportó)
      lector_desconectado  Android desconectó el lector de notificaciones
      sin_permiso          PagoOK no tiene permiso de notificaciones
    Para las dos últimas, el reloj corre desde `dispositivo.sin_escucha_desde`
    (lo fija el heartbeat); para la primera, desde el último reporte.
  - Un solo aviso por incidente: se marca `dispositivo.alerta_caida_en`. El
    incidente termina cuando el celular vuelve a VERDE (reporta hace menos de
    20 min, con el lector y el permiso bien); ahí se limpia la marca.
  - Como máximo un aviso cada TOPE_ENTRE_AVISOS (12 h) por dispositivo.
  - A cualquier hora (hay taxistas que trabajan de madrugada).
  - Solo con la aceptación del dueño registrada en el panel (avisos_aceptados),
    y solo de incidentes que empezaron DESPUÉS de aceptar y hace menos de
    VENTANA_INCIDENTE (24 h). Así, al activar los avisos o cargar la plantilla
    nunca salen avisos de caídas viejas.

No se envía: a dispositivos desactivados, reemplazados ni sin uso (más de 7 días
sin reportar), a la cuenta de revisión de Google Play, ni a números en
CELULARES_PRUEBA. El incidente igual se ve en rojo en el panel.

A quién: al número del dueño que aceptó (empresa.avisos_wa_numero), mientras
siga siendo dueño activo de la empresa.

Cómo: plantilla de utilidad aprobada en Meta, nombre en WA_PLANTILLA_DESCONEXION,
idioma "es". {{1}} nombre del negocio, {{2}} el celular ("Caja 1 (Xiaomi)"
o marca y modelo: Dispositivo.nombre_visible), {{3}} hora
desde la que dejó de escuchar ("hoy 10:20", "ayer 18:05", hora de Lima).
Mismo token y número de PagoOK que el OTP. Si falta la variable, no se envía
nada y queda un WARNING en el log (uno por hora); si Meta rechaza el envío
(p. ej. plantilla no aprobada), queda un WARNING, el intento se registra con
resultado "error" y se reintenta pasada REINTENTO_TRAS_ERROR.

Cada intento queda en la tabla aviso_desconexion (/admin/avisos).
Thread de fondo, best-effort: cualquier error se loguea y nunca tumba la app.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.admin.db import db_session
from app.admin.models import Empresa
from app.api.models_aviso import AvisoDesconexion
from app.api.models_device import DeviceEstadoActual
from app.api.models_multiempresa import Membresia, Usuario
from app.api.models_webhook import Dispositivo
from app.services import whatsapp

logger = logging.getLogger("pagook")
TZ_LIMA = ZoneInfo("America/Lima")

UMBRAL_AVISO = timedelta(minutes=45)        # mismo umbral que el rojo del admin
UMBRAL_VERDE = timedelta(minutes=20)        # verde: reportó hace menos de esto
DIAS_INACTIVO = 7
TOPE_ENTRE_AVISOS = timedelta(hours=12)
REINTENTO_TRAS_ERROR = timedelta(hours=1)
VENTANA_INCIDENTE = timedelta(hours=24)     # nunca se avisa de algo más viejo
VAR_PLANTILLA = "WA_PLANTILLA_DESCONEXION"
IDIOMA = "es"
INTERVALO_REVISION_SEG = 120      # revisa cada 2 min
# Con varios workers, solo UNO revisa por vuelta (advisory lock de PostgreSQL).
LOCK_KEY = 823641

CAUSAS = {
    "sin_heartbeat": "Sin reportar",
    "lector_desconectado": "Lector de notificaciones desconectado",
    "sin_permiso": "Sin permiso de notificaciones",
}


# ---------------------------------------------------------------- utilidades

def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def hora_relativa(dt: Optional[datetime], ahora: Optional[datetime] = None) -> Optional[str]:
    """'hoy 10:20', 'ayer 18:05' o '12/12 09:30' (hora de Lima)."""
    dt = _utc(dt)
    if dt is None:
        return None
    local = dt.astimezone(TZ_LIMA)
    hoy = (_utc(ahora) or datetime.now(timezone.utc)).astimezone(TZ_LIMA).date()
    if local.date() == hoy:
        return f"hoy {local:%H:%M}"
    if local.date() == hoy - timedelta(days=1):
        return f"ayer {local:%H:%M}"
    return f"{local:%d/%m} {local:%H:%M}"


@dataclass
class Diagnostico:
    causa: Optional[str]          # sin_heartbeat | lector_desconectado | sin_permiso | None
    desde: Optional[datetime]     # desde cuándo no escucha (UTC aware)
    verde: bool                   # escucha bien y reportó hace menos de 20 min
    inactivo: bool                # más de 7 días sin reportar


def diagnosticar(*, ultimo_heartbeat: Optional[datetime], creado_en: Optional[datetime],
                 listener_conectado: Optional[bool], permiso_notificaciones: Optional[bool],
                 sin_escucha_desde: Optional[datetime], ahora: datetime) -> Diagnostico:
    """Decisión pura: ¿el celular está escuchando pagos? ¿desde cuándo no?"""
    ahora = _utc(ahora)
    uh = _utc(ultimo_heartbeat)
    referencia = uh or _utc(creado_en)
    inactivo = referencia is None or (ahora - referencia) > timedelta(days=DIAS_INACTIVO)
    if permiso_notificaciones is False or listener_conectado is False:
        causa = "sin_permiso" if permiso_notificaciones is False else "lector_desconectado"
        return Diagnostico(causa, _utc(sin_escucha_desde) or uh, False, inactivo)
    if uh is None or (ahora - uh) > UMBRAL_AVISO:
        return Diagnostico("sin_heartbeat", uh or _utc(creado_en), False, inactivo)
    return Diagnostico(None, None, (ahora - uh) < UMBRAL_VERDE, inactivo)


def _solo_digitos(c: Optional[str]) -> str:
    return re.sub(r"\D", "", c or "")


# ---------------------------------------------------------------- aceptación

def avisos_aceptados(empresa: Empresa) -> bool:
    """¿La empresa tiene una aceptación vigente de los avisos por WhatsApp?"""
    return bool(empresa.avisar_desconexion and empresa.avisos_wa_aceptado_en and empresa.avisos_wa_numero)


def mostrar_tarjeta(empresa: Empresa) -> bool:
    """La pregunta del panel: solo a quien todavía no respondió ni sí ni no."""
    return (empresa.avisos_wa_aceptado_en is None and empresa.avisos_wa_ahora_no_en is None
            and not _excluida(empresa))


def registrar_respuesta(empresa: Empresa, acepta: bool, numero: Optional[str],
                        origen: str = "panel", ahora: Optional[datetime] = None) -> None:
    """Guarda la respuesta del dueño. Repetir la misma no cambia las fechas.
    Un «no» sin aceptación previa es el «Ahora no» de la tarjeta; con
    aceptación vigente, es la baja. NO hace commit."""
    ahora = _utc(ahora) or datetime.now(timezone.utc)
    if acepta:
        if avisos_aceptados(empresa):
            return
        empresa.avisar_desconexion = True
        empresa.avisos_wa_aceptado_en = ahora
        empresa.avisos_wa_numero = numero
        empresa.avisos_wa_origen = origen
        return
    if avisos_aceptados(empresa):
        empresa.avisos_wa_baja_en = ahora
    elif empresa.avisos_wa_aceptado_en is None and empresa.avisos_wa_ahora_no_en is None:
        empresa.avisos_wa_ahora_no_en = ahora
    empresa.avisar_desconexion = False


def _destinatario(db, empresa: Empresa) -> Optional[Usuario]:
    """El dueño que aceptó, si sigue siendo dueño activo de la empresa."""
    return (
        db.query(Usuario)
        .join(Membresia, Membresia.usuario_id == Usuario.id)
        .filter(Membresia.empresa_id == empresa.id, Membresia.rol == "dueno",
                Membresia.activo == True, Usuario.activo == True,  # noqa: E712
                Usuario.celular == empresa.avisos_wa_numero)
        .first()
    )


def _excluida(empresa: Empresa) -> bool:
    return (bool(getattr(empresa, "es_cuenta_revision", False)) or (empresa.slug or "").lower() == "revision-play"
            or getattr(empresa, "archivada_en", None) is not None)


def _ultimo_intento(db, dispositivo_id: int, resultado: str) -> Optional[datetime]:
    fila = (
        db.query(AvisoDesconexion.enviado_en)
        .filter(AvisoDesconexion.dispositivo_id == dispositivo_id, AvisoDesconexion.resultado == resultado)
        .order_by(AvisoDesconexion.enviado_en.desc())
        .first()
    )
    return _utc(fila[0]) if fila else None


_ultima_advertencia = 0.0


def _advertir_sin_plantilla() -> None:
    """WARNING una vez por hora (el loop corre cada 2 min)."""
    global _ultima_advertencia
    if time.time() - _ultima_advertencia >= 3600:
        _ultima_advertencia = time.time()
        logger.warning(f"Aviso de celular sin escuchar: falta la variable {VAR_PLANTILLA}; "
                       "no se envía ningún WhatsApp.")


def _enviar_real(destino: str, plantilla: str, parametros: list[str]) -> dict:
    return whatsapp.enviar_plantilla_detalle(destino, plantilla, parametros, idioma=IDIOMA)


# ---------------------------------------------------------------- revisión

def revisar(db, ahora: Optional[datetime] = None, enviar=None) -> dict:
    """Revisa los dispositivos activos y envía los avisos que correspondan.

    `enviar(destino_e164, plantilla, parametros) -> {"ok", "message_id", "error"}`
    es inyectable (tests)."""
    ahora = _utc(ahora) or datetime.now(timezone.utc)
    enviar = enviar or _enviar_real
    plantilla = os.getenv(VAR_PLANTILLA, "").strip()
    salida = {"enviados": 0, "errores": 0, "cerrados": 0, "sin_plantilla": not plantilla}
    from app.services.embudo_testers import celulares_prueba   # import local: evita ciclo
    prueba = celulares_prueba()

    filas = (
        db.query(Dispositivo, Empresa, DeviceEstadoActual)
        .join(Empresa, Empresa.id == Dispositivo.empresa_id)
        .outerjoin(DeviceEstadoActual, DeviceEstadoActual.dispositivo_id == Dispositivo.id)
        .filter(Dispositivo.activo == True)  # noqa: E712
        .all()
    )
    for disp, empresa, dea in filas:
        d = diagnosticar(
            ultimo_heartbeat=dea.ultimo_heartbeat if dea else None, creado_en=disp.creado_en,
            listener_conectado=dea.listener_conectado if dea else None,
            permiso_notificaciones=dea.permiso_notificaciones if dea else None,
            sin_escucha_desde=disp.sin_escucha_desde, ahora=ahora,
        )
        if d.verde:
            if disp.alerta_caida_en is not None:      # terminó el incidente
                disp.alerta_caida_en = None
                salida["cerrados"] += 1
            continue
        if (d.causa is None or d.inactivo or d.desde is None or (ahora - d.desde) < UMBRAL_AVISO
                or disp.alerta_caida_en is not None):
            continue
        if _excluida(empresa) or not avisos_aceptados(empresa):
            continue
        if d.desde <= _utc(empresa.avisos_wa_aceptado_en) or (ahora - d.desde) >= VENTANA_INCIDENTE:
            continue
        if not plantilla:
            _advertir_sin_plantilla()
            continue
        dueno = _destinatario(db, empresa)
        if dueno is None or _solo_digitos(dueno.celular) in prueba:
            continue
        ultimo_ok = _ultimo_intento(db, disp.id, "enviado")
        if ultimo_ok is not None and (ahora - ultimo_ok) < TOPE_ENTRE_AVISOS:
            continue
        ultimo_error = _ultimo_intento(db, disp.id, "error")
        if ultimo_error is not None and (ahora - ultimo_error) < REINTENTO_TRAS_ERROR:
            continue

        negocio = empresa.nombre_comercial or empresa.razon_social or "tu negocio"
        celular = disp.nombre_visible(dea)
        try:
            r = enviar(dueno.celular, plantilla, [negocio, celular, hora_relativa(d.desde, ahora)])
        except Exception as exc:   # nunca tumba la vuelta
            r = {"ok": False, "error": {"message": f"{type(exc).__name__}"}}
        ok = bool(r.get("ok"))
        err = r.get("error") or {}
        db.add(AvisoDesconexion(
            dispositivo_id=disp.id, empresa_id=empresa.id, causa=d.causa, desde=d.desde, enviado_en=ahora,
            destino=dueno.celular, wa_message_id=(r.get("message_id") or None) if ok else None,
            resultado="enviado" if ok else "error",
            detalle=None if ok else str(err.get("message") or err)[:300],
        ))
        if ok:
            disp.alerta_caida_en = ahora.replace(tzinfo=None)
            salida["enviados"] += 1
            logger.info("Aviso de celular sin escuchar enviado: dispositivo %s empresa %s causa %s",
                        disp.id, empresa.id, d.causa)
        else:
            salida["errores"] += 1
            logger.warning("Aviso de celular sin escuchar NO enviado: dispositivo %s empresa %s "
                           "(¿plantilla %s aprobada?) código=%s detalle=%s",
                           disp.id, empresa.id, plantilla, err.get("code"), err.get("message"))
    db.commit()
    return salida


def _es_lider(db) -> bool:
    """True si este proceso tomó el advisory lock de la revisión (se libera al
    cerrar la transacción). En SQLite (tests) devuelve True."""
    try:
        return bool(db.execute(text("SELECT pg_try_advisory_xact_lock(:k)"),
                               {"k": LOCK_KEY}).scalar())
    except Exception:
        return True


def revisar_con_lock(db, ahora: Optional[datetime] = None, enviar=None) -> dict:
    """Revisa solo si este proceso es el líder (un solo worker por vuelta)."""
    if not _es_lider(db):
        return {"lider": False, "enviados": 0}
    return {"lider": True, **revisar(db, ahora, enviar)}


def _loop() -> None:
    while True:
        try:
            time.sleep(INTERVALO_REVISION_SEG)
            if not whatsapp.configurado():
                continue   # sin token de WhatsApp (tampoco funciona el OTP)
            with db_session() as db:   # hace commit al salir (libera el advisory lock)
                revisar_con_lock(db)
        except Exception as exc:
            logger.exception(f"Error en el aviso de celular sin escuchar (se continúa): {exc}")


def iniciar_alertas_background() -> threading.Thread:
    """Arranca el thread daemon de avisos. Se llama en el startup."""
    hilo = threading.Thread(target=_loop, name="alerta-dispositivos", daemon=True)
    hilo.start()
    logger.info("Thread de avisos de celular sin escuchar iniciado")
    return hilo
