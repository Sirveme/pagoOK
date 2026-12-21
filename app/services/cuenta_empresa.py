"""Estado de la cuenta de una empresa: prueba (7 + 15 días), activa, vencida,
suspendida.

- Sin cron: el paso de 'prueba' a 'vencida' es PEREZOSO, ocurre al leer la
  empresa (refrescar_estado), cuando prueba_fin ya pasó.
- perusistemas es SIEMPRE 'activa'.
- Con la cuenta vencida (o suspendida) la captura SIGUE funcionando y los
  pagos se guardan: aquí solo se decide qué queda en solo lectura.
- Planes pagados (zWeb-23): `plan_hasta` es el vencimiento del plan y también es
  perezoso. El pago lo valida app/services/cobros.py, que llama a sumar_plan().
  Una cuenta 'activa' con plan_hasta vacío la activó Duilio a mano
  (scripts/gestion_empresas.py) y no vence. Puede comprar días igual; al
  acabarse vuelve a «sin vencimiento» (vuelve_sin_vencimiento), no se bloquea.
- Cobro por contrato (empresa.cobro_contrato, /admin/cuentas): se cobra por su
  propio proyecto. Nunca vence por plan; solo se puede suspender a mano.
- Los textos de textos_cuenta() también los muestra la app Android: NUNCA
  llevan precio ni enlace de pago (política de Google Play).
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

PRUEBA = "prueba"
ACTIVA = "activa"
VENCIDA = "vencida"
SUSPENDIDA = "suspendida"
# zWeb-21: cuenta de cortesía (familia, testers de la prueba cerrada). No vence,
# no tiene contador de días ni ningún aviso de pago. Solo la asigna el
# superadmin (/admin/testers-uso). Hacia la app y el panel se informa como
# "activa" (+ cortesia=true): así las versiones actuales de la app, que no
# conocen este estado, no muestran contador ni aviso.
CORTESIA = "cortesia"
ESTADOS = (PRUEBA, ACTIVA, VENCIDA, SUSPENDIDA, CORTESIA)

# Estados en los que el panel queda en solo lectura, la consulta responde 402
# y los webhooks se retienen en cola.
ESTADOS_BLOQUEADOS = (VENCIDA, SUSPENDIDA)

DIAS_PRUEBA = 7
DIAS_AMPLIACION = 15
DIAS_AVISO_AMPLIAR = 2
SLUG_PRINCIPAL = "perusistemas"
TZ_LIMA = ZoneInfo("America/Lima")


class CuentaError(Exception):
    """Operación no permitida sobre la cuenta (409 con motivo legible)."""


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def es_principal(empresa) -> bool:
    return (empresa.slug or "").lower() == SLUG_PRINCIPAL


# PagoOK Demo: la demostración de la ficha de Google Play. No ve Pagar.
SLUGS_DEMO_FIJOS = {"demo-revision"}


def es_demo(empresa) -> bool:
    return (empresa.slug or "").lower() in SLUGS_DEMO_FIJOS


def nunca_vence(empresa) -> bool:
    """Cuentas que siempre están activas: perusistemas, la cuenta de revisión
    de Google Play (es_cuenta_revision) y PagoOK Demo."""
    return es_principal(empresa) or bool(getattr(empresa, "es_cuenta_revision", False)) or es_demo(empresa)


def archivada(empresa) -> bool:
    return getattr(empresa, "archivada_en", None) is not None


def archivar(empresa, si: bool, ahora: datetime | None = None) -> None:
    """Archivar no borra nada: corta el acceso y la saca de las cifras. Se recupera tal cual."""
    if si and (es_principal(empresa) or bool(getattr(empresa, "es_cuenta_revision", False))):
        raise CuentaError("Esta cuenta no se puede archivar.")
    if si and not archivada(empresa):
        empresa.archivada_en = ahora or datetime.now(timezone.utc)
    elif not si:
        empresa.archivada_en = None


def por_contrato(empresa) -> bool:
    return bool(getattr(empresa, "cobro_contrato", False))


def dias_prueba_independiente() -> int:
    """Prueba de los independientes que se registran desde la app (zWeb-14).
    PRUEBA_DIAS_INDEPENDIENTE (default 14, entre 1 y 90). La ampliación única de
    +15 días sigue igual para todos (ampliar_prueba)."""
    try:
        dias = int(os.getenv("PRUEBA_DIAS_INDEPENDIENTE", "14").strip())
    except ValueError:
        dias = 14
    return min(max(dias, 1), 90)


def iniciar_prueba(empresa, ahora: datetime | None = None, dias: int = DIAS_PRUEBA) -> None:
    """Deja una empresa nueva en prueba (7 días salvo que se indique otra cosa)."""
    ahora = ahora or _ahora()
    empresa.estado_cuenta = PRUEBA
    empresa.prueba_inicio = ahora
    empresa.prueba_fin = ahora + timedelta(days=dias)
    empresa.prueba_ampliada = False
    empresa.plan_hasta = None
    empresa.vuelve_sin_vencimiento = False


def refrescar_estado(db: Session | None, empresa, ahora: datetime | None = None) -> str:
    """Estado efectivo. Si la prueba ya terminó, la marca 'vencida' (y hace
    commit si se pasa `db`). perusistemas siempre queda 'activa', y el cobro por
    contrato nunca vence."""
    ahora = ahora or _ahora()
    estado = empresa.estado_cuenta or PRUEBA
    if nunca_vence(empresa) or (por_contrato(empresa) and estado in (PRUEBA, ACTIVA, VENCIDA)):
        if empresa.estado_cuenta != ACTIVA:
            empresa.estado_cuenta = ACTIVA
            if db is not None:
                db.commit()
        return ACTIVA
    fin = _aware(empresa.prueba_fin)
    hasta = _aware(empresa.plan_hasta)
    if estado == ACTIVA and hasta is not None and hasta < ahora and empresa.vuelve_sin_vencimiento:
        activar(empresa)
        if db is not None:
            db.commit()
        return ACTIVA
    if (estado == PRUEBA and fin is not None and fin < ahora) or (
            estado == ACTIVA and hasta is not None and hasta < ahora):
        empresa.estado_cuenta = VENCIDA
        if db is not None:
            db.commit()
        return VENCIDA
    return estado


def esta_bloqueada(db: Session | None, empresa, ahora: datetime | None = None) -> bool:
    return refrescar_estado(db, empresa, ahora) in ESTADOS_BLOQUEADOS


def dias_restantes(empresa, ahora: datetime | None = None) -> int | None:
    """Días que le quedan a la prueba (redondeo hacia arriba, mínimo 0).
    0 si ya venció; None si la cuenta no está en prueba (activa, suspendida)."""
    estado = empresa.estado_cuenta or PRUEBA
    if estado == VENCIDA:
        return 0
    if estado != PRUEBA or empresa.prueba_fin is None:
        return None
    segundos = (_aware(empresa.prueba_fin) - (ahora or _ahora())).total_seconds()
    return max(0, math.ceil(segundos / 86400))


def info_cuenta(db: Session | None, empresa, ahora: datetime | None = None) -> dict:
    """Bloque `cuenta` del heartbeat y del panel."""
    estado = refrescar_estado(db, empresa, ahora)
    if estado == CORTESIA:
        return {"estado": ACTIVA, "dias_restantes": None, "puede_ampliar": False, "cortesia": True}
    if estado == ACTIVA and por_contrato(empresa):
        return {"estado": ACTIVA, "dias_restantes": None, "puede_ampliar": False}
    dias = dias_restantes(empresa, ahora)
    return {
        **textos_cuenta(empresa, estado),
        "estado": estado,
        "dias_restantes": dias,
        "puede_ampliar": bool(
            estado == PRUEBA
            and not empresa.prueba_ampliada
            and dias is not None
            and dias <= DIAS_AVISO_AMPLIAR
        ),
    }


def fecha_lima(dt: datetime) -> str:
    return _aware(dt).astimezone(TZ_LIMA).strftime("%d/%m/%Y")


def textos_cuenta(empresa, estado: str) -> dict:
    """Vencimiento y texto del plan, para el panel y la app. Sin precio, sin
    botón y sin enlace: la app de Google Play no puede ofrecer el pago.
    Solo con plan pagado o cuenta vencida; el resto del bloque no cambia."""
    if estado == ACTIVA and empresa.plan_hasta is not None:
        hasta = fecha_lima(empresa.plan_hasta)
        return {"activa_hasta": hasta, "texto": f"Tu plan está activo hasta el {hasta}."}
    if estado == VENCIDA:
        que = "Tu plan terminó." if empresa.plan_hasta is not None else "Tu prueba terminó."
        return {"texto": f"{que} Tu plan se gestiona en tu cuenta de PagoOK."}
    return {}


def usa_planes(empresa) -> bool:
    """¿Su panel muestra «Mi plan»? False para quien nunca paga un plan: cortesía,
    cobro por contrato, perusistemas y la cuenta de revisión de Google."""
    return not (nunca_vence(empresa) or por_contrato(empresa) or (empresa.estado_cuenta or PRUEBA) == CORTESIA)


def motivo_sin_pago(empresa, estado: str | None = None) -> str | None:
    """Por qué esta cuenta NO puede comprar un plan; None si puede (y entonces
    su dueño ve el botón Pagar). Una cuenta activa sin vencimiento SÍ puede."""
    estado = estado or empresa.estado_cuenta or PRUEBA
    if not usa_planes(empresa) or estado == CORTESIA:
        return "Tu cuenta no necesita un plan."
    if estado == SUSPENDIDA:
        return "La cuenta está suspendida. Escríbenos para revisarla."
    if (empresa.pais_codigo or "").strip().upper() != "PE":
        return "Por ahora los planes se pagan con Yape o Plin, solo en Perú. Escríbenos para activar tu cuenta."
    return None


def sumar_plan(empresa, plan_codigo: str, dias: int, ahora: datetime | None = None) -> datetime:
    """Suma los días a lo que le quede (plan vigente o prueba gratis) y deja la
    cuenta activa. Vence al terminar ese día en Lima. Sin vencimiento: cuentan
    desde hoy y al acabarse vuelve a no vencer. No hace commit."""
    ahora = ahora or _ahora()
    refrescar_estado(None, empresa, ahora)      # si sus días ya se acabaron, parte de ahí
    if empresa.estado_cuenta == ACTIVA and empresa.plan_hasta is None:
        empresa.vuelve_sin_vencimiento = True
    fin = _aware(empresa.prueba_fin if (empresa.estado_cuenta or PRUEBA) == PRUEBA else empresa.plan_hasta)
    base = fin if fin is not None and fin > ahora else ahora
    dia = (base + timedelta(days=dias)).astimezone(TZ_LIMA)
    empresa.plan_hasta = dia.replace(hour=23, minute=59, second=59, microsecond=0).astimezone(timezone.utc)
    empresa.plan_codigo = plan_codigo
    empresa.estado_cuenta = ACTIVA
    return empresa.plan_hasta


def ampliar_prueba(db: Session, empresa, ahora: datetime | None = None) -> dict:
    """+15 días, una sola vez, solo en prueba. CuentaError (-> 409) si no."""
    estado = refrescar_estado(db, empresa, ahora)
    if estado == VENCIDA:
        raise CuentaError("La prueba ya venció; ya no se puede ampliar. Escríbenos para activar tu cuenta.")
    if estado != PRUEBA:
        raise CuentaError("La cuenta no está en periodo de prueba.")
    if empresa.prueba_ampliada:
        raise CuentaError("La prueba ya fue ampliada una vez.")
    empresa.prueba_fin = _aware(empresa.prueba_fin) + timedelta(days=DIAS_AMPLIACION)
    empresa.prueba_ampliada = True
    db.commit()
    return info_cuenta(db, empresa, ahora)


def activar(empresa) -> None:
    """Activación a mano: sin vencimiento."""
    empresa.estado_cuenta = ACTIVA
    empresa.prueba_fin = None
    empresa.plan_hasta = None
    empresa.plan_codigo = None
    empresa.vuelve_sin_vencimiento = False


def poner_contrato(empresa, si: bool) -> None:
    """Interruptor «Cobro por contrato» de /admin/cuentas. Al apagarlo, la cuenta
    sigue activa y sin vencimiento: nadie se queda sin servicio de golpe."""
    if nunca_vence(empresa):
        raise CuentaError("Esta cuenta siempre está activa; no necesita cobro por contrato.")
    if si and empresa.estado_cuenta == CORTESIA:
        raise CuentaError("Es una cuenta de cortesía. Quítale la cortesía primero.")
    if si and empresa.estado_cuenta != SUSPENDIDA:
        activar(empresa)
    empresa.cobro_contrato = si


def dar_cortesia(empresa) -> None:
    """Cuenta de cortesía: sin vencimiento, sin contador y sin avisos de pago."""
    if nunca_vence(empresa):
        raise CuentaError("Esta cuenta siempre está activa; no necesita cortesía.")
    if por_contrato(empresa):
        raise CuentaError("Esta empresa se cobra por contrato. Apaga eso primero en /admin/cuentas.")
    empresa.estado_cuenta = CORTESIA
    empresa.plan_hasta = None
    empresa.vuelve_sin_vencimiento = False
    empresa.prueba_fin = None


def quitar_cortesia(empresa, ahora: datetime | None = None) -> None:
    """Vuelve a una prueba nueva de DIAS_PRUEBA días (no la deja vencida de golpe)."""
    if (empresa.estado_cuenta or "") != CORTESIA:
        raise CuentaError("La cuenta no es de cortesía.")
    iniciar_prueba(empresa, ahora)


def suspender(empresa) -> None:
    if nunca_vence(empresa):
        raise CuentaError("Esta cuenta siempre está activa; no se puede suspender.")
    empresa.estado_cuenta = SUSPENDIDA
