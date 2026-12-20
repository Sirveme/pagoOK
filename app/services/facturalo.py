"""Cliente de Facturalo (facturalo.pro) para el comprobante de los planes.

Emite PERU SISTEMAS PRO EIRL (el emisor lo decide la credencial), con la misma
configuración con la que ya factura su propio software: ítem "ZZ" (servicio) y
afectación "20", exonerado de IGV por Amazonía; el precio es el total.

Variables:
  FACTURALO_API_KEY, FACTURALO_API_SECRET   credencial del emisor
  FACTURALO_BASE_URL                        opcional (https://facturalo.pro)

Las series de PagoOK son fijas (FP50 y BP50) y van siempre: sin serie, Facturalo
numeraría en las de otro producto. Sin tipo_afectacion_igv, saldría gravado.

Facturalo NO rechaza una referencia_externa repetida: quien llama debe buscarla
antes de emitir (app/services/comprobantes_planes.py).
"""
from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal

import httpx

SERIE_FACTURA, SERIE_BOLETA = "FP50", "BP50"
EXONERADO = "20"                        # catálogo 07 de SUNAT (Amazonía)
TIMEOUT = httpx.Timeout(30.0, connect=8.0)


class FacturaloError(Exception):
    """No se pudo completar; el mensaje se puede mostrar en /admin."""


class FacturaloSinConfigurar(FacturaloError):
    pass


def _url(ruta: str) -> str:
    base = os.getenv("FACTURALO_BASE_URL", "").strip() or "https://facturalo.pro"
    return f"{base.rstrip('/')}/api/v1/comprobantes{ruta}"


def _credenciales() -> dict:
    clave = os.getenv("FACTURALO_API_KEY", "").strip()
    secreto = os.getenv("FACTURALO_API_SECRET", "").strip()
    if not (clave and secreto):
        raise FacturaloSinConfigurar("Faltan las variables FACTURALO_API_KEY y FACTURALO_API_SECRET.")
    return {"X-API-Key": clave, "X-API-Secret": secreto}


def _pedir(metodo: str, ruta: str, **kw) -> httpx.Response:
    cabeceras = _credenciales()
    try:
        return httpx.request(metodo, _url(ruta), headers=cabeceras, timeout=TIMEOUT, **kw)
    except httpx.HTTPError as exc:
        raise FacturaloError(f"Sin respuesta de Facturalo ({type(exc).__name__}).") from exc


def _detalle(r: httpx.Response) -> dict:
    try:
        cuerpo = r.json()
    except ValueError:
        return {}
    detalle = cuerpo.get("detail") if isinstance(cuerpo, dict) else None
    return detalle if isinstance(detalle, dict) else {}


def _fallo(r: httpx.Response, accion: str) -> FacturaloError:
    return FacturaloError(f"{accion}: HTTP {r.status_code}. {_detalle(r).get('error') or ''}".strip()[:280])


def _comprobante(r: httpx.Response, accion: str) -> dict:
    try:
        comp = r.json()["comprobante"]
        return {**comp, "id": str(comp["id"])}
    except (ValueError, KeyError, TypeError) as exc:
        raise FacturaloError(f"{accion}: respuesta inesperada de Facturalo.") from exc


def buscar_por_referencia(referencia: str) -> dict | None:
    """El comprobante con esa referencia, o None SOLO si Facturalo respondió
    que no existe. Cualquier duda es FacturaloError: con dudas no se emite."""
    r = _pedir("GET", f"/buscar/referencia/{referencia}")
    if r.status_code == 200:
        return _comprobante(r, "Buscar comprobante")
    if r.status_code == 404 and _detalle(r).get("codigo") == "NOT_FOUND":
        return None
    raise _fallo(r, "No se pudo saber si el comprobante ya existe; no se emitió otro")


def emitir(*, tipo: str, doc: str, nombre: str, direccion: str | None, descripcion: str,
           total: Decimal, referencia: str, fecha_lima: datetime) -> dict:
    """Emite una boleta (DNI) o factura (RUC). Devuelve el comprobante."""
    es_factura = tipo == "factura"
    cuerpo = {
        "tipo_comprobante": "01" if es_factura else "03",
        "serie": SERIE_FACTURA if es_factura else SERIE_BOLETA,
        "cliente": {"tipo_documento": "6" if es_factura else "1", "numero_documento": doc,
                    "razon_social": nombre, "direccion": direccion or None},
        "items": [{"descripcion": descripcion, "cantidad": 1, "unidad_medida": "ZZ",
                   "precio_unitario": float(total), "tipo_afectacion_igv": EXONERADO}],
        "forma_pago": "Contado",
        "fecha_emision": fecha_lima.replace(tzinfo=None, microsecond=0).isoformat(),
        "referencia_externa": referencia,
    }
    r = _pedir("POST", "", json=cuerpo)
    if r.status_code not in (200, 201):
        raise _fallo(r, "Facturalo no emitió el comprobante")
    return _comprobante(r, "Emitir comprobante")


def consultar(comprobante_id: str) -> dict:
    r = _pedir("GET", f"/{comprobante_id}")
    if r.status_code != 200:
        raise _fallo(r, "Consultar comprobante")
    return _comprobante(r, "Consultar comprobante")


def pdf(comprobante_id: str) -> bytes:
    r = _pedir("GET", f"/{comprobante_id}/pdf")
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        raise _fallo(r, "Descargar PDF")
    return r.content
