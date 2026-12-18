"""Respaldo con IA para «Pregúntale a PagoOK» (zWeb-22).

  POST /api/v1/app/interpretar     (auth X-Device-Token) -> consulta ordenada
  POST /api/v1/app/preguntas       (auth X-Device-Token) lote de las que resolvieron las reglas
  GET  /api/v1/app/vocabulario     palabras y billeteras por país (público)
  GET  /admin/consultas-ia?pais=   HTML (cookie de /admin/acceso)
  GET  /api/v1/admin/consultas-ia  JSON (cookie o X-Admin-Token)
  POST /api/v1/admin/consultas-ia/probar   consulta real con una pregunta fija (no guarda nada)

Las preguntas solo se guardan anonimizadas, sin celular ni empresa, y si el
usuario lo permite («Ayudar a mejorar PagoOK»). Nunca se escriben en logs.
Contrato: docs/interpretar-v1.md
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import CSS_BASE
from app.api.deps_empresa import empresa_desde_dispositivo
from app.api.models_consulta_ia import ConsultaIA
from app.api.models_pregunta import PreguntaAnonima
from app.api.models_webhook import Dispositivo
from app.api.router_embudo_admin import _NAV, _autorizar, _json_script, auditar
from app.services import interprete_ia as ia
from app.services import preguntas, vocabulario
from app.services.incidentes import fmt_lima
from app.services.log_seguro import donde_fallo

logger = logging.getLogger("pagook")
router = APIRouter(tags=["interpretar"])

TOPE_DIARIO = 30
MAX_TEXTO = preguntas.MAX_TEXTO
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
    idioma: Optional[str] = None
    # Interruptor «Ayudar a mejorar PagoOK». Si la app no lo manda, no se guarda.
    guardar_pregunta: bool = False


class PreguntaLote(BaseModel):
    id: uuid.UUID            # aleatorio, lo crea la app: repetir un envío no duplica
    texto: str
    intencion: Optional[str] = None
    entendido: bool = True
    fecha: Optional[date] = None


class LoteIn(BaseModel):
    idioma: Optional[str] = None
    preguntas: list[PreguntaLote] = Field(max_length=100)


def _hoy_lima():
    return datetime.now(ia.LIMA).date()


def _reservar(db: Session, dispositivo_id: int) -> Optional[int]:
    """Cuenta la consulta ANTES de llamar al modelo; None si ya llegó al tope.
    El bloqueo de la fila del dispositivo evita pasarse con pedidos simultáneos."""
    db.query(Dispositivo.id).filter(Dispositivo.id == dispositivo_id).with_for_update().first()
    hoy = _hoy_lima()
    preguntas.desvincular_consultas(db, hoy)
    usadas = (db.query(func.count(ConsultaIA.id))
              .filter(ConsultaIA.dispositivo_id == dispositivo_id, ConsultaIA.fecha == hoy).scalar())
    if usadas >= TOPE_DIARIO:
        db.commit()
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
    texto = " ".join(body.texto.split())
    if not texto or len(texto) > MAX_TEXTO:
        return ia.NO_ENTENDIDO
    dispositivo_id = dispositivo.id
    origen = preguntas.origen(db, dispositivo) if body.guardar_pregunta else None
    respuesta = _consultar(db, dispositivo_id, texto, body)
    if origen:
        _guardar(db, dispositivo_id, texto, body, origen, respuesta)
    return respuesta


def _guardar(db: Session, dispositivo_id: int, texto: str, body: PreguntaIn, origen: dict, respuesta: dict) -> None:
    """Si falla, el usuario igual recibe su respuesta."""
    try:
        hoy = _hoy_lima()
        if not preguntas.hay_cupo(dispositivo_id, 1, hoy):
            return
        persona = respuesta.get("persona")
        fila = preguntas.nueva(
            texto, **origen, idioma=preguntas.idioma_valido(body.idioma), via="ia",
            entendido=respuesta["entendido"], intencion=respuesta.get("intencion"), fecha=hoy,
            persona=None if persona in body.alias else persona)
        if fila is not None:
            db.add(fila)
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning(f"Preguntas: no se pudo guardar ({donde_fallo(exc)})")


def _consultar(db: Session, dispositivo_id: int, texto: str, body: PreguntaIn) -> dict:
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


@router.post("/api/v1/app/preguntas")
def guardar_preguntas(body: LoteIn, dispositivo: Dispositivo = Depends(empresa_desde_dispositivo),
                      db: Session = Depends(get_db)):
    hoy = _hoy_lima()
    if not preguntas.hay_cupo(dispositivo.id, len(body.preguntas), hoy):
        raise HTTPException(429, "tope_diario")
    origen, idioma = preguntas.origen(db, dispositivo), preguntas.idioma_valido(body.idioma)
    por_id = {p.id: p for p in body.preguntas}
    ya = {i for (i,) in db.query(PreguntaAnonima.id).filter(PreguntaAnonima.id.in_(list(por_id)))}
    filas = [preguntas.nueva(p.texto, **origen, idioma=idioma, via="reglas", entendido=p.entendido,
                             intencion=p.intencion, fecha=preguntas.fecha_valida(p.fecha, hoy), id=p.id)
             for p in por_id.values() if p.id not in ya]
    filas = [f for f in filas if f is not None]
    db.add_all(filas)
    db.commit()
    return {"recibidas": len(body.preguntas), "guardadas": len(filas)}


@router.get("/api/v1/app/vocabulario")
def vocabulario_pais(pais: str = "PE"):
    datos = vocabulario.de_pais(pais)
    if datos is None:
        raise HTTPException(404, {"codigo": "pais_no_disponible",
                                  "mensaje": "Todavía no tenemos vocabulario para ese país."})
    return datos


# ------------------------------------------------------------------- admin

def _resumen(consultas: int, entendidas: int, ms_total: int) -> dict:
    return {
        "consultas": consultas,
        "entendidas": entendidas,
        "porcentaje_entendido": round(100 * entendidas / consultas, 1) if consultas else None,
        "ms_promedio": round(ms_total / consultas) if consultas else None,
        "costo_usd_aprox": round(consultas * USD_POR_CONSULTA, 4),
    }


def calcular(db: Session, pais: Optional[str] = None) -> dict:
    desde = _hoy_lima() - timedelta(days=DIAS - 1)
    filas = (
        db.query(ConsultaIA.fecha, func.count(ConsultaIA.id),
                 func.sum(case((ConsultaIA.entendido.is_(True), 1), else_=0)),
                 func.sum(ConsultaIA.milisegundos))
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
        "por_dia": [{"fecha": f[0].strftime("%d/%m/%Y"), **_resumen(f[1], int(f[2]), int(f[3]))} for f in filas],
        "preguntas": preguntas.resumen(db, desde, (pais or "").strip().upper()[:3] or None),
    }


@router.get("/api/v1/admin/consultas-ia")
def consultas_json(request: Request, pais: Optional[str] = None,
                   x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                   db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return calcular(db, pais)


@router.post("/api/v1/admin/consultas-ia/probar")
def probar_ia(request: Request, x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")):
    _autorizar(request, x_admin_token)
    r = ia.probar()
    auditar(request, x_admin_token, "consultas-ia: prueba", ok=r["ok"], ms=r["ms"])
    return r


@router.get("/admin/consultas-ia", response_class=HTMLResponse)
def consultas_html(request: Request, pais: Optional[str] = None, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/consultas-ia", "Consultas con IA"), status_code=401)
    return HTMLResponse(_PLANTILLA.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(calcular(db, pais))))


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
  <p><button type="button" id="probar" onclick="probar()">Probar IA</button> <span class="sub" id="prueba" role="status"></span></p>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <h2>Preguntas</h2>
  <form method="get" action="/admin/consultas-ia"><label class="sub">País
    <select name="pais" id="pais" onchange="this.form.submit()"></select></label></form>
  <p class="sub" id="vias"></p>
  <h3>No entendidas</h3>
  <div class="tabla-scroll"><table id="no_entendidas"></table></div>
  <h3>Más frecuentes</h3>
  <div class="tabla-scroll"><table id="frecuentes"></table></div>
  <div id="notas"></div>
</div>
<script>
const datos = __DATOS_JSON__;
const usd = n => "US$ " + n.toFixed(4);
const esc = s => String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fila = (nombre, d) => "<tr><td>"+nombre+"</td><td>"+d.consultas+"</td><td>"+
  (d.porcentaje_entendido === null ? "—" : d.porcentaje_entendido+" %")+"</td><td>"+
  (d.ms_promedio === null ? "—" : d.ms_promedio+" ms")+"</td><td>"+usd(d.costo_usd_aprox)+"</td></tr>";
async function probar(){
  const boton = document.getElementById("probar"), salida = document.getElementById("prueba");
  boton.disabled = true; salida.textContent = "Consultando…";
  try {
    const r = await fetch("/api/v1/admin/consultas-ia/probar", {method:"POST", credentials:"same-origin"});
    if (r.status === 401) salida.textContent = "Tu sesión venció. Recarga la página para entrar de nuevo.";
    else if (!r.ok) salida.textContent = "❌ El servidor respondió con error "+r.status+".";
    else {
      const d = await r.json();
      salida.textContent = d.ok
        ? "✅ Funciona ("+d.ms+" ms). «"+d.pregunta+"» → "+d.respuesta.intencion+", "+d.respuesta.billetera+", de "+
          d.respuesta.desde.slice(11,16)+" a "+d.respuesta.hasta.slice(11,16)+"."
        : "❌ "+d.detalle+" ("+d.ms+" ms)";
    }
  } catch(e) { salida.textContent = "❌ No se pudo conectar con el servidor."; }
  boton.disabled = false;
}
document.getElementById("sub").textContent = "Últimos "+datos.dias+" días · generado "+datos.generado_lima+" (hora de Lima)";
document.getElementById("tabla").innerHTML =
  "<thead><tr><th>Día</th><th>Consultas</th><th>Entendido</th><th>Tiempo promedio</th><th>Costo aprox.</th></tr></thead><tbody>" +
  (datos.por_dia.length ? fila("<b>Total</b>", datos.total) + datos.por_dia.map(d => fila(d.fecha, d)).join("")
   : "<tr><td colspan='5' class='vacio'>Sin consultas en los últimos "+datos.dias+" días.</td></tr>") + "</tbody>";
const p = datos.preguntas;
const paises = [...new Set([...p.paises, ...(p.pais ? [p.pais] : [])])];
document.getElementById("pais").innerHTML = '<option value="">Todos</option>' +
  paises.map(x => '<option'+(x === p.pais ? ' selected' : '')+'>'+esc(x)+'</option>').join("");
document.getElementById("vias").textContent = p.reglas+" resueltas con las reglas de la app · "+p.ia+" enviadas a la IA";
for (const id of ["no_entendidas", "frecuentes"])
  document.getElementById(id).innerHTML = "<thead><tr><th>Pregunta</th><th>País</th><th>Veces</th><th>Última</th></tr></thead><tbody>" +
    (p[id].length ? p[id].map(x => "<tr><td>"+esc(x.texto)+"</td><td>"+esc(x.pais)+"</td><td>"+x.veces+"</td><td>"+x.ultima+"</td></tr>").join("")
     : "<tr><td colspan='4' class='vacio'>Sin preguntas.</td></tr>") + "</tbody>";
document.getElementById("notas").innerHTML = [
  datos.clave_configurada ? "" : "Falta la variable ANTHROPIC_API_KEY en Railway: el servicio responde «no entendido» sin llamar al modelo.",
  "Cuenta solo las preguntas que se enviaron al modelo ("+datos.modelo+"). Tope: "+datos.tope_diario+" por celular al día.",
  "Las preguntas se guardan anonimizadas, sin celular ni empresa, solo de quienes tienen activo «Ayudar a mejorar PagoOK». [NOMBRE] también puede ser una palabra que el sistema no conoce.",
  "El costo es aproximado: "+usd(datos.usd_por_consulta_aprox)+" por consulta, según un consumo típico. El monto real está en la consola de Anthropic.",
].filter(Boolean).map(t => '<p class="nota">'+t+'</p>').join("");
</script>
</body></html>""".replace("__NAV__", _NAV)
