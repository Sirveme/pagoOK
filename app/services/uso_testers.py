"""Calificación de testers por uso (zWeb-19), SOLO LECTURA salvo `acepta_contacto`.

Una fila por cuenta (empresa) con nombre y WhatsApp del dueño, rubro, marca y
modelo del celular y una calificación automática según sus pagos REALES de los
últimos DIAS_VENTANA días: ingresos sin pagos de prueba ni dudosos (los mismos
criterios que /admin/testers-metricas y /admin/embudo), de cualquier origen
(notificación del celular o correo del banco).

Calificación (calificar(), en este orden):
  inactivo    sin equipo activo, o su último heartbeat tiene más de
              DIAS_INACTIVO días. Va primero: aunque haya pagado mucho antes,
              hoy PagoOK no le está funcionando y es a quien hay que escribir.
  necesita    ≥ NECESITA_PAGOS_POR_DIA pagos por día de uso y ≥ NECESITA_DIAS días con pagos
  frecuente   ≥ FRECUENTE_PAGOS_POR_DIA pago por día de uso y ≥ FRECUENTE_DIAS días con pagos
  ocasional   al menos 1 pago real en la ventana
  sin_pagos   equipo vinculado y activo, pero 0 pagos reales
"Día de uso" = día (hora de Lima) con al menos un pago real.

Se muestran solo TOTALES (cantidad, días, total recibido por moneda, fecha del
último pago); nunca pagos uno por uno ni textos de notificaciones.
Exclusiones: cuenta de revisión, empresas demo y dueños en CELULARES_PRUEBA.

empresa.acepta_contacto (sql/acepta_contacto_2026-12.sql) se lee con SQL
directo: si la columna aún no existe, todas las cuentas aceptan contacto.
"""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from urllib.parse import quote

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.admin.models import Empresa
from app.api.models_device import DeviceEstadoActual
from app.api.models_multiempresa import Membresia, Usuario
from app.api.models_webhook import Dispositivo, PagoDetectado
from app.services import cuenta_empresa, registro_paises
from app.services.embudo_testers import celulares_prueba
from app.services.metricas_testers import empresa_excluida

LIMA = timezone(timedelta(hours=-5))

# ---- Umbrales de la calificación (se muestran en la página) -------------------
DIAS_VENTANA = 14
DIAS_INACTIVO = 3                  # sin heartbeat hace más de esto -> inactivo
NECESITA_PAGOS_POR_DIA = 3
NECESITA_DIAS = 8
FRECUENTE_PAGOS_POR_DIA = 1
FRECUENTE_DIAS = 5

CALIFICACIONES = [                 # orden de la página: de "Lo necesita" a "Inactivo"
    ("necesita", "Lo necesita"),
    ("frecuente", "Uso frecuente"),
    ("ocasional", "Uso ocasional"),
    ("sin_pagos", "Sin pagos aún"),
    ("inactivo", "Inactivo"),
]
ORDEN = {c: i for i, (c, _) in enumerate(CALIFICACIONES)}
NOMBRE_CALIFICACION = dict(CALIFICACIONES)

# Saludo sugerido por calificación ({nombre} = primer nombre). Editable en la página.
SALUDOS = {
    "necesita": "Hola {nombre}, te escribo de PagoOK. Veo que lo usas todos los días para tus cobros. "
                "¿Cómo te va? ¿Hay algo que te gustaría que mejoremos?",
    "frecuente": "Hola {nombre}, te escribo de PagoOK. Gracias por usarlo seguido. ¿Te está sirviendo? "
                 "Cualquier detalle que notes, cuéntame.",
    "ocasional": "Hola {nombre}, te escribo de PagoOK. Vi que ya recibiste pagos con PagoOK. "
                 "¿Te está avisando bien de todos tus Yape y Plin?",
    "sin_pagos": "Hola {nombre}, vi que instalaste PagoOK. ¿Te ayudo a dejarlo listo?",
    "inactivo": "Hola {nombre}, te escribo de PagoOK. Vi que tu celular dejó de conectarse con PagoOK. "
                "¿Pasó algo? ¿Te ayudo a reactivarlo?",
}
SIMBOLO = {"PEN": "S/", "USD": "US$"}


def calificar(tiene_equipo: bool, horas_sin_heartbeat: Optional[float], pagos: int, dias: int) -> str:
    """Calificación de uso. Ver el docstring del módulo para la regla completa."""
    if not tiene_equipo or horas_sin_heartbeat is None or horas_sin_heartbeat > DIAS_INACTIVO * 24:
        return "inactivo"
    por_dia = pagos / dias if dias else 0
    if dias >= NECESITA_DIAS and por_dia >= NECESITA_PAGOS_POR_DIA:
        return "necesita"
    if dias >= FRECUENTE_DIAS and por_dia >= FRECUENTE_PAGOS_POR_DIA:
        return "frecuente"
    if pagos >= 1:
        return "ocasional"
    return "sin_pagos"


def saludo(calificacion: str, nombre: Optional[str]) -> str:
    primer = (nombre or "").split()[0] if (nombre or "").split() else ""
    texto = SALUDOS[calificacion].format(nombre=primer)
    return texto.replace("Hola , ", "Hola, ")


def enlace_whatsapp(celular: Optional[str], mensaje: str) -> Optional[str]:
    digitos = re.sub(r"\D", "", celular or "")
    return f"https://wa.me/{digitos}?text={quote(mensaje)}" if digitos else None


# ---------------------------------------------------------------- utilidades

def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _lima(dt: Optional[datetime], formato: str = "%Y-%m-%d %H:%M") -> Optional[str]:
    dt = _utc(dt)
    return dt.astimezone(LIMA).strftime(formato) if dt else None


def _fecha(valor: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def _inicio_dia_lima(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=LIMA).astimezone(timezone.utc)


def _solo_digitos(c: Optional[str]) -> str:
    return re.sub(r"\D", "", c or "")


def formatear_total(totales: dict[str, Decimal]) -> Optional[str]:
    if not totales:
        return None
    return " + ".join(f"{SIMBOLO.get(m, m)} {v:,.2f}" for m, v in sorted(totales.items()))


def acepta_contacto_por_empresa(db: Session) -> Optional[dict[int, bool]]:
    """{empresa_id: acepta_contacto}; None si la columna todavía no existe."""
    try:
        return {i: bool(v) for i, v in db.execute(text("SELECT id, acepta_contacto FROM empresa")).all()}
    except Exception:
        db.rollback()
        return None


def fijar_acepta_contacto(db: Session, empresa_id: int, acepta: bool) -> bool:
    """Guarda la preferencia. False si la columna no existe (falta el SQL)."""
    try:
        db.execute(text("UPDATE empresa SET acepta_contacto = :a WHERE id = :i"), {"a": acepta, "i": empresa_id})
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False


def texto_cuenta(e: Empresa, ahora: Optional[datetime] = None) -> str:
    """'Cortesía', 'Por contrato', 'Prueba · 2 días', 'Vencida', 'Activa', 'Suspendida' (sin
    modificar la empresa: no usa refrescar_estado)."""
    estado = e.estado_cuenta or cuenta_empresa.PRUEBA
    if estado == cuenta_empresa.CORTESIA:
        return "Cortesía"
    if cuenta_empresa.por_contrato(e) and estado != cuenta_empresa.SUSPENDIDA:
        return "Por contrato"
    if estado == cuenta_empresa.PRUEBA:
        dias = cuenta_empresa.dias_restantes(e, ahora)
        if dias == 0:
            return "Vencida"
        return f"Prueba · {dias} día{'s' if dias != 1 else ''}" if dias is not None else "Prueba"
    if estado == cuenta_empresa.ACTIVA and e.plan_hasta is not None:
        return f"Plan hasta {cuenta_empresa.fecha_lima(e.plan_hasta)}"
    return {"activa": "Activa", "vencida": "Vencida", "suspendida": "Suspendida"}.get(estado, estado)


# ---------------------------------------------------------------- cálculo

def _pago_real():
    return (PagoDetectado.tipo == "ingreso", PagoDetectado.es_prueba == False,  # noqa: E712
            PagoDetectado.tipo_incierto == False)  # noqa: E712


def calcular(db: Session, calificacion: Optional[str] = None, rubro: Optional[str] = None,
             desde: Optional[str] = None, hasta: Optional[str] = None,
             ahora: Optional[datetime] = None) -> dict:
    ahora = _utc(ahora) or datetime.now(timezone.utc)
    inicio = ahora - timedelta(days=DIAS_VENTANA)
    calificacion = calificacion if calificacion in ORDEN else None
    rubro = (rubro or "").strip().lower() or None
    f_desde, f_hasta = _fecha(desde), _fecha(hasta)

    prueba = celulares_prueba()
    empresas = [e for e in db.query(Empresa).order_by(Empresa.id).all() if not empresa_excluida(e)]
    ids = [e.id for e in empresas]

    # Dueño (nombre y WhatsApp): la primera membresía activa de dueño.
    duenos: dict[int, Usuario] = {}
    if ids:
        for m, u in (db.query(Membresia, Usuario).join(Usuario, Usuario.id == Membresia.usuario_id)
                     .filter(Membresia.empresa_id.in_(ids), Membresia.rol == "dueno",
                             Membresia.activo == True)  # noqa: E712
                     .order_by(Membresia.id).all()):
            duenos.setdefault(m.empresa_id, u)

    # Equipo: el activo con el heartbeat más reciente.
    equipos: dict[int, tuple] = {}
    n_equipos: dict[int, int] = defaultdict(int)
    if ids:
        for d, a in (db.query(Dispositivo, DeviceEstadoActual)
                     .outerjoin(DeviceEstadoActual, DeviceEstadoActual.dispositivo_id == Dispositivo.id)
                     .filter(Dispositivo.empresa_id.in_(ids), Dispositivo.activo == True)  # noqa: E712
                     .all()):
            n_equipos[d.empresa_id] += 1
            uh = _utc(a.ultimo_heartbeat) if a and a.ultimo_heartbeat else None
            actual = equipos.get(d.empresa_id)
            if actual is None or (uh or datetime.min.replace(tzinfo=timezone.utc)) > \
                    (actual[2] or datetime.min.replace(tzinfo=timezone.utc)):
                equipos[d.empresa_id] = (d, a, uh)

    # Pagos reales en la ventana: cantidad, días (Lima) y total por moneda.
    pagos: dict[int, dict] = defaultdict(lambda: {"n": 0, "dias": set(), "totales": defaultdict(Decimal)})
    if ids:
        for eid, recibido, monto, moneda in (
            db.query(PagoDetectado.empresa_id, PagoDetectado.recibido_en, PagoDetectado.monto, PagoDetectado.moneda)
            .filter(PagoDetectado.empresa_id.in_(ids), PagoDetectado.recibido_en >= inicio.replace(tzinfo=None),
                    *_pago_real()).all()
        ):
            r = _utc(recibido)
            if r is None or r > ahora:
                continue
            p = pagos[eid]
            p["n"] += 1
            p["dias"].add(r.astimezone(LIMA).date())
            p["totales"][moneda or "PEN"] += Decimal(monto or 0)
    ultimo_pago = dict(
        db.query(PagoDetectado.empresa_id, func.max(PagoDetectado.recibido_en))
        .filter(PagoDetectado.empresa_id.in_(ids), *_pago_real())
        .group_by(PagoDetectado.empresa_id).all()
    ) if ids else {}

    contacto = acepta_contacto_por_empresa(db)

    filas = []
    for e in empresas:
        u = duenos.get(e.id)
        if u is not None and _solo_digitos(u.celular) in prueba:
            continue                                       # número de prueba
        eq = equipos.get(e.id)
        d, a, uh = eq if eq else (None, None, None)
        horas = (ahora - uh).total_seconds() / 3600 if uh else None
        p = pagos.get(e.id, {"n": 0, "dias": set(), "totales": {}})
        dias = len(p["dias"])
        cal = calificar(eq is not None, horas, p["n"], dias)
        nombre = u.nombre if u else (e.nombre_comercial or e.razon_social)
        acepta = True if contacto is None else contacto.get(e.id, True)
        mensaje = saludo(cal, nombre)
        filas.append({
            "empresa_id": e.id,
            "nombre": nombre,
            "empresa": e.nombre_comercial or e.razon_social,
            "tipo_empresa": e.tipo_empresa,
            "whatsapp": u.celular if u else None,
            "rubro": e.rubro,
            "rubro_nombre": registro_paises.NOMBRE_RUBRO.get(e.rubro or "", e.rubro) if e.rubro else None,
            "registro_lima": _lima(e.creada_en, "%Y-%m-%d"),
            "_creada": _utc(e.creada_en),
            "marca": (((a.manufacturer if a else None) or (d.manufacturer if d else None) or "").strip().capitalize()
                      or None),
            "modelo": ((a.modelo if a else None) or (d.modelo if d else None)) or None,
            "equipos": n_equipos.get(e.id, 0),
            "ultimo_heartbeat_lima": _lima(uh),
            "calificacion": cal,
            "calificacion_nombre": NOMBRE_CALIFICACION[cal],
            "pagos_reales": p["n"],
            "dias_con_pagos": dias,
            "pagos_por_dia": round(p["n"] / dias, 1) if dias else 0,
            "total_recibido": formatear_total(dict(p["totales"])),
            "ultimo_pago_lima": _lima(ultimo_pago.get(e.id)),
            "acepta_contacto": acepta,
            # zWeb-21: tipo de cuenta (Cortesía la asigna el superadmin desde esta página).
            "estado_cuenta": e.estado_cuenta,
            "cuenta_texto": texto_cuenta(e, ahora),
            "saludo": mensaje if acepta else None,
            "whatsapp_url": enlace_whatsapp(u.celular if u else None, mensaje) if acepta else None,
        })

    # Filtros. El resumen por calificación respeta rubro y fechas, no la calificación.
    if rubro:
        filas = [f for f in filas if (f["rubro"] or "") == rubro]
    if f_desde:
        filas = [f for f in filas if f["_creada"] and f["_creada"] >= _inicio_dia_lima(f_desde)]
    if f_hasta:
        filas = [f for f in filas if f["_creada"] and f["_creada"] < _inicio_dia_lima(f_hasta + timedelta(days=1))]
    resumen = [{"calificacion": c, "nombre": n, "cantidad": sum(1 for f in filas if f["calificacion"] == c)}
               for c, n in CALIFICACIONES]
    if calificacion:
        filas = [f for f in filas if f["calificacion"] == calificacion]
    filas.sort(key=lambda f: (ORDEN[f["calificacion"]], -f["pagos_reales"], (f["nombre"] or "").casefold()))
    for f in filas:
        del f["_creada"]

    return {
        "generado_lima": _lima(ahora),
        "filtros": {"calificacion": calificacion, "rubro": rubro,
                    "desde": f_desde.isoformat() if f_desde else None,
                    "hasta": f_hasta.isoformat() if f_hasta else None},
        "resumen": resumen,
        "total": len(filas),
        "cuentas": filas,
        "calificaciones": [{"clave": c, "nombre": n} for c, n in CALIFICACIONES],
        "rubros": registro_paises.rubros_publicos(),
        "contacto_disponible": contacto is not None,
        "umbrales": {"dias_ventana": DIAS_VENTANA, "dias_inactivo": DIAS_INACTIVO,
                     "necesita_pagos_por_dia": NECESITA_PAGOS_POR_DIA, "necesita_dias": NECESITA_DIAS,
                     "frecuente_pagos_por_dia": FRECUENTE_PAGOS_POR_DIA, "frecuente_dias": FRECUENTE_DIAS},
    }


# ---------------------------------------------------------------- CSV

COLUMNAS_CSV = [
    ("nombre", "Nombre"), ("whatsapp", "WhatsApp"), ("empresa", "Empresa"), ("rubro_nombre", "Rubro"),
    ("registro_lima", "Registro"), ("marca", "Marca"), ("modelo", "Modelo"),
    ("calificacion_nombre", "Calificación"), ("pagos_reales", f"Pagos reales ({DIAS_VENTANA} días)"),
    ("dias_con_pagos", "Días con pagos"), ("pagos_por_dia", "Pagos por día de uso"),
    ("total_recibido", f"Total recibido ({DIAS_VENTANA} días)"), ("ultimo_pago_lima", "Último pago real (Lima)"),
    ("ultimo_heartbeat_lima", "Último heartbeat (Lima)"), ("acepta_contacto", "Acepta contacto"),
]


def _celda(clave: str, fila: dict) -> str:
    valor = fila.get(clave)
    if clave == "whatsapp" and not fila["acepta_contacto"]:
        return "No contactar"
    if valor is True:
        return "sí"
    if valor is False:
        return "no"
    if valor is None:
        return ""
    s = str(valor)
    if clave == "whatsapp":
        return s                          # '+51…' es un número, no una fórmula
    # Evita que Excel interprete una celda como fórmula (inyección CSV).
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def a_csv(datos: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([t for _, t in COLUMNAS_CSV])
    for f in datos["cuentas"]:
        w.writerow([_celda(c, f) for c, _ in COLUMNAS_CSV])
    return "﻿" + buf.getvalue()       # BOM: Excel abre bien las tildes
