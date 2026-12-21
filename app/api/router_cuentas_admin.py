"""Cuentas y promociones del panel. Solo superadmin.

  GET  /admin/cuentas                             HTML (cookie de /admin/acceso)
  GET  /admin/promociones                         HTML
  GET  /api/v1/admin/cuentas                      JSON (cookie o X-Admin-Token)
  POST /api/v1/admin/empresas/{id}/contrato       {"activo": true|false}  Cobro por contrato
  POST /api/v1/admin/empresas/{id}/avanzado       {"activo": true|false}  Panel avanzado
  POST /api/v1/admin/empresas/{id}/interna        {"activo": true|false}  Interna (fuera de cifras)
  POST /api/v1/admin/empresas/{id}/archivada      {"activo": true|false}  Archivar / Recuperar
  GET  /admin/cuentas?ver=archivadas              las archivadas, con «Recuperar»
  GET  /api/v1/admin/promociones
  POST /api/v1/admin/promociones                  {texto, imagen_base64, inicio, fin}
  POST /api/v1/admin/promociones/{id}/activa      {"activo": true|false}
  POST /api/v1/admin/promociones/{id}/eliminar

Cada cambio queda en el log con la marca AUDITORIA.
"""
from __future__ import annotations

import base64
import binascii
from datetime import date
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.admin import superadmin
from app.admin.db import get_db
from app.admin.estilo_oscuro import CSS_BASE
from app.admin.models import Empresa
from app.api.models_mi_plan import Promocion
from app.api.router_embudo_admin import _NAV, _autorizar, _json_script, auditar
from app.services import cuenta_empresa, mi_plan, uso_testers

router = APIRouter(tags=["admin-cuentas"])

MAX_IMAGEN = 150 * 1024
MAX_TEXTO = 160


def _activo(payload: dict) -> bool:
    if not isinstance(payload.get("activo"), bool):
        raise HTTPException(400, "Falta 'activo' (true o false)")
    return payload["activo"]


def _empresa(db: Session, empresa_id: int) -> Empresa:
    e = db.get(Empresa, empresa_id)
    if e is None:
        raise HTTPException(404, "Empresa no encontrada")
    return e


# =============================================================
# CUENTAS
# =============================================================

def _cuentas(db: Session, archivadas: bool = False) -> dict:
    filas, cuantas_archivadas = [], 0
    for e in db.query(Empresa).order_by(Empresa.id):
        cuantas_archivadas += cuenta_empresa.archivada(e)
        if cuenta_empresa.archivada(e) != archivadas:
            continue
        fijo = cuenta_empresa.nunca_vence(e)
        filas.append({
            "id": e.id, "nombre": e.nombre_comercial or e.razon_social, "razon_social": e.razon_social,
            "id_fiscal": e.id_fiscal, "cuenta": uso_testers.texto_cuenta(e),
            "sin_vencimiento": (e.estado_cuenta == cuenta_empresa.ACTIVA and e.plan_hasta is None
                                and not cuenta_empresa.por_contrato(e)),
            "ve_pagar": cuenta_empresa.motivo_sin_pago(e) is None, "contrato": cuenta_empresa.por_contrato(e),
            "contrato_fijo": fijo, "avanzado": bool(e.panel_avanzado), "interna": bool(e.es_interna),
            "archivable": not (cuenta_empresa.es_principal(e) or e.es_cuenta_revision),
            "archivada": f"{cuenta_empresa._aware(e.archivada_en).astimezone(cuenta_empresa.TZ_LIMA):%d/%m/%Y}"
                         if e.archivada_en else None,
        })
    return {"cuentas": filas, "ver_archivadas": archivadas, "archivadas": cuantas_archivadas}


@router.get("/api/v1/admin/cuentas")
def cuentas_json(request: Request, ver: str = "", x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                 db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return _cuentas(db, ver == "archivadas")


@router.post("/api/v1/admin/empresas/{empresa_id}/contrato")
def cambiar_contrato(empresa_id: int, request: Request, payload: dict = Body(...),
                     x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                     db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    activo, e = _activo(payload), _empresa(db, empresa_id)
    try:
        cuenta_empresa.poner_contrato(e, activo)
    except cuenta_empresa.CuentaError as exc:
        raise HTTPException(409, str(exc))
    db.commit()
    auditar(request, x_admin_token, "cuenta: cobro por contrato", empresa=empresa_id, activo=activo)
    return {"ok": True, "contrato": activo, "cuenta": uso_testers.texto_cuenta(e)}


@router.post("/api/v1/admin/empresas/{empresa_id}/avanzado")
def cambiar_avanzado(empresa_id: int, request: Request, payload: dict = Body(...),
                     x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                     db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    activo = _activo(payload)
    _empresa(db, empresa_id).panel_avanzado = activo
    db.commit()
    auditar(request, x_admin_token, "cuenta: panel avanzado", empresa=empresa_id, activo=activo)
    return {"ok": True, "avanzado": activo}


@router.post("/api/v1/admin/empresas/{empresa_id}/interna")
def cambiar_interna(empresa_id: int, request: Request, payload: dict = Body(...),
                    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                    db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    activo = _activo(payload)
    _empresa(db, empresa_id).es_interna = activo
    db.commit()
    auditar(request, x_admin_token, "cuenta: interna", empresa=empresa_id, activo=activo)
    return {"ok": True, "interna": activo}


@router.post("/api/v1/admin/empresas/{empresa_id}/archivada")
def cambiar_archivada(empresa_id: int, request: Request, payload: dict = Body(...),
                      x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                      db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    activo, e = _activo(payload), _empresa(db, empresa_id)
    try:
        cuenta_empresa.archivar(e, activo)
    except cuenta_empresa.CuentaError as exc:
        raise HTTPException(409, str(exc))
    db.commit()
    auditar(request, x_admin_token, "cuenta: " + ("archivada" if activo else "recuperada"), empresa=empresa_id)
    return {"ok": True, "archivada": activo}


# =============================================================
# PROMOCIONES
# =============================================================

def _tipo_imagen(datos: bytes) -> str | None:
    """Por el contenido, no por el nombre. Solo formatos que no ejecutan nada (nunca SVG)."""
    if datos.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if datos.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "image/webp"
    return None


def _promociones(db: Session) -> dict:
    hoy, filas, visible = mi_plan.hoy_lima(), [], True
    for p in db.query(Promocion).order_by(Promocion.id.desc()):
        if not p.activa:
            estado = "Apagada"
        elif p.inicio > hoy:
            estado = "Programada"
        elif p.fin < hoy:
            estado = "Terminada"
        else:                                   # se muestra una sola: la más nueva
            estado, visible = ("Se ve ahora" if visible else "Tapada por una más nueva"), False
        filas.append({"id": p.id, "texto": p.texto, "inicio": f"{p.inicio:%d/%m/%Y}", "fin": f"{p.fin:%d/%m/%Y}",
                      "activa": bool(p.activa), "estado": estado,
                      "imagen": f"/panel/promocion/{p.id}/imagen" if p.imagen_tipo else None})
    return {"promociones": filas, "hoy": hoy.isoformat(), "max_texto": MAX_TEXTO, "max_imagen": MAX_IMAGEN}


@router.get("/api/v1/admin/promociones")
def promociones_json(request: Request, x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                     db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    return _promociones(db)


@router.post("/api/v1/admin/promociones")
def crear_promocion(request: Request, payload: dict = Body(...),
                    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                    db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    texto = " ".join(str(payload.get("texto") or "").split()) or None
    if texto and len(texto) > MAX_TEXTO:
        raise HTTPException(400, f"El texto puede tener hasta {MAX_TEXTO} letras.")
    try:
        inicio, fin = (date.fromisoformat(str(payload.get(c) or "")) for c in ("inicio", "fin"))
    except ValueError:
        raise HTTPException(400, "Pon la fecha de inicio y la de fin.")
    if fin < inicio:
        raise HTTPException(400, "La fecha de fin es anterior a la de inicio.")
    imagen = tipo = None
    if payload.get("imagen_base64"):
        try:
            imagen = base64.b64decode(str(payload["imagen_base64"]), validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "La imagen no se pudo leer.")
        if len(imagen) > MAX_IMAGEN:
            raise HTTPException(400, "La imagen pesa más de 150 KB.")
        tipo = _tipo_imagen(imagen)
        if tipo is None:
            raise HTTPException(400, "La imagen tiene que ser PNG, JPG o WebP.")
    if not texto and imagen is None:
        raise HTTPException(400, "Pon un texto, una imagen o los dos.")
    p = Promocion(texto=texto, imagen=imagen, imagen_tipo=tipo, inicio=inicio, fin=fin, activa=True)
    db.add(p)
    db.commit()
    auditar(request, x_admin_token, "promoción creada", promocion=p.id, inicio=inicio, fin=fin)
    return {"ok": True, "id": p.id}


def _promocion(db: Session, promocion_id: int) -> Promocion:
    p = db.get(Promocion, promocion_id)
    if p is None:
        raise HTTPException(404, "Promoción no encontrada")
    return p


@router.post("/api/v1/admin/promociones/{promocion_id}/activa")
def activar_promocion(promocion_id: int, request: Request, payload: dict = Body(...),
                      x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                      db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    activo = _activo(payload)
    _promocion(db, promocion_id).activa = activo
    db.commit()
    auditar(request, x_admin_token, "promoción", promocion=promocion_id, activa=activo)
    return {"ok": True, "activa": activo}


@router.post("/api/v1/admin/promociones/{promocion_id}/eliminar")
def eliminar_promocion(promocion_id: int, request: Request, payload: dict = Body(...),
                       x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
                       db: Session = Depends(get_db)):
    _autorizar(request, x_admin_token)
    db.delete(_promocion(db, promocion_id))
    db.commit()
    auditar(request, x_admin_token, "promoción eliminada", promocion=promocion_id)
    return {"ok": True}


# =============================================================
# PÁGINAS
# =============================================================

def _pagina(request: Request, db: Session, ruta: str, titulo: str, cuerpo: str, datos) -> HTMLResponse:
    if not superadmin.sesion_valida(request):
        return HTMLResponse(superadmin.html_login(ruta, titulo), status_code=401)
    return HTMLResponse(_PLANTILLA.replace("__CSS_BASE__", CSS_BASE).replace("__TITULO__", titulo)
                        .replace("__CUERPO__", cuerpo).replace("__DATOS_JSON__", _json_script(datos(db))),
                        headers={"Cache-Control": "no-store"})


@router.get("/admin/cuentas", response_class=HTMLResponse)
def cuentas_html(request: Request, ver: str = "", db: Session = Depends(get_db)):
    archivadas = ver == "archivadas"
    return _pagina(request, db, "/admin/cuentas" + ("?ver=archivadas" if archivadas else ""),
                   "Cuentas archivadas" if archivadas else "Cuentas", _CUENTAS, lambda d: _cuentas(d, archivadas))


@router.get("/admin/promociones", response_class=HTMLResponse)
def promociones_html(request: Request, db: Session = Depends(get_db)):
    return _pagina(request, db, "/admin/promociones", "Promociones", _PROMOCIONES, _promociones)


_PLANTILLA = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>__TITULO__ · pagoOK</title>
<style>
__CSS_BASE__
  .cont { max-width:1100px; margin:0 auto; }
  .barra { display:flex; justify-content:flex-end; flex-wrap:wrap; margin:10px 0 14px; }
  .sub { font-size:13px; color:var(--txt-suave); margin-bottom:12px; }
  td small { display:block; color:var(--txt-mute); font-size:12px; }
  .si { display:inline-flex; align-items:center; gap:8px; cursor:pointer; min-height:32px; }
  .si input { width:20px; height:20px; accent-color:var(--ambar); }
  form.nueva { display:flex; flex-wrap:wrap; gap:12px; align-items:end; margin-bottom:18px; }
  form.nueva label { display:flex; flex-direction:column; gap:4px; font-size:12px; color:var(--txt-suave); }
  form.nueva .largo { flex:1 1 340px; }
  td img { display:block; max-width:96px; max-height:60px; border-radius:8px; }
</style></head>
<body><div class="cont">
  <h1>__TITULO__</h1>
  <div class="barra"><span>__NAV__</span></div>
  __CUERPO__
</div>
</body></html>""".replace("__NAV__", _NAV)

_JS = """
const datos = __DATOS_JSON__;
function esc(s){ return String(s == null ? "" : s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
async function mandar(url, cuerpo) {
  const r = await fetch(url, { method:"POST", credentials:"same-origin", headers:{ "Content-Type":"application/json" }, body: JSON.stringify(cuerpo || {}) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) alert(typeof d.detail === "string" ? d.detail : "No se pudo guardar.");
  return r.ok;
}
"""

_CUENTAS = """<p class="sub" id="explica"></p>
  <p class="sub"><a id="otraVista" href="#"></a></p>
  <div class="tabla-scroll"><table id="tabla"></table></div>
<script>""" + _JS + """
const ARCH = datos.ver_archivadas;
document.getElementById("explica").textContent = ARCH
  ? "Archivadas: nadie entra, sus celulares y claves API no sirven y no salen en estadísticas, ventas, prueba social ni /testers. No se borró nada: «Recuperar» la deja como estaba."
  : "Cobro por contrato: proyectos a medida que se cobran por su propio proyecto; no ven Pagar ni «Mi plan» y nunca vencen por plan. Interna: de PagoOK, para pruebas; queda fuera de estadísticas, ventas, prueba social y /testers. Panel avanzado: muestra Clave API, Correo del banco y «Marcar usado»; el dueño también lo puede cambiar. Archivar: corta el acceso y la saca de las cifras, sin borrar nada.";
const otra = document.getElementById("otraVista");
otra.href = ARCH ? "/admin/cuentas" : "/admin/cuentas?ver=archivadas";
otra.textContent = ARCH ? "← Volver a las cuentas" : "Ver archivadas (" + datos.archivadas + ")";
const casilla = (c, campo, fijo) => '<label class="si"><input type="checkbox" ' + (c[campo] ? "checked " : "") + (fijo ? "disabled " : "") +
  'onchange="cambiar(this,' + c.id + ",'" + campo + '\\')">' + (c[campo] ? "Sí" : "No") + "</label>";
const empresa = c => esc(c.nombre) + "<small>" + (c.razon_social !== c.nombre ? esc(c.razon_social) + " · " : "") + esc(c.id_fiscal || "sin RUC") + "</small>";
const boton = (c, si, texto) => "<button type='button' onclick='archivar(" + c.id + "," + si + ")'>" + texto + "</button>";
document.getElementById("tabla").innerHTML = ARCH
  ? "<thead><tr><th>Empresa</th><th>Archivada el</th><th></th></tr></thead><tbody>" +
    (datos.cuentas.map(c => "<tr><td>" + empresa(c) + "</td><td>" + esc(c.archivada) + "</td><td>" + boton(c, false, "Recuperar") + "</td></tr>").join("") ||
     "<tr><td colspan='3' class='vacio'>No hay cuentas archivadas.</td></tr>") + "</tbody>"
  : "<thead><tr><th>Empresa</th><th>Cuenta</th><th>Ve Pagar</th><th>Cobro por contrato</th><th>Interna</th><th>Panel avanzado</th><th></th></tr></thead><tbody>" +
    datos.cuentas.map(c => "<tr><td>" + empresa(c) + "</td>" +
      "<td>" + esc(c.cuenta) + (c.sin_vencimiento ? "<small>sin vencimiento</small>" : "") + "</td><td>" + (c.ve_pagar ? "Sí" : '<span class="mute">No</span>') + "</td>" +
      "<td>" + casilla(c, "contrato", c.contrato_fijo) + "</td><td>" + casilla(c, "interna", false) + "</td><td>" + casilla(c, "avanzado", false) + "</td>" +
      "<td>" + (c.archivable ? boton(c, true, "Archivar") : "") + "</td></tr>").join("") + "</tbody>";
async function archivar(id, si) {
  const nombre = datos.cuentas.find(c => c.id === id).nombre;
  const aviso = si ? "¿Archivar " + nombre + "? Nadie podrá entrar, sus celulares y claves API dejan de servir y sale de las cifras. No se borra nada; la recuperas desde «Ver archivadas»."
                   : "¿Recuperar " + nombre + "? Vuelve a funcionar como antes de archivarla.";
  if (confirm(aviso) && await mandar("/api/v1/admin/empresas/" + id + "/archivada", { activo: si })) location.reload();
}
async function cambiar(el, id, campo) {
  const nombre = datos.cuentas.find(c => c.id === id).nombre;
  const aviso = campo !== "contrato" ? "" : el.checked
    ? "¿Pasar a " + nombre + " a cobro por contrato? Deja de ver Pagar y «Mi plan», y no vence. Si tenía días de plan o de prueba, se quitan."
    : "¿Quitar el cobro por contrato a " + nombre + "? Queda activa, sin vencimiento, y vuelve a ver Pagar.";
  if ((aviso && !confirm(aviso)) || !await mandar("/api/v1/admin/empresas/" + id + "/" + campo, { activo: el.checked })) { el.checked = !el.checked; return; }
  location.reload();
}
</script>"""

_PROMOCIONES = """<p class="sub">Sale en la tarjeta «Mi plan», solo a quien ve el botón Pagar. Es un aviso: no cambia los precios. Se muestra una a la vez, la más nueva. Nunca sale en la app.</p>
  <form class="nueva" id="nueva">
    <label class="largo">Texto (opcional)<input name="texto" id="texto" placeholder="Ej.: Esta semana, Plan Sabio con regalo"></label>
    <label>Imagen (opcional, hasta 150 KB)<input type="file" id="imagen" accept="image/png,image/jpeg,image/webp"></label>
    <label>Desde<input type="date" name="inicio" id="inicio" required></label>
    <label>Hasta (incluido)<input type="date" name="fin" id="fin" required></label>
    <button type="submit">Crear promoción</button>
  </form>
  <div class="tabla-scroll"><table id="tabla"></table></div>
<script>""" + _JS + """
const $ = id => document.getElementById(id);
$("texto").maxLength = datos.max_texto; $("inicio").value = datos.hoy;
const color = { "Se ve ahora": "c-verde", "Programada": "c-amarillo" };
$("tabla").innerHTML = "<thead><tr><th>Estado</th><th>Texto</th><th>Imagen</th><th>Fechas</th><th></th></tr></thead><tbody>" +
  (datos.promociones.map(p => '<tr><td><span class="chip ' + (color[p.estado] || "c-sin") + '">' + esc(p.estado) + "</span></td><td>" + esc(p.texto || "—") + "</td><td>" +
    (p.imagen ? '<img src="' + esc(p.imagen) + '" alt="">' : "—") + "</td><td>" + esc(p.inicio) + " al " + esc(p.fin) + "</td><td>" +
    '<button onclick="activar(' + p.id + "," + !p.activa + ')">' + (p.activa ? "Apagar" : "Encender") + '</button> <button onclick="eliminar(' + p.id + ')">Eliminar</button></td></tr>').join("") ||
   "<tr><td colspan='5' class='vacio'>Sin promociones: la tarjeta no muestra ningún espacio.</td></tr>") + "</tbody>";
const leer = archivo => new Promise((si, no) => { const l = new FileReader(); l.onload = () => si(l.result.split(",")[1]); l.onerror = no; l.readAsDataURL(archivo); });
$("nueva").addEventListener("submit", async ev => {
  ev.preventDefault();
  const archivo = $("imagen").files[0];
  if (archivo && archivo.size > datos.max_imagen) { alert("La imagen pesa más de 150 KB."); return; }
  if (await mandar("/api/v1/admin/promociones", { texto: $("texto").value, inicio: $("inicio").value, fin: $("fin").value,
        imagen_base64: archivo ? await leer(archivo) : null })) location.reload();
});
async function activar(id, activo) { if (await mandar("/api/v1/admin/promociones/" + id + "/activa", { activo })) location.reload(); }
async function eliminar(id) { if (confirm("¿Eliminar esta promoción?") && await mandar("/api/v1/admin/promociones/" + id + "/eliminar")) location.reload(); }
</script>"""
