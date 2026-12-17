"""Calificación de testers por uso, con nombre y WhatsApp (zWeb-19). Solo superadmin.

  GET  /admin/testers-uso                               HTML (cookie de /admin/acceso)
  GET  /api/v1/admin/testers-uso                        JSON (cookie o X-Admin-Token)
  GET  /admin/testers-uso.csv                           CSV  (queda en el log de auditoría)
  POST /api/v1/admin/testers-uso/{empresa_id}/contacto  {"acepta": true|false} (auditado)
  POST /api/v1/admin/empresas/{empresa_id}/cortesia     {"cortesia": true|false} (zWeb-21, auditado)

Cálculo en app/services/uso_testers.py. El único dato que escribe es
empresa.acepta_contacto («No contactar»). Sin textos de notificaciones ni
montos individuales: solo totales del periodo.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import CSS_BASE
from app.admin.models import Empresa
from app.api.router_embudo_admin import _NAV, _autorizar, _json_script, auditar
from app.services import cuenta_empresa, uso_testers

router = APIRouter(tags=["admin-testers-uso"])


def _datos(db: Session, calificacion, rubro, desde, hasta) -> dict:
    return uso_testers.calcular(db, calificacion=calificacion, rubro=rubro, desde=desde, hasta=hasta)


@router.get("/api/v1/admin/testers-uso")
def uso_json(request: Request, calificacion: Optional[str] = None, rubro: Optional[str] = None,
             desde: Optional[str] = None, hasta: Optional[str] = None,
             x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
             db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return _datos(db, calificacion, rubro, desde, hasta)


@router.get("/admin/testers-uso.csv")
def uso_csv(request: Request, calificacion: Optional[str] = None, rubro: Optional[str] = None,
            desde: Optional[str] = None, hasta: Optional[str] = None,
            x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
            db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    datos = _datos(db, calificacion, rubro, desde, hasta)
    f = datos["filtros"]
    auditar(request, x_admin_token, "testers-uso: CSV exportado", filas=datos["total"],
            calificacion=f["calificacion"] or "-", rubro=f["rubro"] or "-",
            desde=f["desde"] or "-", hasta=f["hasta"] or "-")
    nombre = f"pagook_testers_uso_{datetime.now(timezone.utc):%Y%m%d}.csv"
    return Response(uso_testers.a_csv(datos), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@router.post("/api/v1/admin/testers-uso/{empresa_id}/contacto")
async def uso_contacto(empresa_id: int, request: Request,
                       x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                       db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    # Solo JSON: un formulario de otro sitio no puede mandar este Content-Type sin CORS.
    if "application/json" not in (request.headers.get("content-type") or ""):
        raise HTTPException(415, "Se espera JSON")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "JSON inválido")
    if not isinstance(data, dict) or not isinstance(data.get("acepta"), bool):
        raise HTTPException(400, "Falta 'acepta' (true o false)")
    if db.get(Empresa, empresa_id) is None:
        raise HTTPException(404, "No encontrada")
    if not uso_testers.fijar_acepta_contacto(db, empresa_id, data["acepta"]):
        raise HTTPException(503, "Falta correr sql/acepta_contacto_2026-12.sql")
    auditar(request, x_admin_token, "testers-uso: preferencia de contacto", empresa=empresa_id,
            acepta="si" if data["acepta"] else "no")
    return {"empresa_id": empresa_id, "acepta_contacto": data["acepta"]}


@router.post("/api/v1/admin/empresas/{empresa_id}/cortesia")
async def empresa_cortesia(empresa_id: int, request: Request,
                           x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                           db: Session = Depends(get_db)):
    """zWeb-21: {"cortesia": true} pasa la empresa a Cortesía (sin vencimiento,
    sin contador ni avisos de pago); false la devuelve a una prueba nueva de
    7 días. Solo superadmin, auditado."""
    _autorizar(request, x_admin_token)
    if "application/json" not in (request.headers.get("content-type") or ""):
        raise HTTPException(415, "Se espera JSON")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "JSON inválido")
    if not isinstance(data, dict) or not isinstance(data.get("cortesia"), bool):
        raise HTTPException(400, "Falta 'cortesia' (true o false)")
    e = db.get(Empresa, empresa_id)
    if e is None:
        raise HTTPException(404, "No encontrada")
    try:
        if data["cortesia"]:
            cuenta_empresa.dar_cortesia(e)
        else:
            cuenta_empresa.quitar_cortesia(e)
    except cuenta_empresa.CuentaError as exc:
        raise HTTPException(409, str(exc))
    db.commit()
    auditar(request, x_admin_token, "cuenta: cortesía", empresa=empresa_id,
            cortesia="si" if data["cortesia"] else "no")
    return {"empresa_id": empresa_id, "estado_cuenta": e.estado_cuenta,
            "cuenta_texto": uso_testers.texto_cuenta(e)}


@router.get("/admin/testers-uso", response_class=HTMLResponse)
def uso_html(request: Request, calificacion: Optional[str] = None, rubro: Optional[str] = None,
             desde: Optional[str] = None, hasta: Optional[str] = None, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/testers-uso", "Uso de testers"), status_code=401)
    datos = _datos(db, calificacion, rubro, desde, hasta)
    return HTMLResponse(_PLANTILLA.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(datos)))


_PLANTILLA = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Uso de testers · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1400px; margin:0 auto; }
  .barra { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); }
  .resumen { display:flex; gap:8px; flex-wrap:wrap; margin:10px 0; }
  .resumen a { text-decoration:none; }
  form.filtros { display:flex; gap:8px; flex-wrap:wrap; align-items:end; margin:12px 0; }
  form.filtros label { display:flex; flex-direction:column; font-size:12px; color:var(--txt-suave); gap:4px; }
  td small { display:block; color:var(--txt-mute); font-size:11px; }
  td.num, th.num { text-align:right; }
  .cel { font-family:ui-monospace,monospace; white-space:nowrap; }
  .cal { display:inline-block; border-radius:999px; padding:2px 10px; font-size:12px; font-weight:700; white-space:nowrap; }
  .cal-necesita { background:var(--verde); color:var(--oscuro); }
  .cal-frecuente { background:var(--verde-fondo); color:var(--verde); border:1px solid rgba(16,185,129,.35); }
  .cal-ocasional { background:var(--ambar-fondo); color:var(--ambar-claro); border:1px solid rgba(245,166,35,.35); }
  .cal-sin_pagos { background:var(--card-2); color:var(--txt-suave); border:1px solid var(--borde); }
  .cal-inactivo { background:var(--rojo-fondo); color:var(--rojo); border:1px solid rgba(239,68,68,.35); }
  .nocontactar { color:var(--rojo); font-weight:700; font-size:12px; }
  .wa { background:#128c4a; border-color:#128c4a; color:#fff; }
  .editor { margin-top:8px; display:flex; flex-direction:column; gap:6px; min-width:260px; }
  .editor textarea { border:1px solid var(--borde); background:var(--bg-3); color:var(--txt); border-radius:8px; padding:6px 8px; font:inherit; font-size:13px; min-height:80px; }
  .acc { display:flex; gap:6px; flex-wrap:wrap; align-items:center; }
  .chico { padding:2px 8px; font-size:11px; }
</style></head>
<body><div class="cont">
  <h1>Uso de testers</h1>
  <p class="sub" id="sub"></p>
  <div class="barra"><span></span><span>__NAV__</span></div>
  <div class="resumen" id="resumen"></div>
  <form class="filtros" method="get" action="/admin/testers-uso">
    <label>Calificación<select name="calificacion" id="f-cal"><option value="">Todas</option></select></label>
    <label>Rubro<select name="rubro" id="f-rubro"><option value="">Todos</option></select></label>
    <label>Registro desde<input type="date" name="desde" id="f-desde"></label>
    <label>Registro hasta<input type="date" name="hasta" id="f-hasta"></label>
    <button type="submit">Filtrar</button>
    <a class="boton" href="/admin/testers-uso">Limpiar</a>
    <a class="boton" id="csv" href="/admin/testers-uso.csv">Exportar CSV</a>
  </form>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <div id="notas"></div>
</div>
<script>
const datos = __DATOS_JSON__;
function esc(s){ return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const SD = '<span class="mute">—</span>';
const f = datos.filtros, u = datos.umbrales;
document.getElementById("f-cal").innerHTML += datos.calificaciones.map(c =>
  '<option value="'+c.clave+'"'+(c.clave===f.calificacion?' selected':'')+'>'+esc(c.nombre)+'</option>').join("");
document.getElementById("f-rubro").innerHTML += datos.rubros.map(r =>
  '<option value="'+esc(r.clave)+'"'+(r.clave===f.rubro?' selected':'')+'>'+esc(r.nombre)+'</option>').join("");
document.getElementById("f-desde").value = f.desde || "";
document.getElementById("f-hasta").value = f.hasta || "";
document.getElementById("csv").href = "/admin/testers-uso.csv" + location.search;
document.getElementById("sub").textContent = "Pagos reales de los últimos " + u.dias_ventana + " días · " + datos.total +
  " cuenta(s) · generado " + datos.generado_lima + " (hora de Lima)";
function conFiltro(cal){ const p = new URLSearchParams(location.search); cal ? p.set("calificacion", cal) : p.delete("calificacion"); return "?" + p.toString(); }
document.getElementById("resumen").innerHTML = datos.resumen.map(r =>
  '<a href="'+conFiltro(r.calificacion)+'"><span class="cal cal-'+r.calificacion+'">'+esc(r.nombre)+': '+r.cantidad+'</span></a>').join("");
const porId = Object.fromEntries(datos.cuentas.map(c => [c.empresa_id, c]));
function abrirEditor(id){
  const caja = document.getElementById("ed"+id);
  caja.hidden = !caja.hidden;
  if (!caja.hidden) caja.querySelector("textarea").focus();
}
function enviar(id){
  const c = porId[id], txt = document.getElementById("ed"+id).querySelector("textarea").value;
  const num = (c.whatsapp || "").replace(/\\D/g, "");
  window.open("https://wa.me/" + num + "?text=" + encodeURIComponent(txt), "_blank", "noopener");
}
async function contacto(id, acepta){
  if (!acepta && !confirm("¿Marcar esta cuenta como «No contactar»?")) return;
  const r = await fetch("/api/v1/admin/testers-uso/"+id+"/contacto", {method:"POST", credentials:"same-origin",
    headers:{"Content-Type":"application/json"}, body: JSON.stringify({acepta})});
  if (r.ok) location.reload();
  else alert(r.status === 503 ? "Falta correr el SQL de acepta_contacto." : "No se pudo guardar.");
}
async function cortesia(id, dar){
  const msg = dar ? "¿Pasar esta cuenta a Cortesía? No vence y la app no muestra contador ni avisos de pago."
                  : "¿Quitar la Cortesía? La cuenta vuelve a una prueba nueva de 7 días.";
  if (!confirm(msg)) return;
  const r = await fetch("/api/v1/admin/empresas/"+id+"/cortesia", {method:"POST", credentials:"same-origin",
    headers:{"Content-Type":"application/json"}, body: JSON.stringify({cortesia: dar})});
  if (r.ok) location.reload();
  else { let d = {}; try { d = await r.json(); } catch(e) {} alert(d.detail || "No se pudo guardar."); }
}
function cuenta(c){
  const es = c.estado_cuenta === "cortesia";
  return esc(c.cuenta_texto || "—") + '<br><button type="button" class="chico" onclick="cortesia('+c.empresa_id+','+(!es)+')">' +
    (es ? "Quitar cortesía" : "Dar cortesía") + '</button>';
}
function accion(c){
  if (!c.acepta_contacto)
    return '<span class="nocontactar">No contactar</span>' +
      (datos.contacto_disponible ? '<br><button type="button" class="chico" onclick="contacto('+c.empresa_id+',true)">Permitir contacto</button>' : '');
  if (!c.whatsapp_url) return SD;
  return '<div class="acc"><button type="button" class="wa" onclick="abrirEditor('+c.empresa_id+')">Escribir por WhatsApp</button>' +
    (datos.contacto_disponible ? '<button type="button" class="chico" onclick="contacto('+c.empresa_id+',false)">No contactar</button>' : '') + '</div>' +
    '<div class="editor" id="ed'+c.empresa_id+'" hidden><textarea>'+esc(c.saludo)+'</textarea>' +
    '<button type="button" class="wa" onclick="enviar('+c.empresa_id+')">Abrir WhatsApp</button></div>';
}
document.getElementById("tabla").innerHTML =
  "<thead><tr><th>Nombre</th><th>WhatsApp</th><th>Rubro</th><th>Celular</th><th>Calificación</th>" +
  "<th class='num'>Pagos reales</th><th class='num'>Días con pagos</th><th class='num'>Total recibido</th><th>Último pago</th><th>Cuenta</th><th>Contacto</th></tr></thead><tbody>" +
  (datos.cuentas.length ? datos.cuentas.map(c =>
    "<tr><td>"+esc(c.nombre)+(c.empresa && c.empresa !== c.nombre ? "<small>"+esc(c.empresa)+"</small>" : "")+"<small>registro "+esc(c.registro_lima||"?")+"</small></td>" +
    "<td class='cel'>"+(c.whatsapp ? esc(c.whatsapp) : SD)+"</td>" +
    "<td>"+(c.rubro_nombre ? esc(c.rubro_nombre) : SD)+"</td>" +
    "<td>"+(c.equipos ? esc([c.marca, c.modelo].filter(Boolean).join(" ") || "Sin dato")+"<small>"+(c.ultimo_heartbeat_lima ? "heartbeat "+esc(c.ultimo_heartbeat_lima) : "sin heartbeat")+"</small>" : '<span class="malo">Sin equipo</span>')+"</td>" +
    "<td><span class='cal cal-"+c.calificacion+"'>"+esc(c.calificacion_nombre)+"</span></td>" +
    "<td class='num'>"+c.pagos_reales+(c.dias_con_pagos ? "<small>"+c.pagos_por_dia+" por día de uso</small>" : "")+"</td>" +
    "<td class='num'>"+c.dias_con_pagos+" / "+u.dias_ventana+"</td>" +
    "<td class='num'>"+(c.total_recibido ? esc(c.total_recibido) : SD)+"</td>" +
    "<td>"+(c.ultimo_pago_lima ? esc(c.ultimo_pago_lima) : SD)+"</td>" +
    "<td>"+cuenta(c)+"</td>" +
    "<td>"+accion(c)+"</td></tr>"
  ).join("") : "<tr><td colspan='11' class='vacio'>Sin cuentas con estos filtros.</td></tr>") + "</tbody>";
const notas = [
  "Calificación: «Inactivo» si no tiene equipo o su último heartbeat tiene más de "+u.dias_inactivo+" días (va primero) · " +
  "«Lo necesita»: ≥ "+u.necesita_pagos_por_dia+" pagos por día de uso en ≥ "+u.necesita_dias+" días · " +
  "«Uso frecuente»: ≥ "+u.frecuente_pagos_por_dia+" pago por día de uso en ≥ "+u.frecuente_dias+" días · " +
  "«Uso ocasional»: al menos 1 pago · «Sin pagos aún»: equipo activo sin pagos.",
  "Pagos reales: ingresos sin pagos de prueba ni dudosos, del celular o del correo del banco. Solo se muestran totales del periodo, nunca pagos uno por uno.",
  "Se excluyen la cuenta de revisión de Google, las empresas demo y los números de CELULARES_PRUEBA. Exportar el CSV y cambiar «No contactar» quedan registrados.",
];
if (!datos.contacto_disponible) notas.push("«No contactar» no está disponible hasta correr sql/acepta_contacto_2026-12.sql: por ahora todas las cuentas aceptan contacto.");
document.getElementById("notas").innerHTML = notas.map(t => '<p class="nota">'+t+'</p>').join("");
</script>
</body></html>""".replace("__NAV__", _NAV)
