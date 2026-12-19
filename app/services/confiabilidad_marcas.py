"""Confiabilidad de PagoOK por marca y modelo de celular (zWeb-18), SOLO LECTURA.

Equipos ACTIVOS (Dispositivo.activo y con heartbeat o alta en los últimos 7
días; los archivados/reemplazados quedan fuera) agrupados marca -> modelo, con:

  - equipos y versiones de Android
  - % del tiempo en verde en 7 días: device_estado_historico (1 fila por hora,
    estado que el equipo reportó al cerrar la hora; misma aproximación que
    /admin/testers-metricas). Una hora sin fila cuenta como fuera de verde.
    Para leerlo se muestran además la cobertura (horas con heartbeat / horas de
    la ventana) y el % en verde de las horas que sí reportaron.
    Equipo SIN ninguna fila en la ventana: se aproxima con su estado actual
    (heartbeat + lector) y se marca "aprox."
  - incidentes por equipo y día: zombies (por cantidad) + alarmas de
    dispositivo_incidente en 7 días / equipo-días observados
  - mediana de recuperación: cerrada_en - ocurrido_en de los incidentes cerrados
  - causas más frecuentes de los incidentes (dispositivo_incidente.causa)
  - motivos de cierre de la app: el campo ultimas_salidas del heartbeat sigue
    apagado en la app y el servidor no lo guarda -> "sin datos"
  - nivel sugerido (nivel_sugerido(), umbrales abajo)

Sin la cuenta de revisión de Google ni empresas demo (check para incluirlas).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.admin.models import Empresa
from app.api.models_device import DeviceEstadoActual, DeviceEstadoHistorico
from app.api.models_webhook import Dispositivo
from app.services.metricas_testers import empresa_excluida, percentil

LIMA = timezone(timedelta(hours=-5))
DIAS_VENTANA = 7

# ---- Nivel sugerido: umbrales (se muestran en la página) ----------------------
NIVEL_MIN_EQUIPOS = 3              # menos equipos: pocos datos
NIVEL_MIN_DIAS = 3                 # días distintos con datos en la ventana
NIVEL_VERDE_RECOMENDADO = 98.0     # % en verde para 🟢
NIVEL_VERDE_COMPATIBLE = 90.0      # % en verde para 🟡 (por debajo: 🔴)
NIVEL_INCIDENTES_MAX_RECOMENDADO = 0.1   # incidentes por equipo y día para 🟢 (1 cada 10 días)

NIVELES = {
    "recomendado": ("🟢", "Recomendado"),
    "compatible": ("🟡", "Compatible con ajustes"),
    "problemas": ("🔴", "Con problemas"),
    "sin_probar": ("⚪", "Sin probar"),
}

CAUSAS = {"lector_desconectado": "lector desconectado", "sin_permiso": "sin permiso de notificaciones",
          None: "sin causa informada"}


def nivel_sugerido(equipos: int, dias: int, verde_pct: Optional[float],
                   incidentes_por_equipo_dia: Optional[float]) -> dict:
    """Regla documentada (en este orden):
      ⚪ sin_probar   < NIVEL_MIN_EQUIPOS equipos, < NIVEL_MIN_DIAS días o sin % en verde
      🟢 recomendado  ≥ 98 % en verde y ≤ 0,1 incidentes por equipo y día
      🟡 compatible   ≥ 90 % en verde (o ≥ 98 % con más incidentes)
      🔴 problemas    < 90 % en verde
    """
    if verde_pct is None or equipos < NIVEL_MIN_EQUIPOS or dias < NIVEL_MIN_DIAS:
        clave = "sin_probar"
        razon = (f"pocos datos: {equipos} equipo(s), {dias} día(s); se necesitan "
                 f"≥ {NIVEL_MIN_EQUIPOS} equipos y ≥ {NIVEL_MIN_DIAS} días")
    elif verde_pct >= NIVEL_VERDE_RECOMENDADO and (incidentes_por_equipo_dia or 0) <= NIVEL_INCIDENTES_MAX_RECOMENDADO:
        clave, razon = "recomendado", f"{verde_pct} % en verde y pocos incidentes"
    elif verde_pct >= NIVEL_VERDE_COMPATIBLE:
        clave = "compatible"
        razon = (f"{verde_pct} % en verde" if verde_pct < NIVEL_VERDE_RECOMENDADO
                 else f"{verde_pct} % en verde, pero {incidentes_por_equipo_dia} incidentes por equipo y día")
    else:
        clave, razon = "problemas", f"solo {verde_pct} % en verde"
    icono, texto = NIVELES[clave]
    return {"clave": clave, "icono": icono, "texto": texto, "razon": razon}


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _clave_version(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in str(v).split("."))


def calcular(db: Session, incluir_prueba: bool = False, ahora: Optional[datetime] = None) -> dict:
    from app.api.router_device import _conteo_no_reconocido, _estado_unico  # import local: evita ciclo
    from app.services.incidentes import fmt_duracion, fmt_lima

    ahora = _utc(ahora) or datetime.now(timezone.utc)
    desde = ahora - timedelta(days=DIAS_VENTANA)

    filas = (
        db.query(Dispositivo, Empresa, DeviceEstadoActual)
        .join(Empresa, Empresa.id == Dispositivo.empresa_id)
        .outerjoin(DeviceEstadoActual, DeviceEstadoActual.dispositivo_id == Dispositivo.id)
        .filter(Dispositivo.activo == True)  # noqa: E712  (archivados/reemplazados fuera)
        .all()
    )
    excluidos = 0
    activos = []
    for d, e, a in filas:
        if not incluir_prueba and empresa_excluida(e):
            excluidos += 1
            continue
        referencia = (_utc(a.ultimo_heartbeat) if a else None) or _utc(d.creado_en)
        if referencia is None or referencia < desde:
            continue                                     # inactivo: sin heartbeat en 7 días
        activos.append((d, e, a))
    ids = [d.id for d, _, _ in activos]

    # Histórico por hora: horas en verde, horas con dato y días con dato.
    horas: dict[int, dict] = defaultdict(lambda: {"verde": 0, "con_dato": 0, "dias": set()})
    if ids:
        for did, hora, est in (
            db.query(DeviceEstadoHistorico.dispositivo_id, DeviceEstadoHistorico.hora_inicio,
                     DeviceEstadoHistorico.estado_predominante)
            .filter(DeviceEstadoHistorico.dispositivo_id.in_(ids),
                    DeviceEstadoHistorico.hora_inicio >= desde - timedelta(hours=1)).all()
        ):
            h = _utc(hora)
            if h is None or h < desde or h >= ahora:
                continue
            horas[did]["con_dato"] += 1
            horas[did]["dias"].add(h.astimezone(LIMA).date())
            if est == "verde":
                horas[did]["verde"] += 1

    # Incidentes en la ventana.
    incid: dict[int, list] = defaultdict(list)
    incidentes_disponibles = True
    if ids:
        from app.api.models_incidente import DispositivoIncidente as I
        try:
            for i in db.query(I).filter(I.dispositivo_id.in_(ids), I.ocurrido_en >= desde).all():
                incid[i.dispositivo_id].append(i)
        except Exception:
            db.rollback()
            incidentes_disponibles = False

    no_rec = _conteo_no_reconocido(db, ids)

    equipos = []
    for d, e, a in activos:
        creado = _utc(d.creado_en) or desde
        esperadas = int(min(DIAS_VENTANA * 24, (ahora - max(creado, desde)).total_seconds() / 3600))
        h = horas.get(d.id, {"verde": 0, "con_dato": 0, "dias": set()})
        uh = _utc(a.ultimo_heartbeat) if a else None
        minutos = (ahora - uh).total_seconds() / 60 if uh else None
        estado, motivo = _estado_unico(minutos, a.estado if a else None,
                                       a.listener_conectado if a else None, no_rec.get(d.id, 0))
        aprox = False
        if esperadas < 1:
            verde = None
        elif h["con_dato"]:
            verde = round(min(100.0, 100.0 * h["verde"] / esperadas), 1)
        elif uh is not None:
            verde, aprox = (100.0 if estado == "verde" else 0.0), True   # sin histórico: estado actual
        else:
            verde = None
        lista = incid.get(d.id, [])
        zombies = sum((i.cantidad or 1) for i in lista if i.tipo == "zombie")
        alarmas = sum(1 for i in lista if i.tipo == "alarma")
        recuperaciones = [(_utc(i.cerrada_en) - _utc(i.ocurrido_en)).total_seconds()
                          for i in lista if i.cerrada_en is not None and i.ocurrido_en is not None]
        equipos.append({
            "dispositivo_id": d.id,
            "nombre": d.nombre_visible(a),
            "empresa": e.nombre_comercial or e.razon_social,
            "marca": ((a.manufacturer if a else None) or d.manufacturer or "").strip().capitalize() or "Sin marca",
            "modelo": ((a.modelo if a else None) or d.modelo or "").strip() or "Sin modelo",
            "android": (a.android_version if a else None) or d.android_version or None,
            "app_version": (a.app_version if a else None) or d.app_version or None,
            "verde_pct": verde,
            "verde_aprox": aprox,
            "horas_esperadas": max(esperadas, 0),
            "horas_con_dato": h["con_dato"],
            "horas_verde": h["verde"],
            "cobertura_pct": round(min(100.0, 100.0 * h["con_dato"] / esperadas), 1) if esperadas >= 1 else None,
            "dias_con_datos": len(h["dias"]) or (1 if aprox else 0),
            "zombies": zombies,
            "alarmas": alarmas,
            "estado": estado,
            "motivo_estado": motivo,
            "ultimo_heartbeat_lima": fmt_lima(uh),
            "_dias": h["dias"] or ({ahora.astimezone(LIMA).date()} if aprox else set()),
            "_recuperaciones": recuperaciones,
            "_causas": [i.causa for i in lista],
        })

    def resumen(lista: list[dict]) -> dict:
        con_pct = [x for x in lista if x["verde_pct"] is not None and x["horas_esperadas"]]
        peso = sum(x["horas_esperadas"] for x in con_pct)
        verde = round(sum(x["verde_pct"] * x["horas_esperadas"] for x in con_pct) / peso, 1) if peso else None
        dias = len(set().union(*[x["_dias"] for x in lista])) if lista else 0
        con_dato = sum(x["horas_con_dato"] for x in lista)
        esperadas = sum(x["horas_esperadas"] for x in lista)
        equipo_dias = sum(x["horas_esperadas"] for x in lista) / 24
        total_inc = sum(x["zombies"] + x["alarmas"] for x in lista)
        por_dia = round(total_inc / equipo_dias, 2) if equipo_dias and incidentes_disponibles else None
        rec = [s for x in lista for s in x["_recuperaciones"]]
        mediana = percentil(rec, 0.5)
        causas = Counter(c for x in lista for c in x["_causas"])
        androids = sorted({x["android"] for x in lista if x["android"]}, key=_clave_version)
        return {
            "equipos": len(lista),
            "androids": androids,
            "verde_pct": verde,
            "verde_aprox": any(x["verde_aprox"] for x in con_pct),
            # Para leer el % en verde: cuántas horas tuvieron heartbeat y, de ellas, cuántas en verde.
            "cobertura_pct": round(min(100.0, 100.0 * con_dato / esperadas), 1) if esperadas else None,
            "verde_reportado_pct": round(100.0 * sum(x["horas_verde"] for x in lista) / con_dato, 1) if con_dato else None,
            "dias_con_datos": dias,
            "zombies": sum(x["zombies"] for x in lista),
            "alarmas": sum(x["alarmas"] for x in lista),
            "incidentes_por_equipo_dia": por_dia,
            "recuperacion_mediana_s": round(mediana) if mediana is not None else None,
            "recuperacion_mediana": fmt_duracion(mediana) if mediana is not None else None,
            "causas": [{"causa": CAUSAS.get(c, c), "veces": n} for c, n in causas.most_common(3)],
            "motivos_cierre": None,          # ultimas_salidas: la app aún no lo envía
            "nivel": nivel_sugerido(len(lista), dias, verde, por_dia),
        }

    por_marca: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for x in equipos:
        por_marca[x["marca"]][x["modelo"]].append(x)

    marcas = []
    for marca, modelos in por_marca.items():
        todos = [x for lista in modelos.values() for x in lista]
        filas_modelo = []
        for modelo, lista in modelos.items():
            lista.sort(key=lambda x: ((x["empresa"] or "").casefold(), x["dispositivo_id"]))
            filas_modelo.append({"modelo": modelo, **resumen(lista),
                                 "dispositivos": [{k: v for k, v in x.items() if not k.startswith("_")}
                                                  for x in lista]})
        filas_modelo.sort(key=lambda m: (-m["equipos"], m["modelo"].casefold()))
        marcas.append({"marca": marca, **resumen(todos), "modelos": filas_modelo})
    marcas.sort(key=lambda m: (-m["equipos"], m["marca"].casefold()))

    return {
        "generado_lima": fmt_lima(ahora),
        "dias_ventana": DIAS_VENTANA,
        "total_equipos": len(equipos),
        "excluidos_prueba": excluidos,
        "incluir_prueba": incluir_prueba,
        "incidentes_disponibles": incidentes_disponibles,
        "marcas": marcas,
        "umbrales": {
            "min_equipos": NIVEL_MIN_EQUIPOS, "min_dias": NIVEL_MIN_DIAS,
            "verde_recomendado": NIVEL_VERDE_RECOMENDADO, "verde_compatible": NIVEL_VERDE_COMPATIBLE,
            "incidentes_max_recomendado": NIVEL_INCIDENTES_MAX_RECOMENDADO,
        },
        "niveles": {k: {"icono": i, "texto": t} for k, (i, t) in NIVELES.items()},
    }
