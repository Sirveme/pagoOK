"""Avisos por WhatsApp de celular sin escuchar, últimos 7 días (zWeb-21). Solo superadmin.

  GET /admin/avisos            HTML (cookie de /admin/acceso)
  GET /api/v1/admin/avisos     JSON (cookie o X-Admin-Token)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import CSS_BASE
from app.admin.models import Empresa
from app.api.models_aviso import AvisoDesconexion
from app.api.models_webhook import Dispositivo
from app.api.router_embudo_admin import _NAV, _autorizar, _json_script
from app.services import alerta_dispositivos as alerta
from app.services.incidentes import fmt_lima

router = APIRouter(tags=["admin-avisos"])
DIAS = 7


def calcular(db: Session, ahora: Optional[datetime] = None) -> dict:
    ahora = ahora or datetime.now(timezone.utc)
    desde = ahora - timedelta(days=DIAS)
    filas = (
        db.query(AvisoDesconexion, Dispositivo, Empresa)
        .join(Dispositivo, Dispositivo.id == AvisoDesconexion.dispositivo_id)
        .join(Empresa, Empresa.id == AvisoDesconexion.empresa_id)
        .filter(AvisoDesconexion.enviado_en >= desde)
        .order_by(AvisoDesconexion.enviado_en.desc(), AvisoDesconexion.id.desc())
        .all()
    )
    avisos = [{
        "id": a.id,
        "enviado_lima": fmt_lima(a.enviado_en),
        "empresa": e.nombre_comercial or e.razon_social,
        "dispositivo_id": d.id,
        "dispositivo": d.nombre_visible(),
        "causa": a.causa,
        "causa_texto": alerta.CAUSAS.get(a.causa, a.causa),
        "desde_lima": fmt_lima(a.desde),
        "destino": a.destino,
        "wa_message_id": a.wa_message_id,
        "resultado": a.resultado,
        "detalle": a.detalle,
    } for a, d, e in filas]
    return {
        "generado_lima": fmt_lima(ahora),
        "dias": DIAS,
        "total": len(avisos),
        "enviados": sum(1 for a in avisos if a["resultado"] == "enviado"),
        "errores": sum(1 for a in avisos if a["resultado"] != "enviado"),
        "avisos": avisos,
        "reglas": {"umbral_min": int(alerta.UMBRAL_AVISO.total_seconds() // 60),
                   "tope_horas": int(alerta.TOPE_ENTRE_AVISOS.total_seconds() // 3600),
                   "variable": alerta.VAR_PLANTILLA},
    }


@router.get("/api/v1/admin/avisos")
def avisos_json(request: Request, x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return calcular(db)


@router.get("/admin/avisos", response_class=HTMLResponse)
def avisos_html(request: Request, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/avisos", "Avisos por WhatsApp"), status_code=401)
    return HTMLResponse(_PLANTILLA.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(calcular(db))))


_PLANTILLA = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Avisos por WhatsApp · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1300px; margin:0 auto; }
  .barra { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); }
  td small { display:block; color:var(--txt-mute); font-size:11px; }
  .cel, .wamid { font-family:ui-monospace,monospace; font-size:12px; }
  .wamid { word-break:break-all; }
</style></head>
<body><div class="cont">
  <h1>Avisos por WhatsApp</h1>
  <p class="sub" id="sub"></p>
  <div class="barra"><span></span><span>__NAV__</span></div>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <div id="notas"></div>
</div>
<script>
const datos = __DATOS_JSON__;
function esc(s){ return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const SD = '<span class="mute">—</span>';
document.getElementById("sub").textContent = "Últimos " + datos.dias + " días · " + datos.enviados + " enviado(s) · " +
  datos.errores + " con error · generado " + datos.generado_lima + " (hora de Lima)";
document.getElementById("tabla").innerHTML =
  "<thead><tr><th>Enviado</th><th>Empresa</th><th>Celular</th><th>Causa</th><th>Sin escuchar desde</th>" +
  "<th>WhatsApp del dueño</th><th>Resultado</th><th>Id del mensaje (Meta)</th></tr></thead><tbody>" +
  (datos.avisos.length ? datos.avisos.map(a =>
    "<tr><td>"+esc(a.enviado_lima||"")+"</td><td>"+esc(a.empresa)+"</td>" +
    "<td>"+esc(a.dispositivo)+"<small>id "+a.dispositivo_id+"</small></td>" +
    "<td>"+esc(a.causa_texto)+"</td><td>"+(a.desde_lima ? esc(a.desde_lima) : SD)+"</td>" +
    "<td class='cel'>"+(a.destino ? esc(a.destino) : SD)+"</td>" +
    "<td>"+(a.resultado === "enviado" ? '<span class="chip c-verde">Enviado</span>'
           : '<span class="chip c-rojo">Error</span>'+(a.detalle ? "<small>"+esc(a.detalle)+"</small>" : ""))+"</td>" +
    "<td class='wamid'>"+(a.wa_message_id ? esc(a.wa_message_id) : SD)+"</td></tr>"
  ).join("") : "<tr><td colspan='8' class='vacio'>Sin avisos en los últimos "+datos.dias+" días.</td></tr>") + "</tbody>";
const r = datos.reglas;
document.getElementById("notas").innerHTML = [
  "Se avisa al dueño cuando un celular activo lleva "+r.umbral_min+" min o más sin escuchar (sin reportar, lector de notificaciones desconectado o sin permiso de notificaciones). Un aviso por incidente y como máximo uno cada "+r.tope_horas+" h por celular.",
  "No se avisa a celulares desactivados o sin uso (más de 7 días), a la cuenta de revisión de Google, a números de CELULARES_PRUEBA ni a empresas sin aceptación registrada en su panel (columna «Avisos WA» de Estado). Solo se avisa de incidentes posteriores a la aceptación y de menos de 24 h. Plantilla: variable "+r.variable+".",
].map(t => '<p class="nota">'+esc(t)+'</p>').join("");
</script>
</body></html>""".replace("__NAV__", _NAV)
