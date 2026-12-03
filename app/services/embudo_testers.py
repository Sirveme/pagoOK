"""Embudo de testers por número de celular (zWeb-18), SOLO LECTURA.

Una fila por celular que pidió un código de acceso desde la app (otp con
proposito='app'). Para cada número se reconstruye hasta dónde llegó:

  1. codigo      pidió código por WhatsApp (filas de otp; cuántas veces)
  2. verifico    algún código de ese número se usó (otp.usado_en)
  3. cuenta      el número es miembro activo de una empresa:
                   "creó"     -> usó un ticket de registro (autorregistro) o es
                                 dueño de una independiente creada después de
                                 su primer código;
                   "se vinculó" -> ya era miembro de una empresa existente.
  4. equipo      un equipo activo de esa(s) empresa(s) atribuible al número
                 (ver _equipos_del_numero)
  5. pago        primer pago REAL capturado por ese equipo: ingreso, sin pagos
                 de prueba ni dudosos. Solo se expone la FECHA, nunca el monto.
  6. activo      heartbeat de alguno de sus equipos en los últimos 7 días.

Exclusiones por defecto (con check para mostrarlas): el celular del revisor de
Google (REVISION_PANEL_CELULAR), los números de CELULARES_PRUEBA (separados por
coma) y quienes solo pertenecen a empresas de revisión o demo
(metricas_testers.empresa_excluida: revision-play, demo-revision, SLUGS_DEMO).

Sin datos de notificaciones ni montos. No escribe nada en la base.
"""
from __future__ import annotations

import csv
import io
import os
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.admin.models import Empresa
from app.api.models_device import DeviceEstadoActual
from app.api.models_multiempresa import Membresia, Otp, TicketAcceso, Usuario
from app.api.models_webhook import Dispositivo, NotificacionRaw, PagoDetectado
from app.services import registro_paises, revision
from app.services.metricas_testers import empresa_excluida
from app.services.secretos import enmascarar_celular

LIMA = timezone(timedelta(hours=-5))
PROPOSITO_APP = "app"
DIAS_ACTIVO = 7
# Un equipo creado hasta este margen ANTES del primer código cuenta como del
# número (relojes y el orden solicitar -> verificar -> vincular).
MARGEN_EQUIPO = timedelta(minutes=5)

PASOS = [
    ("codigo", "Pidieron código"),
    ("verifico", "Verificaron"),
    ("cuenta", "Crearon o se vincularon a una cuenta"),
    ("equipo", "Vincularon equipo"),
    ("pago", "Primer pago real"),
    ("activo", f"Activos en {DIAS_ACTIVO} días"),
]
CLAVES_PASO = [c for c, _ in PASOS]


# ---------------------------------------------------------------- utilidades

def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _lima(dt: Optional[datetime]) -> Optional[str]:
    dt = _utc(dt)
    return dt.astimezone(LIMA).strftime("%Y-%m-%d %H:%M") if dt else None


def _fecha(valor: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def _inicio_dia_lima(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=LIMA).astimezone(timezone.utc)


def _solo_digitos(c: str | None) -> str:
    return re.sub(r"\D", "", c or "")


def celulares_prueba() -> set[str]:
    """Números de prueba (solo dígitos, con código de país) a excluir por defecto:
    CELULARES_PRUEBA (separados por coma) + el celular del revisor de Google."""
    salida = {_solo_digitos(x) for x in os.getenv("CELULARES_PRUEBA", "").split(",") if _solo_digitos(x)}
    rev = revision.celular_revision_e164()
    if rev:
        salida.add(_solo_digitos(rev))
    return salida


def _nombre_empresa(e: Empresa) -> str:
    return e.nombre_comercial or e.razon_social


# ---------------------------------------------------------------- cálculo

def _equipos_del_numero(dispositivos: list[Dispositivo], empresas_creadas: set[int],
                        instalaciones: set[str], primer_codigo: datetime) -> list[Dispositivo]:
    """Equipos atribuibles al número dentro de sus empresas:
      - todos los de una empresa que el número CREÓ (es suya);
      - en una empresa existente, los creados desde su primer código (el acceso
        con el número crea el equipo al verificar) o con la misma instalación
        que mandó la app al verificar (ticket_acceso.datos_equipo).
    Así, un empleado que se vincula a un negocio con 10 celulares no se queda
    con los 10."""
    salida = []
    for d in dispositivos:
        creado = _utc(d.creado_en)
        if (d.empresa_id in empresas_creadas
                or (d.instalacion_id and d.instalacion_id in instalaciones)
                or (creado is not None and creado >= primer_codigo - MARGEN_EQUIPO)):
            salida.append(d)
    return salida


def calcular(db: Session, desde: Optional[str] = None, hasta: Optional[str] = None,
             alcance: str = "todas", paso: Optional[str] = None, incluir_prueba: bool = False,
             ahora: Optional[datetime] = None) -> dict:
    from app.api.router_device import _conteo_no_reconocido, _estado_unico  # import local: evita ciclo

    ahora = _utc(ahora) or datetime.now(timezone.utc)
    f_desde, f_hasta = _fecha(desde), _fecha(hasta)
    alcance = alcance if alcance in ("todas", "independientes") else "todas"
    paso = paso if paso in CLAVES_PASO else None

    # 1) Códigos pedidos desde la app, agrupados por número.
    otps: dict[str, list[Otp]] = defaultdict(list)
    for o in db.query(Otp).filter(Otp.proposito == PROPOSITO_APP).order_by(Otp.id).all():
        otps[o.celular].append(o)
    celulares = list(otps)

    # 2) Tickets (registro / elegir) por número: quién creó cuenta y qué equipo mandó.
    tickets: dict[str, list[TicketAcceso]] = defaultdict(list)
    if celulares:
        for t in db.query(TicketAcceso).filter(TicketAcceso.celular.in_(celulares)).all():
            tickets[t.celular].append(t)

    # 3) Usuarios y membresías activas.
    usuarios = {u.celular: u for u in db.query(Usuario).filter(Usuario.celular.in_(celulares)).all()} \
        if celulares else {}
    membresias: dict[int, list[Membresia]] = defaultdict(list)
    if usuarios:
        for m in (db.query(Membresia)
                  .filter(Membresia.usuario_id.in_([u.id for u in usuarios.values()]),
                          Membresia.activo == True)  # noqa: E712
                  .order_by(Membresia.id).all()):
            membresias[m.usuario_id].append(m)
    ids_empresa = {m.empresa_id for ms in membresias.values() for m in ms}
    empresas = {e.id: e for e in db.query(Empresa).filter(Empresa.id.in_(ids_empresa)).all()} if ids_empresa else {}

    # 4) Equipos activos de esas empresas con su estado actual.
    por_empresa: dict[int, list[Dispositivo]] = defaultdict(list)
    estado_actual: dict[int, DeviceEstadoActual] = {}
    if ids_empresa:
        for d, a in (db.query(Dispositivo, DeviceEstadoActual)
                     .outerjoin(DeviceEstadoActual, DeviceEstadoActual.dispositivo_id == Dispositivo.id)
                     .filter(Dispositivo.empresa_id.in_(ids_empresa), Dispositivo.activo == True)  # noqa: E712
                     .order_by(Dispositivo.id).all()):
            por_empresa[d.empresa_id].append(d)
            if a is not None:
                estado_actual[d.id] = a
    ids_disp = [d.id for ds in por_empresa.values() for d in ds]

    # 5) Primer pago real por equipo (solo la fecha).
    primer_pago: dict[int, datetime] = {}
    if ids_disp:
        for did, primero in (
            db.query(NotificacionRaw.dispositivo_id, func.min(PagoDetectado.recibido_en))
            .join(NotificacionRaw, NotificacionRaw.id == PagoDetectado.notificacion_raw_id)
            .filter(NotificacionRaw.dispositivo_id.in_(ids_disp), PagoDetectado.tipo == "ingreso",
                    PagoDetectado.es_prueba == False, PagoDetectado.tipo_incierto == False)  # noqa: E712
            .group_by(NotificacionRaw.dispositivo_id).all()
        ):
            if primero is not None:
                primer_pago[did] = _utc(primero)
    no_rec = _conteo_no_reconocido(db, ids_disp)
    prueba = celulares_prueba()

    filas = []
    for cel, lista in otps.items():
        primer_codigo = min(_utc(o.creado_en) for o in lista)
        verificados = [_utc(o.usado_en) for o in lista if o.usado_en is not None]
        usuario = usuarios.get(cel)
        ms = membresias.get(usuario.id, []) if usuario else []
        emps = [empresas[m.empresa_id] for m in ms if m.empresa_id in empresas]
        ts = tickets.get(cel, [])
        registro_usado = any(t.tipo == "registro" and t.usado_en is not None for t in ts)
        creadas = {e.id for e in emps
                   if any(m.empresa_id == e.id and m.rol == "dueno" for m in ms)
                   and (e.tipo_empresa == "independiente")
                   and (registro_usado or (_utc(e.creada_en) or ahora) >= primer_codigo - MARGEN_EQUIPO)}
        cuenta = "creo" if creadas else ("vinculo" if emps else None)
        principal = next((e for e in emps if e.id in creadas), emps[0] if emps else None)

        instalaciones = {str((t.datos_equipo or {}).get("instalacion_id")) for t in ts
                         if (t.datos_equipo or {}).get("instalacion_id")}
        equipos = _equipos_del_numero([d for e in emps for d in por_empresa.get(e.id, [])],
                                      creadas, instalaciones, primer_codigo)

        # Equipo a mostrar: el de heartbeat más reciente.
        def _uh(d):
            a = estado_actual.get(d.id)
            return _utc(a.ultimo_heartbeat) if a and a.ultimo_heartbeat else None
        equipos.sort(key=lambda d: (_uh(d) or datetime.min.replace(tzinfo=timezone.utc), d.id), reverse=True)
        eq = equipos[0] if equipos else None
        a = estado_actual.get(eq.id) if eq else None
        uh = _uh(eq) if eq else None
        if eq is not None:
            minutos = (ahora - uh).total_seconds() / 60 if uh else None
            estado, motivo = _estado_unico(minutos, a.estado if a else None,
                                           a.listener_conectado if a else None, no_rec.get(eq.id, 0))
        else:
            estado, motivo = None, None
        pagos = [primer_pago[d.id] for d in equipos if d.id in primer_pago]
        activo = any((_uh(d) is not None and ahora - _uh(d) <= timedelta(days=DIAS_ACTIVO)) for d in equipos)

        pasos = {
            "codigo": True,
            "verifico": bool(verificados),
            "cuenta": cuenta is not None,
            "equipo": bool(equipos),
            "pago": bool(pagos),
            "activo": activo,
        }
        # Paso alcanzado: el último de la cadena cumplido sin saltos.
        alcanzado = "codigo"
        for clave in CLAVES_PASO:
            if not pasos[clave]:
                break
            alcanzado = clave

        motivo_prueba = None
        if _solo_digitos(cel) in prueba:
            motivo_prueba = "número de prueba"
        elif emps and all(empresa_excluida(e) for e in emps):
            motivo_prueba = "cuenta de revisión o demo"

        rubro = principal.rubro if principal else None
        filas.append({
            "ref": lista[0].id,                       # id del primer código: referencia sin el número
            "primer_codigo_lima": _lima(primer_codigo),
            "_primer_codigo": primer_codigo,
            "celular_mascara": enmascarar_celular(cel),
            "_celular": cel,
            "codigos_pedidos": len(lista),
            "verifico": bool(verificados),
            "verifico_lima": _lima(min(verificados)) if verificados else None,
            "cuenta": cuenta,                          # creo | vinculo | None
            "nombre": (usuario.nombre if usuario and emps else None),
            "empresa": _nombre_empresa(principal) if principal else None,
            "empresas": len(emps),
            "tipo_empresa": principal.tipo_empresa if principal else None,
            "rubro": rubro,
            "rubro_nombre": registro_paises.NOMBRE_RUBRO.get(rubro or "", rubro) if rubro else None,
            "tiene_equipo": bool(equipos),
            "equipos": len(equipos),
            "marca": (((a.manufacturer if a else None) or (eq.manufacturer if eq else None) or "").strip().capitalize()
                      or None),
            "modelo": ((a.modelo if a else None) or (eq.modelo if eq else None)) or None,
            "android": ((a.android_version if a else None) or (eq.android_version if eq else None)) or None,
            "app_version": ((a.app_version if a else None) or (eq.app_version if eq else None)) or None,
            "pago_real": bool(pagos),
            "primer_pago_lima": _lima(min(pagos)) if pagos else None,
            "estado": estado,                          # verde | amarillo | rojo | None (sin equipo)
            "motivo_estado": motivo,
            "ultimo_heartbeat_lima": _lima(uh),
            "activo_7d": activo,
            "paso": alcanzado,
            "pasos": pasos,
            "es_prueba": motivo_prueba is not None,
            "motivo_prueba": motivo_prueba,
            "_independiente": (not emps) or any(e.tipo_empresa == "independiente" for e in emps),
        })

    # Filtros (antes del filtro de paso: el embudo muestra todos los pasos).
    ocultas_prueba = sum(1 for f in filas if f["es_prueba"])
    if not incluir_prueba:
        filas = [f for f in filas if not f["es_prueba"]]
    if alcance == "independientes":
        filas = [f for f in filas if f["_independiente"]]
    if f_desde:
        filas = [f for f in filas if f["_primer_codigo"] >= _inicio_dia_lima(f_desde)]
    if f_hasta:
        filas = [f for f in filas if f["_primer_codigo"] < _inicio_dia_lima(f_hasta + timedelta(days=1))]

    embudo = []
    anterior = None
    for clave, titulo in PASOS:
        n = sum(1 for f in filas if all(f["pasos"][c] for c in CLAVES_PASO[:CLAVES_PASO.index(clave) + 1]))
        embudo.append({
            "paso": clave, "titulo": titulo, "cantidad": n,
            # % respecto del paso anterior (el primero no tiene; 0 anterior -> sin dato).
            "pct_anterior": round(100.0 * n / anterior, 1) if anterior else None,
        })
        anterior = n

    if paso:
        filas = [f for f in filas if f["paso"] == paso]
    filas.sort(key=lambda f: f["_primer_codigo"], reverse=True)
    for f in filas:
        del f["_primer_codigo"], f["_independiente"]

    return {
        "generado_lima": _lima(ahora),
        "filtros": {"desde": f_desde.isoformat() if f_desde else None,
                    "hasta": f_hasta.isoformat() if f_hasta else None,
                    "alcance": alcance, "paso": paso, "incluir_prueba": incluir_prueba},
        "embudo": embudo,
        "pasos": [{"clave": c, "titulo": t} for c, t in PASOS],
        "total": len(filas),
        "ocultas_prueba": 0 if incluir_prueba else ocultas_prueba,
        "numeros": filas,
    }


def sin_celulares(datos: dict) -> dict:
    """Copia para la página/JSON: sin el número completo (se pide aparte)."""
    return {**datos, "numeros": [{k: v for k, v in f.items() if k != "_celular"} for f in datos["numeros"]]}


def celular_por_ref(db: Session, ref: int) -> Optional[str]:
    o = db.get(Otp, ref)
    return o.celular if o is not None and o.proposito == PROPOSITO_APP else None


# ---------------------------------------------------------------- CSV

COLUMNAS_CSV = [
    ("primer_codigo_lima", "Primera solicitud (Lima)"), ("_celular", "Celular"),
    ("codigos_pedidos", "Códigos pedidos"), ("verifico", "Verificó"), ("cuenta", "Cuenta"),
    ("nombre", "Nombre"), ("empresa", "Empresa"), ("rubro_nombre", "Rubro"),
    ("tiene_equipo", "Equipo vinculado"), ("marca", "Marca"), ("modelo", "Modelo"), ("android", "Android"),
    ("app_version", "Versión app"), ("pago_real", "Recibió pago real"), ("primer_pago_lima", "Primer pago real (Lima)"),
    ("estado", "Estado del equipo"), ("ultimo_heartbeat_lima", "Último heartbeat (Lima)"),
    ("activo_7d", "Activo 7 días"), ("paso", "Se quedó en"), ("motivo_prueba", "Excluido por defecto"),
]
_TXT_CUENTA = {"creo": "creó cuenta", "vinculo": "se vinculó a una existente"}


def _celda(clave: str, valor) -> str:
    if clave == "cuenta":
        valor = _TXT_CUENTA.get(valor, "no")
    if clave == "paso":
        valor = dict(PASOS).get(valor, valor)
    if valor is True:
        return "sí"
    if valor is False:
        return "no"
    if valor is None:
        return ""
    s = str(valor)
    if clave == "_celular":
        return s                          # '+51…' es un número, no una fórmula
    # Evita que Excel interprete una celda como fórmula (inyección CSV).
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def a_csv(datos: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([t for _, t in COLUMNAS_CSV])
    for f in datos["numeros"]:
        w.writerow([_celda(c, f.get(c)) for c, _ in COLUMNAS_CSV])
    return "﻿" + buf.getvalue()       # BOM: Excel abre bien las tildes
