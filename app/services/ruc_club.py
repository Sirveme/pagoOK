"""Consulta de RUC con NUESTRA API (padrón del Club de Contadores).

  GET https://club.perusistemas.pro/api/v1/ruc/{ruc}
  Authorization: Bearer $CLUB_RUC_API_KEY

La usa la factura de los planes (/pagar). Sin llave, sin red o sin cuota
devuelve estado "no_disponible" y el cliente escribe sus datos: nunca bloquea
la compra. La llave no se escribe en el log.
"""
from __future__ import annotations

import logging
import os
import threading
import time

import httpx

logger = logging.getLogger("pagook")

_PESOS = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
VIGENCIA_SEG = 3600


def ruc_valido(ruc: str) -> bool:
    """11 dígitos, prefijo de contribuyente y dígito verificador correcto."""
    if not (len(ruc) == 11 and ruc.isascii() and ruc.isdigit() and ruc[:2] in ("10", "15", "16", "17", "20")):
        return False
    resto = 11 - sum(int(d) * p for d, p in zip(ruc, _PESOS)) % 11
    return resto % 10 == int(ruc[10])


def _texto(valor) -> str:
    if isinstance(valor, dict):
        valor = valor.get("descripcion") or valor.get("nombre") or valor.get("codigo")
    texto = str(valor or "").strip()
    return "" if texto in ("-", "--") else texto


def consultar(ruc: str) -> dict:
    """{"estado": "ok", ruc, razon_social, direccion, situacion, condicion} |
    {"estado": "no_figura"} | {"estado": "no_disponible"}"""
    with _lock:
        guardado = _cache.get(ruc)
    if guardado and time.time() - guardado[0] < VIGENCIA_SEG:
        return guardado[1]
    llave = os.getenv("CLUB_RUC_API_KEY", "").strip()
    if not llave:
        logger.warning("CLUB_RUC_API_KEY no configurada: la factura pide los datos a mano")
        return {"estado": "no_disponible"}
    base = os.getenv("CLUB_RUC_API_URL", "").strip() or "https://club.perusistemas.pro/api/v1/ruc"
    try:
        r = httpx.get(f"{base.rstrip('/')}/{ruc}", timeout=6.0,
                      headers={"Authorization": f"Bearer {llave}", "Accept": "application/json"})
        datos = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(f"API de RUC: sin respuesta ({type(exc).__name__})")
        return {"estado": "no_disponible"}
    if r.status_code == 404:
        return {"estado": "no_figura"}
    razon = _texto(datos.get("razon_social"))
    if not razon:
        logger.warning(f"API de RUC: HTTP {r.status_code}")
        return {"estado": "no_disponible"}
    partes = [_texto(datos.get(k)) for k in ("domicilio", "distrito", "provincia", "departamento")]
    salida = {"estado": "ok", "ruc": ruc, "razon_social": razon[:200],
              "direccion": " - ".join(p for p in partes if p)[:200],
              "situacion": _texto(datos.get("estado")), "condicion": _texto(datos.get("condicion"))}
    with _lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[ruc] = (time.time(), salida)
    return salida
