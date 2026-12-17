"""Respaldo con IA para «Pregúntale a PagoOK» (zWeb-22).

  POST /api/v1/app/interpretar     (auth X-Device-Token) -> consulta ordenada
  GET  /admin/consultas-ia         HTML (cookie de /admin/acceso)
  GET  /api/v1/admin/consultas-ia  JSON (cookie o X-Admin-Token)

La pregunta no se guarda ni se escribe en logs. Contrato: docs/interpretar-v1.md
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import CSS_BASE
from app.api.deps_empresa import empresa_desde_dispositivo
from app.api.models_consulta_ia import ConsultaIA
from app.api.models_webhook import Dispositivo
from app.api.router_embudo_admin import _NAV, _autorizar, _json_script
from app.services import interprete_ia as ia
from app.services.incidentes import fmt_lima

logger = logging.getLogger("pagook")
router = APIRouter(tags=["interpretar"])

TOPE_DIARIO = 30
MAX_TEXTO = 300
MAX_ALIAS = 30
MAX_LARGO_ALIAS = 40

DIAS = 30
# Costo APROXIMADO: la base no guarda tokens, así que se usa un consumo típico
# por consulta (los reales salen en el log «Interprete IA: tokens_…»).
TOKENS_ENTRADA = 1500
TOKENS_SALIDA = 300
USD_POR_MILLON_ENTRADA = 0.10   # claude-haiku-5-5
USD_POR_MILLON_SALIDA = 0.50
USD_POR_CONSULTA = (TOKENS_ENTRADA * USD_POR_MILLON_ENTRADA + TOKENS_SALIDA * USD_POR_MILLON_SALIDA) / 1_000_000


class PreguntaIn(BaseModel):
    texto: str
    ahora: datetime
    alias: list[str] = Field(default_factory=list)


def _hoy_lima():
    return datetime.now(ia.LIMA).date()


def _reservar(db: Session, dispositivo_id: int) -> Optional[int]:
    """Cuenta la consulta ANTES de llamar al modelo; None si ya llegó al tope.
    El bloqueo de la fila del dispositivo evita pasarse con pedidos simultáneos."""
    db.query(Dispositivo.id).filter(Dispositivo.id == dispositivo_id).with_for_update().first()
    hoy = _hoy_lima()
    usadas = (db.query(func.count(ConsultaIA.id))
              .filter(ConsultaIA.dispositivo_id == dispositivo_id, ConsultaIA.fecha == hoy).scalar())
    if usadas >= TOPE_DIARIO:
        db.rollback()
        return None
    fila = ConsultaIA(fecha=hoy, dispositivo_id=dispositivo_id, entendido=False, milisegundos=0)
    db.add(fila)
    db.flush()
    fila_id = fila.id
    db.commit()   # suelta el bloqueo y la conexión mientras responde el modelo
    return fila_id


@router.post("/api/v1/app/interpretar")
def interpretar(body: PreguntaIn, dispositivo: Dispositivo = Depends(empresa_desde_dispositivo),
                db: Session = Depends(get_db)):
    dispositivo_id = dispositivo.id
    texto = " ".join(body.texto.split())
    if not texto or len(texto) > MAX_TEXTO:
        return ia.NO_ENTENDIDO
    if not ia.clave_configurada():
        logger.warning(f"Interprete IA: falta {ia.VAR_CLAVE}; se responde entendido=false")
        return ia.NO_ENTENDIDO
    alias = [a for a in (" ".join(x.split()) for x in body.alias) if a and len(a) <= MAX_LARGO_ALIAS][:MAX_ALIAS]

    fila_id = _reservar(db, dispositivo_id)
    if fila_id is None:
        logger.info(f"Interprete IA: tope diario dispositivo={dispositivo_id}")
        return ia.NO_ENTENDIDO

    inicio = time.monotonic()
    respuesta = ia.interpretar(texto, body.ahora, alias)
    ms = int((time.monotonic() - inicio) * 1000)
    db.query(ConsultaIA).filter(ConsultaIA.id == fila_id).update(
        {ConsultaIA.entendido: respuesta["entendido"], ConsultaIA.milisegundos: ms}, synchronize_session=False)
    db.commit()
    return respuesta


# ------------------------------------------------------------------- admin

def _resumen(consultas: int, entendidas: int, ms_total: int) -> dict:
    return {
        "consultas": consultas,
        "entendidas": entendidas,
        "porcentaje_entendido": round(100 * entendidas / consultas, 1) if consultas else None,
        "ms_promedio": round(ms_total / consultas) if consultas else None,
        "costo_usd_aprox": round(consultas * USD_POR_CONSULTA, 4),
    }


def calcular(db: Session) -> dict:
    desde = _hoy_lima() - timedelta(days=DIAS - 1)
    filas = (
        db.query(ConsultaIA.fecha, func.count(ConsultaIA.id),
                 func.sum(case((ConsultaIA.entendido.is_(True), 1), else_=0)),
                 func.sum(ConsultaIA.milisegundos), func.count(func.distinct(ConsultaIA.dispositivo_id)))
        .filter(ConsultaIA.fecha >= desde)
        .group_by(ConsultaIA.fecha).order_by(ConsultaIA.fecha.desc()).all()
    )
    return {
        "generado_lima": fmt_lima(datetime.now(timezone.utc)),
        "dias": DIAS,
        "modelo": ia.MODELO,
        "clave_configurada": ia.clave_configurada(),
        "tope_diario": TOPE_DIARIO,
        "usd_por_consulta_aprox": USD_POR_CONSULTA,
        "total": _resumen(sum(f[1] for f in filas), sum(int(f[2]) for f in filas), sum(int(f[3]) for f in filas)),
        "por_dia": [{"fecha": f[0].strftime("%d/%m/%Y"), "celulares": f[4],
                     **_resumen(f[1], int(f[2]), int(f[3]))} for f in filas],
    }


@router.get("/api/v1/admin/consultas-ia")
def consultas_json(request: Request, x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                   db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return calcular(db)


@router.get("/admin/consultas-ia", response_class=HTMLResponse)
def consultas_html(request: Request, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/consultas-ia", "Consultas con IA"), status_code=401)
    return HTMLResponse(_PLANTILLA.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(calcular(db))))


_PLANTILLA = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Consultas con IA · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1000px; margin:0 auto; }
  .barra { display:flex; justify-content:flex-end; gap:10px; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); }
</style></head>
<body><div class="cont">
  <h1>Consultas con IA</h1>
  <p class="sub" id="sub"></p>
  <div class="barra">__NAV__</div>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <div id="notas"></div>
</div>
<script>
const datos = __DATOS_JSON__;
const usd = n => "US$ " + n.toFixed(4);
const fila = (nombre, celulares, d) => "<tr><td>"+nombre+"</td><td>"+d.consultas+"</td><td>"+celulares+"</td><td>"+
  (d.porcentaje_entendido === null ? "—" : d.porcentaje_entendido+" %")+"</td><td>"+
  (d.ms_promedio === null ? "—" : d.ms_promedio+" ms")+"</td><td>"+usd(d.costo_usd_aprox)+"</td></tr>";
document.getElementById("sub").textContent = "Últimos "+datos.dias+" días · generado "+datos.generado_lima+" (hora de Lima)";
document.getElementById("tabla").innerHTML =
  "<thead><tr><th>Día</th><th>Consultas</th><th>Celulares</th><th>Entendido</th><th>Tiempo promedio</th><th>Costo aprox.</th></tr></thead><tbody>" +
  (datos.por_dia.length ? fila("<b>Total</b>", "—", datos.total) + datos.por_dia.map(d => fila(d.fecha, d.celulares, d)).join("")
   : "<tr><td colspan='6' class='vacio'>Sin consultas en los últimos "+datos.dias+" días.</td></tr>") + "</tbody>";
document.getElementById("notas").innerHTML = [
  datos.clave_configurada ? "" : "Falta la variable ANTHROPIC_API_KEY en Railway: el servicio responde «no entendido» sin llamar al modelo.",
  "Cuenta solo las preguntas que se enviaron al modelo ("+datos.modelo+"). Tope: "+datos.tope_diario+" por celular al día. No se guarda el texto de las preguntas.",
  "El costo es aproximado: "+usd(datos.usd_por_consulta_aprox)+" por consulta, según un consumo típico. El monto real está en la consola de Anthropic.",
].filter(Boolean).map(t => '<p class="nota">'+t+'</p>').join("");
</script>
</body></html>""".replace("__NAV__", _NAV)
