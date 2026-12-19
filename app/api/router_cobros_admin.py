"""Cobros de los planes de PagoOK (zWeb-23). Solo superadmin.

  GET  /admin/cobros                                HTML (cookie de /admin/acceso)
  GET  /admin/cobros/{codigo}/comprobante.pdf       boleta o factura
  GET  /api/v1/admin/cobros                         JSON (cookie o X-Admin-Token)
  GET  /api/v1/admin/cobros/por-confirmar           {por_confirmar: n}  contador de los paneles
  POST /api/v1/admin/cobros/{codigo}/confirmar      {pago_id}  «Es este pago»
  POST /api/v1/admin/cobros/{codigo}/rechazar       {motivo}   (lo lee el cliente)
  POST /api/v1/admin/cobros/{codigo}/reintentar     comprobante pendiente

Cada acción queda en el log con la marca AUDITORIA. La lógica está en
app/services/cobros.py y app/services/comprobantes_planes.py.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import CSS_BASE
from app.admin.models import Empresa
from app.api.models_cobro import ABIERTAS, PAGADA, POR_CONFIRMAR, OrdenPago
from app.api.router_embudo_admin import _NAV, _autorizar, _json_script, auditar
from app.api.router_pagar import _orden_por_codigo, respuesta_pdf
from app.services import cobros, comprobantes_planes, cuenta_empresa
from app.services.incidentes import fmt_lima

router = APIRouter(tags=["admin-cobros"])
DIAS = 30
ETIQUETAS = {"esperando": "Esperando", "por_confirmar": "Por confirmar", "pagada": "Pagada", "vencida": "Vencida",
             "rechazada": "Rechazada", "cancelada": "Cancelada", "comprobante": "Comprobante pendiente"}


def _estado_visible(o: OrdenPago) -> str:
    """Pagada pero sin boleta o factura: "Comprobante pendiente"."""
    if o.estado == PAGADA and o.cpe_estado in (comprobantes_planes.PENDIENTE, comprobantes_planes.EMITIENDO):
        return "comprobante"
    return o.estado


def _fila(db: Session, o: OrdenPago, empresa: Optional[Empresa], ahora: datetime) -> dict:
    estado = _estado_visible(o)
    fila = {
        "codigo": o.codigo, "estado": estado, "estado_texto": ETIQUETAS[estado],
        "plan": o.plan_nombre, "dias": o.dias, "monto": f"{o.precio:.2f}",
        "empresa_id": o.empresa_id,
        "empresa": (empresa.nombre_comercial or empresa.razon_social) if empresa else "(eliminada)",
        "titular": o.titular, "codigo_seguridad": o.codigo_seguridad,
        "creada_lima": fmt_lima(o.creada_en), "pagada_lima": fmt_lima(o.pagada_en),
        "revision_lima": fmt_lima(o.revision_pedida_en), "motivo": o.motivo,
        "pago_id": o.pago_id, "validada_por": o.validada_por,
        "cpe_tipo": o.cpe_tipo, "cpe_numero": o.cpe_numero, "cpe_listo": o.cpe_estado == comprobantes_planes.EMITIDO,
        "cpe_error": o.cpe_error, "cpe_intentos": o.cpe_intentos, "cpe_sunat": o.cpe_sunat,
        "cpe_proximo_lima": fmt_lima(o.cpe_proximo_en),
    }
    if o.estado == POR_CONFIRMAR:
        creada = cuenta_empresa._aware(o.creada_en)
        fila["candidatos"] = [{
            "pago_id": p.id, "metodo": p.metodo, "titular": p.titular or "",
            "hora_lima": fmt_lima(p.recibido_en), "codigo_seguridad": p.codigo_seguridad,
            "codigo_operacion": p.codigo_operacion,
            "antes_de_la_orden": cuenta_empresa._aware(p.recibido_en) < creada,
        } for p in cobros.candidatos_admin(db, o, ahora)]
    return fila


def calcular(db: Session, ahora: Optional[datetime] = None) -> dict:
    """Órdenes de los últimos 30 días, más las que siguen abiertas o sin comprobante."""
    ahora = ahora or datetime.now(timezone.utc)
    desde = ahora - timedelta(days=DIAS)
    filas = (
        db.query(OrdenPago, Empresa).outerjoin(Empresa, Empresa.id == OrdenPago.empresa_id)
        .filter(or_(OrdenPago.creada_en >= desde, OrdenPago.pagada_en >= desde, OrdenPago.estado.in_(ABIERTAS),
                    OrdenPago.cpe_estado.in_((comprobantes_planes.PENDIENTE, comprobantes_planes.EMITIENDO))))
        .order_by(OrdenPago.id.desc()).all()
    )
    ordenes = [_fila(db, o, e, ahora) for o, e in filas]
    prioridad = {"por_confirmar": 0, "comprobante": 1}
    ordenes.sort(key=lambda o: prioridad.get(o["estado"], 2))      # estable: dentro, la más nueva primero

    por_dia, por_plan, conteo = defaultdict(lambda: [0, Decimal(0)]), defaultdict(lambda: [0, Decimal(0)]), defaultdict(int)
    for o, _ in filas:
        conteo[_estado_visible(o)] += 1
        if o.estado == PAGADA and cuenta_empresa._aware(o.pagada_en) >= desde:
            dia = cuenta_empresa._aware(o.pagada_en).astimezone(cuenta_empresa.TZ_LIMA).strftime("%Y-%m-%d")
            for grupo, clave in ((por_dia, dia), (por_plan, o.plan_nombre)):
                grupo[clave][0] += 1
                grupo[clave][1] += o.precio
    cobro = cobros.datos_cobro()
    return {
        "generado_lima": fmt_lima(ahora), "dias": DIAS, "ordenes": ordenes,
        "conteo": {k: conteo.get(k, 0) for k in ETIQUETAS}, "etiquetas": ETIQUETAS,
        "total": f"{sum((v[1] for v in por_plan.values()), Decimal(0)):.2f}",
        "por_dia": [{"dia": f"{d[8:]}/{d[5:7]}/{d[:4]}", "ventas": v[0], "total": f"{v[1]:.2f}"}
                    for d, v in sorted(por_dia.items(), reverse=True)],
        "por_plan": [{"plan": p, "ventas": v[0], "total": f"{v[1]:.2f}"}
                     for p, v in sorted(por_plan.items(), key=lambda x: -x[1][1])],
        "cobro_configurado": bool(cobro["medios"]), "empresa_cobro_id": cobros.empresa_cobro_id(),
    }


def _orden(db: Session, codigo: str) -> OrdenPago:
    orden = _orden_por_codigo(db, codigo)
    if orden is None:
        raise HTTPException(404, "Orden no encontrada")
    return orden


@router.get("/api/v1/admin/cobros")
def cobros_json(request: Request, x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return calcular(db)


@router.get("/api/v1/admin/cobros/por-confirmar")
def por_confirmar_json(request: Request, x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                       db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return {"por_confirmar": db.query(OrdenPago.id).filter(OrdenPago.estado == POR_CONFIRMAR).count()}


@router.post("/api/v1/admin/cobros/{codigo}/confirmar")
def confirmar(codigo: str, request: Request, payload: dict = Body(...),
              x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
              db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    try:
        pago_id = int(payload.get("pago_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "Falta el pago.")
    try:
        orden = cobros.confirmar_admin(db, _orden(db, codigo).id, pago_id)
    except cobros.CobroError as exc:
        raise HTTPException(409, str(exc))
    auditar(request, x_admin_token, "cobros: pago confirmado a mano", orden=orden.codigo, pago=pago_id)
    return {"ok": True, "estado": orden.estado, "plan_hasta": cuenta_empresa.fecha_lima(orden.plan_hasta)}


@router.post("/api/v1/admin/cobros/{codigo}/rechazar")
def rechazar(codigo: str, request: Request, payload: dict = Body(...),
             x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
             db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    try:
        orden = cobros.rechazar(db, _orden(db, codigo).id, payload.get("motivo"))
    except cobros.CobroError as exc:
        raise HTTPException(409, str(exc))
    auditar(request, x_admin_token, "cobros: orden rechazada", orden=orden.codigo)
    return {"ok": True, "estado": orden.estado}


@router.post("/api/v1/admin/cobros/{codigo}/reintentar")
def reintentar(codigo: str, request: Request,
               x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
               db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    orden = _orden(db, codigo)
    listo = comprobantes_planes.reintentar(db, orden.id)
    orden = db.get(OrdenPago, orden.id, populate_existing=True)
    auditar(request, x_admin_token, "cobros: reintento de comprobante", orden=orden.codigo, emitido=listo)
    return {"ok": listo, "numero": orden.cpe_numero,
            "error": None if listo else (orden.cpe_error or "Hay un intento en curso. Espera un minuto.")}


@router.get("/admin/cobros", response_class=HTMLResponse)
def cobros_html(request: Request, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/cobros", "Cobros"), status_code=401)
    return HTMLResponse(_PLANTILLA.replace("__CSS_BASE__", CSS_BASE)
                        .replace("__DATOS_JSON__", _json_script(calcular(db))),
                        headers={"Cache-Control": "no-store"})


@router.get("/admin/cobros/{codigo}/comprobante.pdf")
def comprobante_pdf(codigo: str, request: Request, db: Session = Depends(get_db)):
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login("/admin/cobros", "Cobros"), status_code=401)
    return respuesta_pdf(request, _orden(db, codigo))


_PLANTILLA = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Cobros · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1300px; margin:0 auto; }
  .barra { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); }
  .filtros { display:flex; gap:8px; flex-wrap:wrap; }
  .filtros button.activo { border-color:var(--ambar); color:var(--ambar-claro); }
  td small { display:block; color:var(--txt-mute); font-size:12px; }
  .monto { font-weight:700; white-space:nowrap; }
  .cand { border-top:1px solid var(--borde); padding:8px 0; display:flex; justify-content:space-between; gap:12px; align-items:center; flex-wrap:wrap; }
  tr.detalle td { background:var(--bg-2); }
  .totales { display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr)); gap:0 20px; align-items:start; }
  .peligro { color:var(--rojo); }
</style></head>
<body><div class="cont">
  <h1>Cobros</h1>
  <p class="sub" id="sub"></p>
  <div class="barra"><span class="filtros" id="filtros"></span><span>__NAV__</span></div>
  <p class="nota malo" id="falta" hidden></p>
  <div class="tabla-scroll"><table id="tabla"></table></div>
  <div class="totales">
    <div><h2>Cobrado por día</h2><table id="porDia"></table></div>
    <div><h2>Cobrado por plan</h2><table id="porPlan"></table></div>
  </div>
  <p class="nota">«Es este pago» hace lo mismo que la validación automática: usa el pago, suma los días y emite el comprobante. Un pago usado aquí no lo puede usar el Club ni otro producto. Solo se ofrecen pagos del mismo monto que nadie usó.</p>
</div>
<script>
const datos = __DATOS_JSON__;
function esc(s){ return String(s == null ? "" : s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const $ = id => document.getElementById(id);
const COLOR = { esperando:"c-sin", por_confirmar:"c-amarillo", pagada:"c-verde", comprobante:"c-amarillo", vencida:"c-sin", rechazada:"c-rojo", cancelada:"c-sin" };
const VIA = { codigo:"código de Yape", nombre:"nombre y monto", admin:"confirmado a mano" };
let filtro = "";
$("sub").textContent = "Últimos " + datos.dias + " días · S/ " + datos.total + " cobrados · generado " + datos.generado_lima + " (hora de Lima)";
if (!datos.cobro_configurado) {
  $("falta").hidden = false;
  $("falta").textContent = "Faltan los números de cobro (PAGOOK_COBRO_YAPE y PAGOOK_COBRO_PLIN): la página de pago no crea órdenes.";
}
function comprobante(o) {
  if (o.cpe_tipo === "ninguno") return '<span class="mute">No pidió</span>';
  if (o.cpe_listo) return '<a href="/admin/cobros/' + o.codigo + '/comprobante.pdf" target="_blank" rel="noopener">' + esc(o.cpe_numero || o.cpe_tipo) + "</a>" +
    "<small class='" + (o.cpe_sunat === "rechazado" ? "peligro" : "") + "'>SUNAT: " + esc(o.cpe_sunat || "sin dato") + "</small>" +
    (o.cpe_error ? "<small class='peligro'>" + esc(o.cpe_error) + "</small>" : "");
  if (o.estado !== "comprobante") return '<span class="mute">' + esc(o.cpe_tipo) + "</span>";
  return esc(o.cpe_tipo) + "<small>" + esc(o.cpe_error || "Se emite en unos segundos") + "</small>" +
    "<button onclick=\\"accion('" + o.codigo + "','reintentar')\\">Reintentar</button>";
}
function detalle(o) {
  if (o.estado !== "por_confirmar") return "";
  const lista = (o.candidatos || []).map(p =>
    "<div class='cand'><span><b>" + esc(p.metodo) + "</b> · " + esc(p.titular || "sin nombre") + " · " + esc(p.hora_lima) +
    (p.codigo_seguridad ? " · código " + esc(p.codigo_seguridad) : "") + (p.codigo_operacion ? " · operación " + esc(p.codigo_operacion) : "") +
    (p.antes_de_la_orden ? " <span class='medio'>(antes de la orden)</span>" : "") +
    "<small class='mute'>Pago " + p.pago_id + "</small></span>" +
    "<button onclick=\\"confirmar('" + o.codigo + "'," + p.pago_id + ")\\">Es este pago</button></div>").join("");
  return "<tr class='detalle'><td colspan='7'>" + (o.motivo ? "<b>" + esc(o.motivo) + "</b> " : "") +
    (o.revision_lima ? "Pidió revisión: " + esc(o.revision_lima) + ". " : "") +
    (o.codigo_seguridad ? "Código que escribió: " + esc(o.codigo_seguridad) + ". " : "") +
    (lista || "<div class='vacio'>No hay pagos de S/ " + esc(o.monto) + " sin usar en las últimas 24 h.</div>") +
    "<div class='cand'><span></span><button class='peligro' onclick=\\"rechazar('" + o.codigo + "')\\">Rechazar</button></div></td></tr>";
}
function pintar() {
  $("filtros").innerHTML = ["", ...Object.keys(datos.etiquetas)].map(k =>
    "<button class='" + (k === filtro ? "activo" : "") + "' onclick=\\"filtro='" + k + "';pintar()\\">" +
    (k ? datos.etiquetas[k] + " " + datos.conteo[k] : "Todas " + datos.ordenes.length) + "</button>").join("");
  const filas = datos.ordenes.filter(o => !filtro || o.estado === filtro);
  $("tabla").innerHTML = "<thead><tr><th>Orden</th><th>Estado</th><th>Empresa</th><th>Plan</th><th>Monto</th><th>Pago</th><th>Comprobante</th></tr></thead><tbody>" +
    (filas.map(o => "<tr><td>" + esc(o.codigo) + "<small>" + esc(o.creada_lima) + "</small></td>" +
      "<td><span class='chip " + COLOR[o.estado] + "'>" + esc(o.estado_texto) + "</span>" +
      (o.estado === "rechazada" && o.motivo ? "<small>" + esc(o.motivo) + "</small>" : "") + "</td>" +
      "<td>" + esc(o.empresa) + "<small>Paga: " + esc(o.titular || "—") + "</small></td>" +
      "<td>" + esc(o.plan) + "<small>" + o.dias + " días</small></td><td class='monto'>S/ " + esc(o.monto) + "</td>" +
      "<td>" + (o.pagada_lima ? esc(o.pagada_lima) + "<small>Pago " + esc(o.pago_id || "—") + " · " + esc(VIA[o.validada_por] || "") + "</small>" : "<span class='mute'>—</span>") + "</td>" +
      "<td>" + comprobante(o) + "</td></tr>" + detalle(o)).join("") || "<tr><td colspan='7' class='vacio'>Sin órdenes.</td></tr>") + "</tbody>";
}
const tabla = (id, campo, titulo, filas) => $(id).innerHTML = "<thead><tr><th>" + titulo + "</th><th>Ventas</th><th>Total</th></tr></thead><tbody>" +
  (filas.map(f => "<tr><td>" + esc(f[campo]) + "</td><td>" + f.ventas + "</td><td class='monto'>S/ " + esc(f.total) + "</td></tr>").join("") ||
   "<tr><td colspan='3' class='vacio'>Sin ventas todavía.</td></tr>") + "</tbody>";
async function accion(codigo, que, cuerpo) {
  const r = await fetch("/api/v1/admin/cobros/" + codigo + "/" + que, { method:"POST", credentials:"same-origin",
    headers:{ "Content-Type":"application/json" }, body: JSON.stringify(cuerpo || {}) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.ok === false) alert(d.error || (typeof d.detail === "string" ? d.detail : "No se pudo completar."));
  location.reload();
}
function confirmar(codigo, pago) { if (confirm("¿El pago " + pago + " es de la orden " + codigo + "? Se activará el plan.")) accion(codigo, "confirmar", { pago_id: pago }); }
function rechazar(codigo) { const m = prompt("Motivo del rechazo (el cliente lo va a leer):"); if (m) accion(codigo, "rechazar", { motivo: m }); }
pintar(); tabla("porDia", "dia", "Día", datos.por_dia); tabla("porPlan", "plan", "Plan", datos.por_plan);
</script>
</body></html>""".replace("__NAV__", _NAV)
