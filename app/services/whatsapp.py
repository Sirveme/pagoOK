"""Avisos operativos al dueño por WhatsApp (hoy: celular desconectado).

NO duplica el cliente: reutiliza la configuración y el envío del OTP
(app/services/otp.py → WA_ACCESS_TOKEN, WA_PHONE_NUMBER_ID, GRAPH_API_VERSION).
Aquí solo va lo propio de estos avisos: normalizar el celular del dueño y armar
el componente `body` de la plantilla a partir de sus variables.
"""
from __future__ import annotations

import os
import re
import unicodedata

from app.services import otp

# Idioma de las plantillas de alerta (las de Meta se aprueban en este idioma).
IDIOMA = os.getenv("WA_ALERTA_IDIOMA", "es").strip() or "es"


def configurado() -> bool:
    """Hay token y phone id para enviar (misma config que el OTP)."""
    return otp.whatsapp_disponible()


def telefono_e164(texto: str | None) -> str | None:
    """'987 654 321' -> '51987654321'. Acepta ya-internacional (11-15 dígitos).
    None si no parece un celular enviable."""
    n = re.sub(r"\D", "", texto or "")
    if len(n) == 11 and n.startswith("519"):
        n = n[2:]
    if re.fullmatch(r"9\d{8}", n):          # celular peruano local
        return "51" + n
    if re.fullmatch(r"\d{11,15}", n):       # ya en formato internacional
        return n
    return None


def limpiar_variable(texto) -> str:
    """Una variable que Meta acepte: sin saltos de línea, tabulaciones ni
    espacios seguidos (rechaza más de 4), y nunca vacía."""
    t = re.sub(r"\s+", " ", str(texto if texto is not None else ""))
    t = "".join(c for c in t if unicodedata.category(c) != "Cc")
    return t.strip() or "-"


def _componentes(parametros: list[str] | None) -> list[dict]:
    if not parametros:
        return []
    return [{"type": "body", "parameters": [{"type": "text", "text": limpiar_variable(p)} for p in parametros]}]


def enviar_plantilla(destino_e164: str, plantilla: str, parametros: list[str] | None = None) -> bool:
    """Envía una plantilla aprobada con sus variables {{1}}, {{2}}… en el body.
    Delega el POST en el cliente compartido del OTP. False si falta algo."""
    if not (destino_e164 and plantilla):
        return False
    return otp.enviar_plantilla_whatsapp(destino_e164, plantilla, IDIOMA, _componentes(parametros))


def enviar_plantilla_detalle(destino_e164: str, plantilla: str, parametros: list[str] | None = None,
                             idioma: str | None = None) -> dict:
    """Como enviar_plantilla, pero devuelve {"ok", "status", "error", "message_id"}."""
    if not (destino_e164 and plantilla):
        return {"ok": False, "status": None, "error": {"message": "Falta la plantilla o el destino"},
                "message_id": None}
    return otp.enviar_plantilla_whatsapp_detalle(destino_e164, plantilla, idioma or IDIOMA,
                                                 _componentes(parametros))
