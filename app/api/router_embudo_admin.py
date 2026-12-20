"""Embudo de testers y confiabilidad por marca/modelo (zWeb-18), SOLO LECTURA.
Solo superadmin (cookie de /admin/acceso o X-Admin-Token en los JSON/CSV).

  GET /admin/embudo                          HTML
  GET /api/v1/admin/embudo                   JSON (sin números completos)
  GET /admin/embudo.csv                      CSV  (con el número; queda en el log de auditoría)
  GET /api/v1/admin/embudo/celular/{ref}     número completo de una fila (queda en el log)
  GET /admin/marcas                          HTML
  GET /api/v1/admin/marcas                   JSON

Cálculo en app/services/embudo_testers.py y app/services/confiabilidad_marcas.py.
No hay tabla de auditoría de acciones de admin: el registro va al log de la
aplicación (Railway) con la marca AUDITORIA, la vía de la credencial y un hash
de la IP. Sin textos de notificaciones ni montos.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import BOTON_COBROS, CSS_BASE
from app.services import confiabilidad_marcas, embudo_testers

router = APIRouter(tags=["admin-embudo"])
logger = logging.getLogger("pagook")


def _autorizar(request: Request, x_admin_token: Optional[str]) -> None:
    if not superadmin.autorizado(request, x_admin_token):
        raise HTTPException(401, "No autorizado")


def _si(valor: Optional[str]) -> bool:
    return str(valor or "").strip().lower() in ("1", "true", "si", "sí", "on")


def auditar(request: Request, x_admin_token: Optional[str], accion: str, **extra) -> None:
    """Log de auditoría: quién (vía de la credencial superadmin + hash de IP) y qué."""
    from app.api.router_device import _ip_cliente
    via = "X-Admin-Token" if superadmin.token_admin_valido(x_admin_token) else "sesión superadmin"
    ip_hash = hashlib.sha256(_ip_cliente(request).encode("utf-8")).hexdigest()[:12]
    detalle = " ".join(f"{k}={v}" for k, v in extra.items())
    logger.info(f"AUDITORIA {accion}: por={via} ip_hash={ip_hash} {detalle}".strip())


def _datos_embudo(db: Session, desde, hasta, alcance, paso, prueba) -> dict:
    return embudo_testers.calcular(db, desde=desde, hasta=hasta, alcance=alcance or "todas",
                                   paso=paso, incluir_prueba=_si(prueba))


# ---------------------------------------------------------------- embudo

@router.get("/api/v1/admin/embudo")
def embudo_json(request: Request, desde: Optional[str] = None, hasta: Optional[str] = None,
                alcance: Optional[str] = None, paso: Optional[str] = None, prueba: Optional[str] = None,
                x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return embudo_testers.sin_celulares(_datos_embudo(db, desde, hasta, alcance, paso, prueba))


@router.get("/api/v1/admin/embudo/celular/{ref}")
def embudo_celular(ref: int, request: Request,
                   x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                   db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    celular = embudo_testers.celular_por_ref(db, ref)
    if celular is None:
        raise HTTPException(404, "No encontrado")
    auditar(request, x_admin_token, "embudo: número completo visto", ref=ref)
    return {"ref": ref, "celular": celular}


@router.get("/admin/embudo.csv")
def embudo_csv(request: Request, desde: Optional[str] = None, hasta: Optional[str] = None,
               alcance: Optional[str] = None, paso: Optional[str] = None, prueba: Optional[str] = None,
               x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
               db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    datos = _datos_embudo(db, desde, hasta, alcance, paso, prueba)
    f = datos["filtros"]
    auditar(request, x_admin_token, "embudo: CSV exportado", filas=datos["total"],
            desde=f["desde"] or "-", hasta=f["hasta"] or "-", alcance=f["alcance"],
            paso=f["paso"] or "-", prueba="si" if f["incluir_prueba"] else "no")
    nombre = f"pagook_embudo_{datetime.now(timezone.utc):%Y%m%d}.csv"
    return Response(embudo_testers.a_csv(datos), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


def _json_script(datos: dict) -> str:
    # "</" escapado: un nombre de empresa no puede cerrar el <script>.
    return json.dumps(datos, ensure_ascii=False).replace("</", "<\\/")


@router.get("/admin/embudo", response_class=HTMLResponse)
def embudo_html(request: Request, desde: Optional[str] = None, hasta: Optional[str] = None,
                alcance: Optional[str] = None, paso: Optional[str] = None, prueba: Optional[str] = None,
                db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/embudo", "Embudo de testers"), status_code=401)
    datos = embudo_testers.sin_celulares(_datos_embudo(db, desde, hasta, alcance, paso, prueba))
    return HTMLResponse(_PLANTILLA_EMBUDO.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(datos)))


# ---------------------------------------------------------------- marcas

@router.get("/api/v1/admin/marcas")
def marcas_json(request: Request, prueba: Optional[str] = None,
                x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return confiabilidad_marcas.calcular(db, incluir_prueba=_si(prueba))


@router.get("/admin/marcas", response_class=HTMLResponse)
def marcas_html(request: Request, prueba: Optional[str] = None, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/marcas", "Celulares por marca"), status_code=401)
    datos = confiabilidad_marcas.calcular(db, incluir_prueba=_si(prueba))
    return HTMLResponse(_PLANTILLA_MARCAS.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(datos)))


# ---------------------------------------------------------------- plantillas

_NAV = """
      <a class="boton" href="/admin/embudo">Embudo</a>
      <a class="boton" href="/admin/marcas">Marcas</a>
      <a class="boton" href="/admin/testers-uso">Uso</a>
      <a class="boton" href="/admin/testers-metricas">Métricas</a>
      <a class="boton" href="/admin/avisos">Avisos</a>
      """ + BOTON_COBROS + """
      <a class="boton" href="/admin/cuentas">Cuentas</a>
      <a class="boton" href="/admin/promociones">Promociones</a>
      <a class="boton" href="/admin/consultas-ia">IA</a>
      <a class="boton" href="/admin/dispositivos/estado">Estado</a>
      <a class="salir" href="/admin/salir">Salir</a>"""

_PLANTILLA_EMBUDO = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Embudo de testers · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1400px; margin:0 auto; }
  .barra { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); }
  .embudo { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin:12px 0; }
  .paso { background:var(--card); border:1px solid var(--borde); border-radius:12px; padding:12px; }
  .paso .n { font-size:26px; font-weight:700; color:var(--ambar-claro); }
  .paso .t { font-size:12px; color:var(--txt-suave); }
  .paso .p { font-size:12px; color:var(--txt-mute); margin-top:4px; }
  .barrita { height:6px; border-radius:3px; background:var(--card-2); margin-top:8px; overflow:hidden; }
  .barrita span { display:block; height:100%; background:var(--ambar); }
  form.filtros { display:flex; gap:8px; flex-wrap:wrap; align-items:end; margin:12px 0; }
  form.filtros label { display:flex; flex-direction:column; font-size:12px; color:var(--txt-suave); gap:4px; }
  form.filtros label.check { flex-direction:row; align-items:center; gap:6px; padding-bottom:6px; }
  td small { display:block; color:var(--txt-mute); font-size:11px; }
  .cel { font-family:ui-monospace,monospace; white-space:nowrap; }
  .ver { padding:2px 8px; font-size:11px; margin-left:6px; }
  .si { color:var(--verde); font-weight:600; } .no { color:var(--txt-mute); }
</style></head>
<body><div class="cont">
  <h1>Embudo de testers</h1>
  <p class="sub" id="sub"></p>
  <div class="barra"><span></span><span>__NAV__</span></div>
  <div class="embudo" id="embudo"></div>
  <form class="filtros" method="get" action="/admin/embudo" id="filtros">
    <label>Desde<input type="date" name="desde" id="f-desde"></label>
    <label>Hasta<input type="date" name="hasta" id="f-hasta"></label>
    <label>Cuentas<select name="alcance" id="f-alcance">
      <option value="todas">Todas</option><option value="independientes">Solo independientes</option></select></label>
    <label>Se quedaron en el paso<select name="paso" id="f-paso"><option value="">Cualquiera</option></select></label>
    <label class="check"><input type="checkbox" name="prueba" value="1" id="f-prueba"> Mostrar revisión y números de prueba</label>
    <button type="submit">Filtrar</button>
    <a class="boton" href="/admin/embudo">Limpiar</a>
    <a class="boton" id="csv" href="/admin/embudo.csv">Exportar CSV</a>
  </form>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <div id="notas"></div>
</div>
<script>
const datos = __DATOS_JSON__;
function esc(s){ return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const NO = '<span class="no">no</span>', SI = t => '<span class="si">sí</span>' + (t ? '<small>'+esc(t)+'</small>' : '');
const f = datos.filtros;
document.getElementById("f-desde").value = f.desde || "";
document.getElementById("f-hasta").value = f.hasta || "";
document.getElementById("f-alcance").value = f.alcance;
document.getElementById("f-prueba").checked = !!f.incluir_prueba;
document.getElementById("f-paso").innerHTML += datos.pasos.map(p =>
  '<option value="'+p.clave+'"'+(p.clave===f.paso?' selected':'')+'>'+esc(p.titulo)+'</option>').join("");
document.getElementById("csv").href = "/admin/embudo.csv" + location.search;
document.getElementById("sub").textContent = "Solo lectura · una fila por número que pidió código desde la app · generado " +
  datos.generado_lima + " (hora de Lima) · " + datos.total + " número(s)" +
  (datos.ocultas_prueba ? " · " + datos.ocultas_prueba + " de prueba/revisión oculto(s)" : "");
const tope = datos.embudo.length ? datos.embudo[0].cantidad : 0;
document.getElementById("embudo").innerHTML = datos.embudo.map(p =>
  '<div class="paso"><div class="n">'+p.cantidad+'</div><div class="t">'+esc(p.titulo)+'</div>' +
  '<div class="p">'+(p.pct_anterior == null ? (p.paso === "codigo" ? "inicio" : "—") : p.pct_anterior+' % del paso anterior')+'</div>' +
  '<div class="barrita"><span style="width:'+(tope ? Math.round(100*p.cantidad/tope) : 0)+'%"></span></div></div>').join("");
const CUENTA = {creo: "Creó cuenta", vinculo: "Se vinculó a una existente"};
const PASO = Object.fromEntries(datos.pasos.map(p => [p.clave, p.titulo]));
function estado(n){
  if (!n.estado) return '<span class="no">—</span>';
  return '<span class="badge b-'+n.estado+'">'+esc(n.estado)+'</span><small>'+esc(n.motivo_estado||"")+'</small>' +
    '<small>'+(n.ultimo_heartbeat_lima ? 'heartbeat '+esc(n.ultimo_heartbeat_lima) : 'sin heartbeat')+'</small>';
}
async function verCelular(btn, ref){
  btn.disabled = true;
  try {
    const r = await fetch("/api/v1/admin/embudo/celular/"+ref, {credentials:"same-origin"});
    if (!r.ok) throw new Error();
    const j = await r.json();
    btn.parentNode.querySelector(".num").textContent = j.celular;
    btn.remove();
  } catch(e) { btn.disabled = false; btn.textContent = "Error"; }
}
document.getElementById("tabla").innerHTML =
  "<thead><tr><th>Primera solicitud</th><th>Celular</th><th>¿Pidió código?</th><th>¿Verificó?</th>" +
  "<th>¿Cuenta?</th><th>¿Equipo vinculado?</th><th>¿Pago real?</th><th>Estado del equipo</th><th>Se quedó en</th></tr></thead><tbody>" +
  (datos.numeros.length ? datos.numeros.map(n =>
    "<tr><td>"+esc(n.primer_codigo_lima)+"</td>" +
    "<td class='cel'><span class='num'>"+esc(n.celular_mascara)+"</span><button type='button' class='ver' onclick='verCelular(this,"+n.ref+")'>Mostrar</button>" +
      (n.motivo_prueba ? "<small>"+esc(n.motivo_prueba)+"</small>" : "")+"</td>" +
    "<td>"+SI(n.codigos_pedidos+" vez/veces")+"</td>" +
    "<td>"+(n.verifico ? SI(n.verifico_lima) : NO)+"</td>" +
    "<td>"+(n.cuenta ? '<span class="si">'+CUENTA[n.cuenta]+'</span><small>'+esc(n.nombre||"")+(n.empresa && n.empresa!==n.nombre ? ' · '+esc(n.empresa) : '')+'</small><small>'+esc(n.rubro_nombre||"Sin rubro")+(n.empresas>1 ? ' · '+n.empresas+' empresas' : '')+'</small>' : NO)+"</td>" +
    "<td>"+(n.tiene_equipo ? SI([n.marca, n.modelo].filter(Boolean).join(" ")) + "<small>Android "+esc(n.android||"?")+" · app "+esc(n.app_version||"?")+(n.equipos>1 ? " · "+n.equipos+" equipos" : "")+"</small>" : NO)+"</td>" +
    "<td>"+(n.pago_real ? SI("primero: "+n.primer_pago_lima) : NO)+"</td>" +
    "<td>"+estado(n)+"</td>" +
    "<td>"+esc(PASO[n.paso]||n.paso)+"</td></tr>"
  ).join("") : "<tr><td colspan='9' class='vacio'>Sin números con estos filtros.</td></tr>") + "</tbody>";
document.getElementById("notas").innerHTML = [
  "El número completo se pide aparte con «Mostrar» y queda registrado. El CSV incluye los números y su exportación también queda registrada.",
  "Pago real: ingreso capturado por el equipo, sin pagos de prueba ni dudosos. Aquí solo se muestra si hubo y la fecha del primero, nunca montos.",
  "Equipo del número: en una cuenta que el número creó, todos sus equipos; en una cuenta existente, los vinculados desde su primer código (o con la misma instalación).",
  "Por defecto se ocultan la cuenta de revisión de Google, las empresas demo y los números de CELULARES_PRUEBA.",
].map(t => '<p class="nota">'+t+'</p>').join("");
</script>
</body></html>""".replace("__NAV__", _NAV)

_PLANTILLA_MARCAS = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Celulares por marca · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1400px; margin:0 auto; }
  .barra { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); }
  td.num, th.num { text-align:right; }
  td small { display:block; color:var(--txt-mute); font-size:11px; }
  tr.marca td { background:var(--bg-2); font-weight:700; }
  tr.modelo td:first-child { padding-left:28px; }
  tr.modelo { cursor:pointer; } tr.modelo:hover td { background:var(--card-2); }
  tr.equipos td { background:var(--bg); padding:6px 12px 12px 40px; }
  tr.equipos table { margin-top:6px; }
  .nivel { white-space:nowrap; font-weight:600; }
  form.filtros { display:flex; gap:10px; align-items:center; font-size:13px; }
</style></head>
<body><div class="cont">
  <h1>Celulares por marca y modelo</h1>
  <p class="sub" id="sub"></p>
  <div class="barra">
    <form class="filtros" method="get" action="/admin/marcas">
      <label><input type="checkbox" name="prueba" value="1" id="f-prueba" onchange="this.form.submit()"> Incluir revisión y demo</label>
    </form>
    <span>__NAV__</span>
  </div>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <div id="notas"></div>
</div>
<script>
const datos = __DATOS_JSON__;
function esc(s){ return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const SD = '<span class="mute">sin datos</span>';
document.getElementById("f-prueba").checked = !!datos.incluir_prueba;
document.getElementById("sub").textContent = "Solo lectura · equipos activos (heartbeat en " + datos.dias_ventana +
  " días; sin archivados) · " + datos.total_equipos + " equipo(s) · generado " + datos.generado_lima + " (hora de Lima)" +
  (datos.excluidos_prueba ? " · " + datos.excluidos_prueba + " de revisión/demo ocultos" : "");
function verde(x){
  if (x.verde_pct == null) return SD;
  const c = x.verde_pct >= datos.umbrales.verde_recomendado ? "verde" : (x.verde_pct >= datos.umbrales.verde_compatible ? "amarillo" : "rojo");
  return '<span class="sem '+c+'">'+x.verde_pct+' %'+(x.verde_aprox ? ' <small>aprox.</small>' : '')+'</span>';
}
function inc(x){
  if (!datos.incidentes_disponibles) return SD;
  return (x.incidentes_por_equipo_dia == null ? SD : esc(x.incidentes_por_equipo_dia)) + '<small>'+x.zombies+' zombies · '+x.alarmas+' alarmas</small>';
}
function causas(x){ return x.causas.length ? x.causas.map(c => esc(c.causa)+' ('+c.veces+')').join('<br>') : SD; }
function nivel(n){ return '<span class="nivel" title="'+esc(n.razon)+'">'+n.icono+' '+esc(n.texto)+'</span><small>'+esc(n.razon)+'</small>'; }
function celdas(x){
  return "<td class='num'>"+x.equipos+"</td><td>"+(x.androids.length ? esc(x.androids.join(", ")) : SD)+"</td>" +
    "<td>"+verde(x)+"<small>"+x.dias_con_datos+" día(s) con datos</small>" +
      (x.cobertura_pct != null ? "<small>cobertura "+x.cobertura_pct+" %"+(x.verde_reportado_pct != null ? " · "+x.verde_reportado_pct+" % al reportar" : "")+"</small>" : "") +
      "</td><td class='num'>"+inc(x)+"</td>" +
    "<td>"+(x.recuperacion_mediana ? esc(x.recuperacion_mediana) : SD)+"</td><td>"+causas(x)+"</td>" +
    "<td>"+(x.motivos_cierre ? esc(x.motivos_cierre) : SD)+"</td><td>"+nivel(x.nivel)+"</td>";
}
function equipos(m){
  return "<table><thead><tr><th>Equipo</th><th>Empresa</th><th>Android</th><th>App</th><th>Verde 7 d</th><th>Zombies / alarmas</th><th>Estado</th></tr></thead><tbody>" +
    m.dispositivos.map(d => "<tr><td>"+esc(d.nombre)+"<small>#"+d.dispositivo_id+"</small></td><td>"+esc(d.empresa)+"</td><td>"+esc(d.android||"?")+"</td><td>"+esc(d.app_version||"?")+"</td>" +
      "<td>"+verde(d)+"</td><td>"+d.zombies+" / "+d.alarmas+"</td>" +
      "<td><span class='badge b-"+d.estado+"'>"+esc(d.estado)+"</span><small>"+esc(d.ultimo_heartbeat_lima ? "heartbeat "+d.ultimo_heartbeat_lima : "sin heartbeat")+"</small></td></tr>").join("") +
    "</tbody></table>";
}
function alternar(id){ const r = document.getElementById(id); r.hidden = !r.hidden; }
let k = 0;
document.getElementById("tabla").innerHTML =
  "<thead><tr><th>Marca / modelo</th><th class='num'>Equipos</th><th>Android</th><th>% en verde (" + datos.dias_ventana + " d)</th>" +
  "<th class='num'>Incidentes por equipo y día</th><th>Recuperación (mediana)</th><th>Causas frecuentes</th><th>Motivos de cierre</th><th>Nivel sugerido</th></tr></thead><tbody>" +
  (datos.marcas.length ? datos.marcas.map(ma =>
    "<tr class='marca'><td>"+esc(ma.marca)+"</td>"+celdas(ma)+"</tr>" +
    ma.modelos.map(mo => { const id = "eq"+(k++);
      return "<tr class='modelo' onclick=\\"alternar('"+id+"')\\" title='Ver equipos'><td>▸ "+esc(mo.modelo)+"</td>"+celdas(mo)+"</tr>" +
        "<tr class='equipos' id='"+id+"' hidden><td colspan='9'>"+equipos(mo)+"</td></tr>"; }).join("")
  ).join("") : "<tr><td colspan='9' class='vacio'>No hay equipos activos.</td></tr>") + "</tbody>";
const u = datos.umbrales, nv = datos.niveles;
document.getElementById("notas").innerHTML = [
  "Nivel sugerido: "+nv.sin_probar.icono+" si hay menos de "+u.min_equipos+" equipos o menos de "+u.min_dias+" días con datos · " +
    nv.recomendado.icono+" ≥ "+u.verde_recomendado+" % en verde y ≤ "+u.incidentes_max_recomendado+" incidentes por equipo y día · " +
    nv.compatible.icono+" ≥ "+u.verde_compatible+" % · "+nv.problemas.icono+" por debajo.",
  "% en verde: horas en verde del histórico por hora sobre las horas de la ventana (desde el alta si es más reciente); una hora sin heartbeat cuenta como fuera de verde. «aprox.»: sin histórico, se usa el estado actual.",
  "Cobertura: % de horas con heartbeat. «al reportar»: % en verde solo de esas horas. Cobertura baja con «al reportar» alto = el celular se apaga, pierde conexión o Android corta la app; no un fallo de lectura.",
  "Incidentes: zombies y alarmas registrados en los últimos "+datos.dias_ventana+" días. Recuperación: de que empieza a que se cierra solo.",
  "Motivos de cierre: la app todavía no envía «ultimas_salidas» en el heartbeat; aparecerán cuando lo active.",
  "Haz clic en un modelo para ver sus equipos.",
].map(t => '<p class="nota">'+t+'</p>').join("");
</script>
</body></html>""".replace("__NAV__", _NAV)
