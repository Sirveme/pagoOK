"""Lo que muestra /pagar además de la orden (zWeb-24). Solo presentación: los
cobros están en cobros.py y aquí nada los modifica.

Archivos que pone Duilio en static/pagar/ (si falta uno, la página no se rompe):
  escena-mototaxi.jpg   escena-taxi.jpg   escena-bodega.jpg    (o .webp, que se prefiere)
  audio-mototaxi.mp3    audio-taxi.mp3    audio-bodega.mp3
  testimonio.json       {"frase": "...", "nombre": "...", "rubro": "...", "distrito": "...",
                         "foto": "testimonio.jpg"}     (foto opcional)
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.admin.models import Empresa
from app.api.models_cobro import PAGADA, OrdenPago, PlanPagook
from app.api.models_multiempresa import Membresia, Usuario
from app.services import cobros, cuenta_empresa
from app.services.embudo_testers import celulares_prueba
from app.services.metricas_testers import slugs_excluidos

logger = logging.getLogger("pagook")

CARPETA = Path("static/pagar")
PLAN_DESTACADO = "ok"
MIN_NEGOCIOS = 10                       # con menos, la prueba social no se muestra
MIN_VENTAS_MAS_ELEGIDO = 20             # ventas reales del Plan OK para decir «el más elegido»
ESCENAS = (
    ("mototaxi", "Yape, 7 soles, de Luis Pérez"),
    ("taxi", "Plin, 15 soles, de María Torres"),
    ("bodega", "Yape, S/ 3.50 de Carlos Mendoza"),
)


# =============================================================
# Planes
# =============================================================

def duracion(dias: int) -> str:
    return {7: "1 semana", 30: "1 mes", 365: "1 año"}.get(dias, f"{dias} días")


def _ahorro(plan: PlanPagook, por_codigo: dict[str, PlanPagook]) -> str | None:
    """Sale de los precios de la base: si cambian, la frase cambia o desaparece."""
    flash, ok = por_codigo.get("flash"), por_codigo.get("ok")
    if plan.codigo == "ok" and flash and (flash.dias, plan.dias) == (7, 30):
        por_semanas = flash.precio * 4
        if por_semanas > plan.precio:
            return f"No pagues {cobros.soles(por_semanas)}, ahórrate {cobros.soles(por_semanas - plan.precio)}"
    if plan.codigo == "sabio" and ok and ok.precio > 0 and (ok.dias, plan.dias) == (30, 365):
        meses = int((ok.precio * 12 - plan.precio) / ok.precio)
        if meses >= 1:
            return f"Te ahorras {meses} {'mes' if meses == 1 else 'meses'}"
    return None


def tarjetas(planes: list[PlanPagook]) -> list[dict]:
    por_codigo = {p.codigo: p for p in planes}
    return [{"codigo": p.codigo, "nombre": p.nombre, "dias": p.dias, "precio": p.precio,
             "exige_comprobante": p.exige_comprobante, "duracion": duracion(p.dias),
             "ahorro": _ahorro(p, por_codigo)} for p in planes]


# =============================================================
# Fotos, audios y testimonio
# =============================================================

def _archivo(*nombres: str) -> str | None:
    return next((f"/static/pagar/{n}" for n in nombres if (CARPETA / n).is_file()), None)


def escenas() -> list[dict]:
    return [{"clave": clave, "frase": frase,
             "foto": _archivo(f"escena-{clave}.webp", f"escena-{clave}.jpg"),
             "audio": _archivo(f"audio-{clave}.mp3")} for clave, frase in ESCENAS]


def testimonio() -> dict | None:
    """None si no hay ninguno cargado o le falta un dato."""
    try:
        datos = json.loads((CARPETA / "testimonio.json").read_text(encoding="utf-8-sig"))
        salida = {c: str(datos.get(c) or "").strip() for c in ("frase", "nombre", "rubro", "distrito", "foto")}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning(f"/pagar: testimonio.json no se puede leer ({type(exc).__name__})")
        return None
    if not all(salida[c] for c in ("frase", "nombre", "rubro", "distrito")):
        logger.warning("/pagar: a testimonio.json le falta frase, nombre, rubro o distrito")
        return None
    salida["foto"] = _archivo(Path(salida["foto"]).name) if salida["foto"] else None
    return salida


# =============================================================
# Prueba social
# =============================================================

def _es_cliente_real() -> tuple:
    """Filtros sobre Empresa. Quedan fuera: cortesía, cobro por contrato, internas, archivadas, demo y revisión, los
    números de CELULARES_PRUEBA y las empresas de Duilio (las que tienen el
    mismo dueño que perusistemas)."""
    duenos_principal = (
        select(Membresia.usuario_id).join(Empresa, Empresa.id == Membresia.empresa_id)
        .where(Membresia.rol == "dueno", func.lower(Empresa.slug) == cuenta_empresa.SLUG_PRINCIPAL))
    propias = (
        select(Membresia.empresa_id).join(Usuario, Usuario.id == Membresia.usuario_id)
        .where(Membresia.rol == "dueno",
               or_(Usuario.id.in_(duenos_principal), Usuario.celular.in_([f"+{c}" for c in celulares_prueba()]))))
    return (Empresa.estado_cuenta != cuenta_empresa.CORTESIA,
            Empresa.cobro_contrato == False,  # noqa: E712
            Empresa.es_interna == False,  # noqa: E712
            Empresa.archivada_en.is_(None),
            Empresa.es_cuenta_revision == False,  # noqa: E712
            func.lower(Empresa.slug).notin_(slugs_excluidos()),
            Empresa.id.notin_(propias))


def negocios_activos(db: Session, ahora: datetime | None = None) -> int:
    """Empresas reales con plan pagado o prueba vigentes (las activadas a mano
    no tienen plan pagado: no cuentan)."""
    ahora = ahora or datetime.now(timezone.utc)
    return db.query(func.count(Empresa.id)).filter(
        or_(and_(Empresa.estado_cuenta == cuenta_empresa.PRUEBA, Empresa.prueba_fin > ahora),
            and_(Empresa.estado_cuenta == cuenta_empresa.ACTIVA, Empresa.plan_hasta > ahora)),
        Empresa.activa == True,  # noqa: E712
        *_es_cliente_real(),
    ).scalar()


def prueba_social(db: Session) -> int | None:
    n = negocios_activos(db)
    return n if n >= MIN_NEGOCIOS else None


def insignia(db: Session) -> str:
    """La del Plan OK. «EL MÁS ELEGIDO» solo si es verdad: más ventas pagadas
    que cualquier otro plan (un empate no basta) y al menos
    MIN_VENTAS_MAS_ELEGIDO. Las de empresas ya eliminadas no cuentan: no se
    puede saber de quién eran."""
    ventas = dict(
        db.query(OrdenPago.plan_codigo, func.count(OrdenPago.id))
        .join(Empresa, Empresa.id == OrdenPago.empresa_id)
        .filter(OrdenPago.estado == PAGADA, *_es_cliente_real())
        .group_by(OrdenPago.plan_codigo).all())
    ok = ventas.pop(PLAN_DESTACADO, 0)
    gana = ok >= MIN_VENTAS_MAS_ELEGIDO and ok > max(ventas.values(), default=0)
    return "★ EL MÁS ELEGIDO" if gana else "★ RECOMENDADO"


# =============================================================
# Pago validado
# =============================================================

def primer_nombre(db: Session, orden: OrdenPago) -> str:
    """Del dueño que compró; si no está, del comprador de la boleta."""
    usuario = db.get(Usuario, orden.usuario_id) if orden.usuario_id else None
    for texto in (usuario.nombre if usuario else None,
                  orden.cpe_nombre if orden.cpe_tipo == cobros.BOLETA else None, orden.titular):
        palabra = ((texto or "").split() or [""])[0]
        if len(palabra) >= 2 and palabra.isalpha():
            return palabra.capitalize()
    return ""


def texto_sunat(orden: OrdenPago) -> str:
    """El estado real que informó Facturalo (cpe_sunat)."""
    return {"aceptado": "Aceptada por SUNAT", "aceptado_con_observaciones": "Aceptada por SUNAT",
            "rechazado": "Rechazada por SUNAT: escríbenos", "anulado": "Anulada",
            }.get(orden.cpe_sunat or "", "En camino a SUNAT")


def datos_validado(db: Session, orden: OrdenPago) -> dict:
    """Para la pantalla «Pago validado» del dueño."""
    ok = db.get(PlanPagook, PLAN_DESTACADO) if orden.plan_codigo == "flash" else None
    return {"nombre": primer_nombre(db, orden), "sunat": texto_sunat(orden),
            "mejora": {"nombre": ok.nombre, "duracion": duracion(ok.dias), "precio": ok.precio}
            if ok is not None and ok.activo else None}
