"""La tarjeta «Mi plan» del panel y su promoción. Solo presentación: las reglas
de la cuenta están en cuenta_empresa.py y los cobros en cobros.py.

Nada de esto va a la app Android (Google Play): los textos de la app salen de
cuenta_empresa.textos_cuenta().
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from app.api.models_cobro import PlanPagook
from app.api.models_mi_plan import Promocion
from app.services import cuenta_empresa as ce

DIAS_URGENTE = 3            # con 3 días o menos, la tarjeta se destaca y va primero


def hoy_lima(ahora: datetime | None = None) -> date:
    return (ahora or datetime.now(timezone.utc)).astimezone(ce.TZ_LIMA).date()


def promocion_vigente(db: Session, ahora: datetime | None = None) -> dict | None:
    """La activa que está dentro de sus fechas; si hay varias, la más nueva."""
    hoy = hoy_lima(ahora)
    p = (db.query(Promocion).filter(Promocion.activa == True, Promocion.inicio <= hoy,  # noqa: E712
                                    Promocion.fin >= hoy).order_by(Promocion.id.desc()).first())
    return {"texto": p.texto, "imagen": f"/panel/promocion/{p.id}/imagen" if p.imagen_tipo else None} if p else None


def _hasta(fecha: datetime, ahora: datetime) -> str:
    """'18/01'; con el año si falta más de medio año (Plan Sabio)."""
    local = ce._aware(fecha).astimezone(ce.TZ_LIMA)
    return local.strftime("%d/%m/%Y" if (local.date() - hoy_lima(ahora)).days > 180 else "%d/%m")


def tarjeta(db: Session, empresa, ahora: datetime | None = None) -> dict | None:
    """Lo que ve el dueño; None si su panel no muestra «Mi plan»."""
    ahora = ahora or datetime.now(timezone.utc)
    estado = ce.refrescar_estado(db, empresa, ahora)
    if not ce.usa_planes(empresa):
        return None
    motivo = ce.motivo_sin_pago(empresa, estado)
    cuenta = ce.info_cuenta(db, empresa, ahora)
    nota = "Los días que pagues se suman."
    urgente = vencida = False
    if estado == ce.PRUEBA:
        dias = cuenta["dias_restantes"]
        texto = "Prueba gratis" if dias is None else (
            f"Prueba gratis: te {'queda' if dias == 1 else 'quedan'} {dias} {'día' if dias == 1 else 'días'}")
        urgente = dias is not None and dias <= DIAS_URGENTE
    elif estado == ce.ACTIVA and empresa.plan_hasta is not None:
        plan = db.get(PlanPagook, empresa.plan_codigo) if empresa.plan_codigo else None
        texto = f"{'Plan ' + plan.nombre if plan else 'Tu plan'} hasta el {_hasta(empresa.plan_hasta, ahora)}"
        dias = math.ceil((ce._aware(empresa.plan_hasta) - ahora).total_seconds() / 86400)
        if empresa.vuelve_sin_vencimiento:      # al acabarse no pierde nada: sin alarma
            nota = "Los días que pagues se suman. Después, tu cuenta sigue sin vencimiento."
        else:
            urgente = dias <= DIAS_URGENTE
    elif estado == ce.ACTIVA:
        texto = "Activo, sin vencimiento"
    elif estado == ce.VENCIDA:
        texto = "Tu plan venció" if empresa.plan_hasta is not None else "Tu prueba gratis terminó"
        urgente = vencida = True
        nota = "Tus pagos se siguen guardando. El panel está en solo lectura."
    else:
        texto, urgente, vencida = "Tu cuenta está suspendida", True, True
        nota = "Tus pagos se siguen guardando. El panel está en solo lectura."
    if motivo and estado != ce.SUSPENDIDA:
        nota = motivo if vencida or urgente else None
    return {"texto": texto, "nota": nota, "urgente": urgente, "vencida": vencida, "puede_pagar": motivo is None,
            "puede_ampliar": cuenta["puede_ampliar"],
            "promocion": promocion_vigente(db, ahora) if motivo is None else None}
