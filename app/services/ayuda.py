"""Ayuda por WhatsApp: el número de soporte de PagoOK y el mensaje ya escrito.

El número sale de PAGOOK_AYUDA_WHATSAPP (solo dígitos, con código de país; hoy
51967317946). Lo usan el panel (botón «Ayuda por WhatsApp» y menú «Ayuda») y la
app, que lo recibe en GET /api/v1/app/registro/config (campo «ayuda_whatsapp»).
El texto nunca menciona pagos de planes ni precios.
"""
from __future__ import annotations

import logging
import os
import re
from urllib.parse import quote

logger = logging.getLogger("pagook")

NUMERO_POR_DEFECTO = "51967317946"
# Las tres variantes que usan la app y el panel: {usuario}, {negocio} y {cuenta}
# (el id de la empresa). El nombre del negocio nunca va pegado a un punto: con
# razones sociales como «E.I.R.L.» quedaría «E.I.R.L..».
PLANTILLA = "Hola, soy {usuario}, escribo de {negocio} (cuenta {cuenta}) y necesito ayuda con PagoOK."
PLANTILLA_SIN_USUARIO = "Hola, escribo de {negocio} (cuenta {cuenta}) y necesito ayuda con PagoOK."
PLANTILLA_SIN_USUARIO_NI_CUENTA = "Hola, escribo de {negocio} y necesito ayuda con PagoOK."
VARIANTES = {
    "con_usuario": PLANTILLA,
    "sin_usuario": PLANTILLA_SIN_USUARIO,
    "sin_usuario_ni_cuenta": PLANTILLA_SIN_USUARIO_NI_CUENTA,
}


def numero() -> str:
    """El de la variable si es válido (8 a 15 dígitos); si no, el de siempre."""
    crudo = os.getenv("PAGOOK_AYUDA_WHATSAPP", "")
    valor = re.sub(r"\D", "", crudo)
    if 8 <= len(valor) <= 15:
        return valor
    if crudo.strip():
        logger.warning("PAGOOK_AYUDA_WHATSAPP no es un número válido; uso el de siempre.")
    return NUMERO_POR_DEFECTO


def mensaje(usuario: str | None, negocio: str | None, cuenta: int | None) -> str:
    """Sin cuenta no hay variante con usuario: va la más corta."""
    usuario = " ".join((usuario or "").split())
    negocio = " ".join((negocio or "").split()) or "mi negocio"
    if cuenta is None:
        return PLANTILLA_SIN_USUARIO_NI_CUENTA.format(negocio=negocio)
    if usuario:
        return PLANTILLA.format(usuario=usuario, negocio=negocio, cuenta=cuenta)
    return PLANTILLA_SIN_USUARIO.format(negocio=negocio, cuenta=cuenta)


def enlace(usuario: str | None, negocio: str | None, cuenta: int | None) -> str:
    return f"https://wa.me/{numero()}?text={quote(mensaje(usuario, negocio, cuenta), safe='')}"
