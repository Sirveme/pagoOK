"""Vocabulario por país de «Pregúntale a PagoOK» (GET /api/v1/app/vocabulario).

Para cambiar o agregar palabras basta con editar PAISES y subir VERSION: la app
lo descarga, no hace falta publicar una versión nueva. Los países con
`completo: False` solo traen lo básico; sus frases se llenarán con las preguntas
reales de /admin/consultas-ia. Estar aquí NO habilita el registro en ese país
(eso es app/services/registro_paises.py).
"""
from __future__ import annotations

VERSION = "2026-12-18"


def _b(clave: str, nombre: str, *variantes: str) -> dict:
    """clave: identificador estable. variantes: como lo dice la gente o como lo
    escribe el reconocimiento de voz (minúsculas)."""
    return {"clave": clave, "nombre": nombre, "variantes": list(variantes)}


_DINERO = ["plata", "dinero", "efectivo", "pago", "pagos"]
_SIN_FRASES = {"total": [], "hubo_pagos": [], "ultimo": [], "quienes_monto": [], "listar": [], "ranking": []}


def _rapida(texto: str, intencion: str, periodo: str, billetera: str = "todas", limite: int | None = None) -> dict:
    """Botón sugerido. La consulta usa los campos de /interpretar, pero con un
    `periodo` relativo: la app calcula las fechas al tocarlo, sin gastar IA."""
    return {"texto": texto, "consulta": {"intencion": intencion, "periodo": periodo, "billetera": billetera,
                                         "persona": None, "monto": None, "limite": limite}}


PERIODOS = ("hoy", "ayer", "semana", "mes", "ultimos_30_dias")
# Sin billeteras ni jerga: sirven en cualquier país.
_RAPIDAS = [
    _rapida("¿Cuánto recibí hoy?", "total", "hoy"),
    _rapida("¿Cuál fue el último pago?", "ultimo", "ultimos_30_dias"),
    _rapida("¿Quiénes me pagaron hoy?", "listar", "hoy"),
    _rapida("¿Cuánto recibí ayer?", "total", "ayer"),
    _rapida("¿Cuánto recibí esta semana?", "total", "semana"),
    _rapida("¿Quién es mi mejor cliente del mes?", "ranking", "mes", limite=1),
    _rapida("Top 5 de clientes del mes", "ranking", "mes", limite=5),
]


def _preparado(codigo: str, nombre: str, moneda: dict, dinero: list[str], billeteras: list[dict]) -> dict:
    return {"pais": codigo, "nombre": nombre, "completo": False, "moneda": moneda, "billeteras": billeteras,
            "dinero": _DINERO + dinero, "montos": {}, "frases": _SIN_FRASES, "correcciones": {},
            "preguntas_rapidas": _RAPIDAS}


PAISES: dict[str, dict] = {
    "PE": {
        "pais": "PE", "nombre": "Perú", "completo": True,
        "moneda": {"codigo": "PEN", "simbolo": "S/", "nombres": ["sol", "soles"]},
        # Solo estas dos claves existen como filtro en /api/v1/app/interpretar.
        "billeteras": [
            _b("yape", "Yape", "yape", "yapes", "yapeo", "yapeos", "llape"),
            _b("plin", "Plin", "plin", "plines", "plineo", "plim", "pling", "interbank", "bbva", "scotiabank"),
        ],
        "dinero": _DINERO + ["billete", "guita", "lana", "cash", "lucas", "luquitas", "mangos", "cocos", "sencillo"],
        # Jerga con valor exacto, en soles.
        "montos": {"luca": 1, "china": 0.5, "ferro": 0.1, "quina": 5, "gamba": 100},
        "frases": {
            "total": ["cuánto hice", "cuánto llevo", "cuánto me cayó", "cuánto vendí", "cuánto gané", "cuánto junté",
                      "cuánto va", "cuánto entró", "cuánto me yapearon", "cuánto tengo"],
            "hubo_pagos": ["ya me pagaron", "ya me depositaron", "ya me yapearon", "me cayó algo", "entró algo",
                           "llegó algo", "algún yape", "algún plin"],
            "ultimo": ["cuál fue el último", "el último yape", "el último pago", "quién me pagó último",
                       "fue yape o plin"],
            # Solo con un monto exacto; sin monto, la intención es listar.
            "quienes_monto": ["quién me pagó", "quién me yapeó", "quién me mandó", "de quién es el pago de"],
            "listar": ["quiénes me pagaron", "quiénes me yapearon", "muéstrame los pagos", "qué pagos hay",
                       "me yapearon después de"],
            # Por total de dinero; sin número, solo el primero.
            "ranking": ["mi mejor cliente", "mis mejores clientes", "quién me pagó más", "quién me yapeó más",
                        "quién me compró más", "top de clientes", "ranking de clientes"],
        },
        # Lo que el reconocimiento de voz suele escribir mal -> lo que se dijo.
        "correcciones": {"mellapearon": "me yapearon", "me llapearon": "me yapearon", "me llamaron": "me yapearon",
                         "mellapeó": "me yapeó", "me llapeó": "me yapeó", "llapearon": "yapearon",
                         "llape": "yape", "plim": "plin", "pling": "plin"},
        # El orden es el de los botones.
        "preguntas_rapidas": [*_RAPIDAS, _rapida("¿Cuánto me yapearon hoy?", "total", "hoy", "yape"),
                              _rapida("¿Cuánto me plinearon hoy?", "total", "hoy", "plin")],
    },
    "BO": _preparado("BO", "Bolivia", {"codigo": "BOB", "simbolo": "Bs", "nombres": ["boliviano", "bolivianos"]},
                     ["pesos", "qr"], [
        _b("yape_bo", "Yape", "yape", "yapeo"), _b("tigo_money", "Tigo Money", "tigo money", "tigo"),
        _b("yasta", "Yasta", "yasta"), _b("altoke", "Altoke", "altoke", "al toque"),
        _b("bille", "Bille", "bille"), _b("zaz", "Zaz", "zaz")]),
    "CO": _preparado("CO", "Colombia", {"codigo": "COP", "simbolo": "$", "nombres": ["peso", "pesos"]},
                     ["lucas", "lukas", "billete"], [
        _b("nequi", "Nequi", "nequi", "neki"), _b("daviplata", "DaviPlata", "daviplata", "davi plata"),
        _b("bre_b", "Bre-B", "bre-b", "bre b"), _b("bancolombia", "Bancolombia", "bancolombia"),
        _b("dale", "dale!", "dale")]),
    "MX": _preparado("MX", "México", {"codigo": "MXN", "simbolo": "$", "nombres": ["peso", "pesos"]},
                     ["lana", "varo", "feria", "billete"], [
        _b("mercado_pago", "Mercado Pago", "mercado pago"), _b("spei", "SPEI", "spei", "transferencia"),
        _b("codi", "CoDi", "codi"), _b("dimo", "DiMo", "dimo"), _b("spin", "Spin by OXXO", "spin", "oxxo")]),
    "AR": _preparado("AR", "Argentina", {"codigo": "ARS", "simbolo": "$", "nombres": ["peso", "pesos"]},
                     ["guita", "mangos", "lucas"], [
        _b("mercado_pago", "Mercado Pago", "mercado pago"), _b("modo", "MODO", "modo"),
        _b("cuenta_dni", "Cuenta DNI", "cuenta dni"), _b("uala", "Ualá", "ualá"),
        _b("naranja_x", "Naranja X", "naranja x", "naranja")]),
    "CL": _preparado("CL", "Chile", {"codigo": "CLP", "simbolo": "$", "nombres": ["peso", "pesos"]},
                     ["lucas", "luca", "quina", "gamba"], [
        _b("mach", "MACH", "mach"), _b("tenpo", "Tenpo", "tenpo", "tempo"),
        _b("mercado_pago", "Mercado Pago", "mercado pago"), _b("cuenta_rut", "CuentaRUT", "cuenta rut", "cuentarut"),
        _b("chek", "Chek", "chek", "check")]),
    "EC": _preparado("EC", "Ecuador", {"codigo": "USD", "simbolo": "$", "nombres": ["dólar", "dólares"]},
                     ["billete"], [
        _b("deuna", "Deuna", "deuna", "de una"), _b("peigo", "PeiGo", "peigo", "pei go"),
        _b("bimo", "Bimo", "bimo"), _b("ahorita", "Ahorita", "ahorita")]),
}


def de_pais(codigo: str | None) -> dict | None:
    datos = PAISES.get((codigo or "").strip().upper())
    return {"version": VERSION, **datos} if datos else None


def textos() -> list[str]:
    """Todo el vocabulario en texto suelto (lo usa el anonimizador)."""
    salida: list[str] = []
    for p in PAISES.values():
        salida += p["moneda"]["nombres"] + p["dinero"] + list(p["montos"])
        salida += list(p["correcciones"]) + list(p["correcciones"].values())
        for b in p["billeteras"]:
            salida += [b["nombre"], *b["variantes"]]
        for frases in p["frases"].values():
            salida += frases
    return salida
