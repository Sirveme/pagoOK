"""zWeb-23: planes de PagoOK, validación del pago y comprobantes.

SQLite en memoria; Facturalo y la API de RUC son dobles.
Ejecutar:  python -m unittest tests.test_planes_cobros
"""
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

from tests.test_avisos_desconexion import ADMIN, Base_

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.admin import superadmin
from app.api import router_pagar
from app.api.deps_empresa import COOKIE_SESION, crear_sesion
from app.api.models_cobro import OrdenPago, PlanPagook
from app.api.models_cuenta import CuentaApi, generar_api_key, hash_api_key
from app.api.models_multiempresa import Membresia, Usuario
from app.api.models_pago_uso import PagoUso
from app.api.models_webhook import Dispositivo, PagoDetectado
from app.api.parser import parsear
from app.main import app
from app.services import (
    cobros, comprobantes_planes as cpe, conciliacion, cuenta_empresa, eliminacion, facturalo, ruc_club, vitrina_pagar,
)

VARIABLES = {"PAGOOK_EMPRESA_COBRO_ID": "1", "PAGOOK_COBRO_YAPE": "900 111 222", "PAGOOK_COBRO_PLIN": "900111333",
             "PAGOOK_COBRO_TITULAR": "PERU SISTEMAS PRO EIRL", "CLUB_RUC_API_KEY": "", "FACTURALO_API_KEY": "k",
             "FACTURALO_API_SECRET": "s", "FACTURALO_BASE_URL": ""}
BOLETA = dict(cpe_tipo="boleta", cpe_doc="45678912", cpe_nombre="Rosa Quispe Mamani")
RUC = "20615446565"
LATIDO = {"estado": "verde", "ultimo_ping_guardian_ok": 0, "ultimo_pago_bancario": 0, "pings_fallidos_consecutivos": 0,
          "veces_zombie_total": 0, "manufacturer": "Xiaomi", "modelo": "X", "android_version": "15", "app_version": "1.9.12"}
YAPE = "com.bcp.innovacxion.yapeapp"


class FacturaloFalso:
    """Facturalo en memoria: como el real, NO rechaza referencias repetidas."""
    def __init__(self):
        self.emitidos, self.caido, self.corta_despues = {}, False, False
        self.llamadas = 0

    def buscar(self, ref):
        if self.caido:
            raise facturalo.FacturaloError("Sin respuesta de Facturalo (ConnectTimeout).")
        return next((c for c in self.emitidos.values() if c["ref"] == ref), None)

    def emitir(self, **kw):
        self.llamadas += 1
        n = len(self.emitidos) + 1
        c = {"id": f"id-{n}", "numero_formato": f"BP50-{n:08d}", "estado": "encolado", "igv": 0,
             "total": float(kw["total"]), "ref": kw["referencia"], "datos": kw}
        self.emitidos[c["id"]] = c
        if self.corta_despues:
            raise facturalo.FacturaloError("Sin respuesta de Facturalo (ReadTimeout).")
        return c


class CobrosBase(Base_):
    def setUp(self):
        super().setUp()
        self._env = mock.patch.dict(os.environ, VARIABLES)
        self._env.start()
        router_pagar.reiniciar_limite_ruc()
        ruc_club._cache.clear()
        # La empresa 1 (self.empresa) es la que cobra; la cliente está en prueba.
        self.assertEqual(self.empresa.id, 1)
        self.cliente = self._empresa("bodega-rosa", "Bodega Rosa", "+51922222222")
        cuenta_empresa.iniciar_prueba(self.cliente, self.ahora, dias=3)
        self.db.add_all([
            PlanPagook(codigo="flash", nombre="Flash", precio=Decimal("2.00"), dias=7, orden=1, activo=True,
                       exige_comprobante=False),
            PlanPagook(codigo="ok", nombre="OK", precio=Decimal("5.00"), dias=30, orden=2, activo=True,
                       exige_comprobante=True),
            PlanPagook(codigo="sabio", nombre="Sabio", precio=Decimal("50.00"), dias=365, orden=3, activo=True,
                       exige_comprobante=True),
        ])
        self.db.commit()
        self.fact = FacturaloFalso()
        self._dobles = [mock.patch.object(facturalo, "buscar_por_referencia", self.fact.buscar),
                        mock.patch.object(facturalo, "emitir", self.fact.emitir)]
        for d in self._dobles:
            d.start()

    def tearDown(self):
        for d in self._dobles:
            d.stop()
        self._env.stop()
        super().tearDown()

    def _usuario(self, empresa):
        return self.db.query(Usuario).join(Membresia).filter(Membresia.empresa_id == empresa.id).first()

    def _otra(self):
        otra = self._empresa("otra", "Otra", "+51933333333")
        cuenta_empresa.iniciar_prueba(otra, self.ahora)
        self.db.commit()
        return otra

    def orden(self, plan="ok", titular="Rosa Quispe Mamani", empresa=None, ahora=None, **datos):
        empresa = empresa or self.cliente
        return cobros.crear_orden(self.db, empresa, self._usuario(empresa).id, plan_codigo=plan, titular=titular,
                                  ahora=ahora or self.ahora, **{**BOLETA, **datos})

    def pago(self, monto="5.00", titular="Rosa Quispe Mamani", minutos=2, **kw):
        datos = dict(empresa_id=1, metodo="yape", monto=Decimal(monto), moneda="PEN", titular=titular, tipo="ingreso",
                     recibido_en=(self.ahora + timedelta(minutes=minutos)).replace(tzinfo=None))
        p = PagoDetectado(**{**datos, **kw})
        self.db.add(p)
        self.db.commit()
        return p

    def evaluar(self, orden, minutos=3):
        return cobros.evaluar(self.db, orden.id, self.ahora + timedelta(minutes=minutos))

    def web(self, empresa=None, admin=False):
        c = TestClient(app, follow_redirects=False)
        if empresa is not None:
            c.cookies.set(COOKIE_SESION, crear_sesion(self.db, self._usuario(empresa).id, empresa.id))
        if admin:
            c.cookies.set(superadmin.COOKIE_SUPERADMIN, superadmin._crear_valor())
        return c


class TestDias(CobrosBase):
    def _fecha(self, dt):
        return cuenta_empresa._aware(dt).astimezone(cuenta_empresa.TZ_LIMA).date()

    def test_suma_los_dias_de_la_prueba_vigente(self):
        o = self.orden()
        self.pago()
        self.evaluar(o)
        self.db.refresh(self.cliente)
        self.assertEqual(self.cliente.estado_cuenta, "activa")
        self.assertEqual(self._fecha(self.cliente.plan_hasta), self._fecha(self.ahora + timedelta(days=33)))

    def test_suma_los_dias_del_plan_vigente(self):
        cuenta_empresa.sumar_plan(self.cliente, "ok", 30, self.ahora)
        antes = self.cliente.plan_hasta
        cuenta_empresa.sumar_plan(self.cliente, "flash", 7, self.ahora)
        self.assertEqual(cuenta_empresa._aware(self.cliente.plan_hasta),
                         cuenta_empresa._aware(antes) + timedelta(days=7))

    def test_vencida_cuenta_desde_hoy(self):
        self.cliente.prueba_fin = self.ahora - timedelta(days=20)
        self.assertEqual(cuenta_empresa.refrescar_estado(self.db, self.cliente, self.ahora), "vencida")
        cuenta_empresa.sumar_plan(self.cliente, "flash", 7, self.ahora)
        self.assertEqual(self._fecha(self.cliente.plan_hasta), self._fecha(self.ahora + timedelta(days=7)))

    def test_el_plan_vence_solo_y_los_textos_no_llevan_precio_ni_enlace(self):
        cuenta_empresa.sumar_plan(self.cliente, "flash", 7, self.ahora)
        self.db.commit()
        info = cuenta_empresa.info_cuenta(self.db, self.cliente, self.ahora)
        self.assertEqual(info["estado"], "activa")
        self.assertRegex(info["texto"], r"^Tu plan está activo hasta el \d\d/\d\d/\d{4}\.$")
        info = cuenta_empresa.info_cuenta(self.db, self.cliente, self.ahora + timedelta(days=12))
        self.assertEqual((info["estado"], info["texto"]),
                         ("vencida", "Tu plan terminó. Tu plan se gestiona en tu cuenta de PagoOK."))
        for prohibido in ("S/", "http", "pagar"):
            self.assertNotIn(prohibido, info["texto"])

    def test_prueba_terminada(self):
        info = cuenta_empresa.info_cuenta(self.db, self.cliente, self.ahora + timedelta(days=4))
        self.assertEqual(info["texto"], "Tu prueba terminó. Tu plan se gestiona en tu cuenta de PagoOK.")

    def test_activada_a_mano_no_vence(self):
        cuenta_empresa.sumar_plan(self.cliente, "flash", 7, self.ahora)
        cuenta_empresa.activar(self.cliente)
        self.assertEqual(cuenta_empresa.refrescar_estado(None, self.cliente, self.ahora + timedelta(days=900)), "activa")


class TestNombre(unittest.TestCase):
    def test_coincidencia(self):
        c = cobros.titular_coincide
        self.assertTrue(c("ROSA QUISPE MAMANI", "quispe mamani rosa"))      # orden y mayúsculas
        self.assertTrue(c("José Pérez", "jose perez gutierrez"))            # tildes
        self.assertTrue(c("Rosa Quis*", "Rosa Quispe Mamani"))              # recortado por la billetera
        self.assertFalse(c("Rosa Flores Mamani", "Rosa Quispe Mamani"))     # una palabra contradice
        self.assertFalse(c("Carlos Ruiz", "Rosa Quispe"))
        self.assertIsNone(c("Rosa", "Rosa Quispe"))                         # una sola palabra
        self.assertIsNone(c("Rosa Q.", "Rosa Quispe"))
        self.assertIsNone(c("", "Rosa Quispe"))
        self.assertIsNone(c(None, "Rosa Quispe"))


class TestCoincidencia(CobrosBase):
    def test_vale_desde_cualquier_billetera(self):
        for metodo in ("yape", "plin"):
            o = self.orden()
            p = self.pago(metodo=metodo)
            o = self.evaluar(o)
            self.assertEqual((o.estado, o.validada_por, o.pago_id), ("pagada", "nombre", p.id), metodo)

    def test_unica_por_nombre_activa_sola(self):
        o = self.orden()
        self.pago(titular="Otra Persona Distinta")
        p = self.pago(titular="QUISPE MAMANI ROSA")
        o = self.evaluar(o)
        self.assertEqual((o.estado, o.validada_por, o.pago_id), ("pagada", "nombre", p.id))
        self.db.refresh(p)
        self.assertEqual((p.reclamo_producto, p.reclamo_orden), (cobros.PRODUCTO, o.codigo))
        self.assertEqual(self.db.query(PagoUso).filter_by(pago_id=p.id).one().referencia_externa, o.codigo)

    def test_dos_candidatos_queda_por_confirmar(self):
        o = self.orden()
        self.pago()
        self.pago(minutos=3)
        o = self.evaluar(o, 4)
        self.assertEqual(o.estado, "por_confirmar")
        self.db.refresh(self.cliente)
        self.assertEqual(self.cliente.estado_cuenta, "prueba")

    def test_pago_sin_nombre_queda_por_confirmar(self):
        o = self.orden()
        self.pago(titular="", metodo="plin")
        self.assertEqual(self.evaluar(o).estado, "por_confirmar")

    def test_dos_ordenes_para_el_mismo_pago_no_se_adivina(self):
        a, b = self.orden(), self.orden(empresa=self._otra())
        self.pago()
        self.assertEqual((self.evaluar(a).estado, self.evaluar(b).estado), ("por_confirmar", "por_confirmar"))

    def test_nunca_por_otro_monto_ni_por_pagos_que_no_valen(self):
        o = self.orden()
        self.pago(monto="4.99")
        self.pago(monto="50.00")
        self.pago(minutos=-1)                           # antes de la orden
        self.pago(es_prueba=True)
        self.pago(tipo="egreso")
        self.pago(tipo_incierto=True)
        self.pago(consumido=True)
        self.pago(empresa_id=self.cliente.id)           # no llegó a la cuenta de cobro
        self.pago(confirmacion_usuario="confirmado_interno")
        self.assertEqual(self.evaluar(o).estado, "esperando")

    def test_fuera_de_los_10_minutos_no_es_automatico(self):
        o = self.orden()
        self.pago(minutos=11)
        self.assertEqual(self.evaluar(o, 12).estado, "esperando")
        o = cobros.volver_a_buscar(self.db, o.id, self.ahora + timedelta(minutes=12))
        self.assertEqual(o.estado, "pagada")

    def test_codigo_de_seguridad(self):
        o = self.orden(titular="Nombre Que No Calza")
        bueno = self.pago(titular="Rosa Quispe", minutos=20, codigo_seguridad="135")
        self.pago(titular="Luis Soto", minutos=21, codigo_operacion="00012999")
        o = cobros.guardar_codigo(self.db, o.id, "135", self.ahora + timedelta(minutes=22))
        self.assertEqual((o.estado, o.validada_por, o.pago_id), ("pagada", "codigo", bueno.id))

    def test_codigo_por_los_ultimos_3_de_la_operacion(self):
        o = self.orden(titular="Nombre Que No Calza")
        self.pago(titular="Luis Soto", codigo_operacion="00012999")
        self.assertEqual(cobros.guardar_codigo(self.db, o.id, "999", self.ahora).estado, "pagada")

    def test_codigo_repetido_o_de_plin_no_activa(self):
        o = self.orden(titular="Nombre Que No Calza")
        self.pago(titular="Ana Beltran", metodo="plin", codigo_operacion="1135")
        self.assertEqual(cobros.guardar_codigo(self.db, o.id, "135", self.ahora).estado, "esperando")
        self.pago(titular="Luis Soto", codigo_seguridad="135")
        self.pago(titular="Ana Paz", codigo_seguridad="135")
        self.assertEqual(self.evaluar(o).estado, "por_confirmar")

    def test_si_el_codigo_contradice_no_vale_el_nombre(self):
        o = self.orden()
        cobros.guardar_codigo(self.db, o.id, "135", self.ahora)
        self.pago(codigo_seguridad="777")
        self.assertEqual(self.evaluar(o).estado, "esperando")

    def test_tope_de_codigos(self):
        o = self.orden()
        for c in ("001", "002", "003", "004", "005"):
            cobros.guardar_codigo(self.db, o.id, c, self.ahora)
        for c in ("006", "12a"):
            with self.assertRaises(cobros.CobroError):
                cobros.guardar_codigo(self.db, o.id, c, self.ahora)

    def test_vence_a_las_24_horas_pero_no_si_esta_por_confirmar(self):
        o = self.orden()
        self.assertEqual(self.evaluar(o, 24 * 60 - 1).estado, "esperando")
        self.assertEqual(self.evaluar(o, 24 * 60).estado, "vencida")
        o = cobros.pedir_revision(self.db, o.id, self.ahora + timedelta(hours=25))
        self.assertEqual(o.estado, "por_confirmar")
        self.assertEqual(self.evaluar(o, 72 * 60).estado, "por_confirmar")

    def test_el_aviso_que_llega_activa_el_plan(self):
        self.db.add(Dispositivo(empresa_id=1, token="tok_cobro", nombre="Xiaomi", activo=True))
        self.db.commit()
        o = self.orden(plan="flash", ahora=datetime.now(timezone.utc) - timedelta(minutes=1), cpe_tipo="ninguno")
        r = TestClient(app).post("/api/v1/notificaciones/inbound", headers={"X-Device-Token": "tok_cobro"}, json={
            "package": YAPE, "titulo": "Confirmación de Pago",
            "texto": "Yape! Rosa Quispe Mamani te envió un pago por S/ 2. El cód. de seguridad es: 135"})
        self.assertEqual(r.status_code, 200, r.text)
        self.db.expire_all()
        self.assertEqual(self.db.get(OrdenPago, o.id).estado, "pagada")
        self.assertEqual(self.db.get(PagoDetectado, r.json()["pago_id"]).codigo_seguridad, "135")

    def test_parser_codigo_de_seguridad(self):
        p = parsear(YAPE, "Confirmación de Pago",
                    "Yape! JUAN PEREZ te envió un pago por S/ 5. El cód. de seguridad es: 049")
        self.assertEqual(p["codigo_seguridad"], "049")


class TestReclamo(CobrosBase):
    """Un pago se usa UNA vez, sea del Club, del panel o de PagoOK."""
    def setUp(self):
        super().setUp()
        llave = generar_api_key()
        self.db.add(CuentaApi(empresa_id=1, nombre="ClubDeContadores-ok", api_key_hash=hash_api_key(llave), activa=True))
        self.db.commit()
        self.api = TestClient(app, headers={"X-API-Key": llave})

    def test_pago_reclamado_dos_veces_falla(self):
        p = self.pago()
        self.assertTrue(conciliacion.reclamar_fila(self.db, p.id, 1, cobros.PRODUCTO, "PK-1000"))
        self.assertFalse(conciliacion.reclamar_fila(self.db, p.id, 1, cobros.PRODUCTO, "PK-2000"))

    def test_dos_ordenes_no_usan_el_mismo_pago(self):
        otra = self._otra()
        a, b, p = self.orden(), self.orden(empresa=otra, titular="Ana Paz"), self.pago()
        cobros.confirmar_admin(self.db, a.id, p.id, self.ahora + timedelta(minutes=3))
        with self.assertRaises(cobros.CobroError):
            cobros.confirmar_admin(self.db, b.id, p.id, self.ahora + timedelta(minutes=3))
        self.db.refresh(otra)
        self.assertEqual((otra.estado_cuenta, otra.plan_hasta), ("prueba", None))

    def test_si_otro_lo_reclama_en_el_ultimo_instante_no_se_suma_nada(self):
        o, p = self.orden(), self.pago()
        with mock.patch.object(cobros, "reclamar_fila", return_value=False):
            self.assertEqual(self.evaluar(o).estado, "esperando")
        self.db.add(PagoUso(pago_id=p.id, empresa_id=1, sistema_que_uso="X", referencia_externa="1"))
        self.db.commit()
        with mock.patch.object(cobros, "decidir", return_value=(p, "nombre")):   # segunda barrera: UNIQUE(pago_id)
            self.assertEqual(self.evaluar(o).estado, "esperando")
        self.db.refresh(self.cliente)
        self.assertIsNone(self.cliente.plan_hasta)

    def test_pago_del_club_no_lo_usa_pagook(self):
        for ruta, cuerpo in (("reclamar", {}), ("marcar-usado", {"referencia_externa": "SUSC-9"})):
            with self.subTest(ruta):
                p = self.pago()
                r = self.api.post(f"/api/v1/pagos/{p.id}/{ruta}", json=cuerpo)
                self.assertEqual(r.status_code, 200, r.text)
                self.db.expire_all()
                self.assertEqual(p.reclamo_producto, "ClubDeContadores-ok")
        o = self.orden()
        self.assertEqual(self.evaluar(o).estado, "esperando")
        with self.assertRaises(cobros.CobroError):
            cobros.confirmar_admin(self.db, o.id, p.id, self.ahora)

    def test_pago_de_pagook_no_lo_usa_el_club_ni_el_panel(self):
        o, p = self.orden(), self.pago()
        self.assertEqual(self.evaluar(o).estado, "pagada")
        self.assertEqual(self.api.post(f"/api/v1/pagos/{p.id}/reclamar").status_code, 409)
        self.assertEqual(self.api.post(f"/api/v1/pagos/{p.id}/marcar-usado",
                                       json={"referencia_externa": "SUSC-9"}).status_code, 409)
        r = self.api.post("/api/v1/pagos/consultar", json={
            "monto": "5.00", "fecha_hora_declarada": (self.ahora + timedelta(minutes=2)).isoformat()}).json()
        self.assertEqual((r["nivel"], r["motivo"]), ("sin_coincidencia", "ya_usado"))
        with self.assertRaises(conciliacion.PagoYaUsado):
            conciliacion.marcar_usado_panel(self.db, empresa_id=1, usuario_nombre="Ana", pago_id=p.id,
                                            referencia_externa="X")

    def test_marcar_usado_desde_el_panel_tambien_deja_la_marca(self):
        p = self.pago()
        conciliacion.marcar_usado_panel(self.db, empresa_id=1, usuario_nombre="Ana", pago_id=p.id,
                                        referencia_externa="B1")
        self.assertEqual(self.api.post(f"/api/v1/pagos/{p.id}/reclamar").status_code, 409)
        self.assertEqual(self.evaluar(self.orden()).estado, "esperando")


class TestComprobante(CobrosBase):
    def pagada(self, **kw):
        o = self.orden(**kw)
        self.pago(monto=str(o.precio))
        return self.evaluar(o)

    def test_emite_una_sola_vez(self):
        o = self.pagada()
        self.assertEqual(o.cpe_estado, "pendiente")
        t = self.ahora + timedelta(minutes=3)
        cpe.ciclo(self.db, t)
        with mock.patch.object(facturalo, "consultar", return_value={"estado": "aceptado"}):
            cpe.ciclo(self.db, t + timedelta(hours=1))
        cpe.reintentar(self.db, o.id, t + timedelta(hours=2))
        self.db.refresh(o)
        self.assertEqual((o.cpe_estado, o.cpe_numero, o.cpe_sunat, self.fact.llamadas),
                         ("emitido", "BP50-00000001", "aceptado", 1))
        d = self.fact.emitidos["id-1"]["datos"]
        self.assertEqual((d["tipo"], d["doc"], d["total"], d["referencia"]),
                         ("boleta", "45678912", Decimal("5.00"), o.codigo))

    def test_si_se_corta_despues_de_emitir_no_hay_segundo_comprobante(self):
        o = self.pagada()
        self.fact.corta_despues = True
        t = self.ahora + timedelta(minutes=3)
        self.assertFalse(cpe.emitir_pendiente(self.db, o.id, t))
        self.fact.corta_despues = False
        self.assertTrue(cpe.emitir_pendiente(self.db, o.id, t + timedelta(minutes=5)))
        self.assertEqual((self.fact.llamadas, len(self.fact.emitidos)), (1, 1))

    def test_facturalo_caido_el_plan_queda_activo_y_se_reintenta(self):
        self.fact.caido = True
        o = self.pagada()
        t = self.ahora + timedelta(minutes=3)
        cpe.ciclo(self.db, t)
        self.db.refresh(o)
        self.db.refresh(self.cliente)
        self.assertEqual((self.cliente.estado_cuenta, o.estado, o.cpe_estado), ("activa", "pagada", "pendiente"))
        self.assertIn("Sin respuesta", o.cpe_error)
        cpe.ciclo(self.db, t + timedelta(minutes=1))                                # todavía no le toca
        self.db.refresh(o)
        self.assertEqual(o.cpe_intentos, 1)
        self.fact.caido = False
        self.assertFalse(cpe.reintentar(self.db, o.id, t + timedelta(seconds=30)))  # muy seguido del anterior
        o.cpe_tomado_en = datetime.now(timezone.utc) - timedelta(minutes=2)
        self.db.commit()
        r = TestClient(app).post(f"/api/v1/admin/cobros/{o.codigo}/reintentar", headers=ADMIN, json={})
        self.assertEqual(r.json(), {"ok": True, "numero": "BP50-00000001", "error": None})

    def test_orden_tomada_por_otro_proceso_no_se_emite_en_paralelo(self):
        o = self.pagada()
        t = self.ahora + timedelta(minutes=3)
        o.cpe_estado, o.cpe_tomado_en = "emitiendo", t
        self.db.commit()
        self.assertFalse(cpe.emitir_pendiente(self.db, o.id, t + timedelta(minutes=1)))
        self.assertEqual(self.fact.llamadas, 0)
        self.assertTrue(cpe.emitir_pendiente(self.db, o.id, t + timedelta(minutes=6)))   # aquel proceso murió

    def test_sin_comprobante_solo_en_flash(self):
        o = self.pagada(plan="flash", cpe_tipo="ninguno")
        cpe.ciclo(self.db, self.ahora + timedelta(minutes=3))
        self.assertEqual((o.estado, o.cpe_estado, self.fact.llamadas), ("pagada", "no_aplica", 0))


class TestClienteFacturalo(unittest.TestCase):
    """El cliente real: solo un 404 explícito permite emitir."""
    def setUp(self):
        e = mock.patch.dict(os.environ, VARIABLES)
        e.start()
        self.addCleanup(e.stop)

    def _con(self, codigo, cuerpo):
        import httpx
        r = httpx.Response(codigo, json=cuerpo, request=httpx.Request("GET", "http://x"))
        return mock.patch.object(facturalo.httpx, "request", return_value=r)

    def test_buscar(self):
        with self._con(404, {"detail": {"codigo": "NOT_FOUND"}}):
            self.assertIsNone(facturalo.buscar_por_referencia("R"))
        for codigo, cuerpo in ((404, {"detail": "Not Found"}), (500, {}), (401, {}), (200, {})):
            with self.subTest(codigo), self._con(codigo, cuerpo), self.assertRaises(facturalo.FacturaloError):
                facturalo.buscar_por_referencia("R")

    def test_emitir_exonerado(self):
        with self._con(200, {"comprobante": {"id": "a", "numero_formato": "FP50-1", "igv": 0, "total": 50}}) as m:
            facturalo.emitir(tipo="factura", doc=RUC, nombre="X", direccion="", descripcion="Plan",
                             total=Decimal("50.00"), referencia="R",
                             fecha_lima=datetime(2026, 12, 19, 10, 0, tzinfo=cuenta_empresa.TZ_LIMA))
        cuerpo, cab = m.call_args.kwargs["json"], m.call_args.kwargs["headers"]
        self.assertEqual((cuerpo["tipo_comprobante"], cuerpo["cliente"]["tipo_documento"]), ("01", "6"))
        self.assertEqual(cuerpo["items"][0]["tipo_afectacion_igv"], "20")
        self.assertEqual(cuerpo["items"][0]["precio_unitario"], 50.0)
        self.assertEqual(cuerpo["serie"], "FP50")
        self.assertEqual((cuerpo["fecha_emision"], cuerpo["referencia_externa"]), ("2026-12-19T10:00:00", "R"))
        self.assertEqual(cab, {"X-API-Key": "k", "X-API-Secret": "s"})

    def test_sin_credenciales(self):
        with mock.patch.dict(os.environ, {"FACTURALO_API_SECRET": ""}), \
                self.assertRaises(facturalo.FacturaloSinConfigurar):
            facturalo.buscar_por_referencia("R")


class ServidorFacturalo:
    """Facturalo por HTTP, como el real: sin serie usa F001/B001, sin afectación
    grava, y un POST con la misma referencia emite un duplicado."""
    def __init__(self):
        self.emitidos, self.llamadas, self.buscar_codigo, self.corta_post = [], [], None, False

    def request(self, metodo, url, json=None, **_):
        import httpx
        ruta = url.split("/api/v1/comprobantes", 1)[1]
        self.llamadas.append((metodo, ruta))

        def resp(codigo, cuerpo):
            return httpx.Response(codigo, json=cuerpo, request=httpx.Request(metodo, url))
        if metodo == "GET":
            if self.buscar_codigo:
                return resp(self.buscar_codigo, {})
            ref = ruta.removeprefix("/buscar/referencia/")
            c = next((c for c in self.emitidos if c["referencia_externa"] == ref), None)
            return resp(200, {"comprobante": c}) if c else resp(404, {"detail": {"codigo": "NOT_FOUND"}})
        serie = json.get("serie") or {"01": "F001", "03": "B001"}[json["tipo_comprobante"]]
        n = 1 + sum(c["serie"] == serie for c in self.emitidos)
        base = sum(i["cantidad"] * i["precio_unitario"] for i in json["items"])
        igv = sum(round(i["cantidad"] * i["precio_unitario"] * 0.18, 2) for i in json["items"]
                  if i.get("tipo_afectacion_igv", "10") == "10")
        self.emitidos.append({"id": f"id-{len(self.emitidos) + 1}", "serie": serie, "numero_formato": f"{serie}-{n:08d}",
                              "estado": "encolado", "igv": igv, "total": base + igv,
                              "referencia_externa": json.get("referencia_externa")})
        if self.corta_post:
            raise httpx.ReadTimeout("corte")
        return resp(200, {"comprobante": self.emitidos[-1]})


class TestContratoFacturalo(CobrosBase):
    """Lo que Facturalo exige a PagoOK, de la orden pagada a la petición HTTP."""
    def setUp(self):
        super().setUp()
        for d in self._dobles:                  # aquí se prueba el cliente real
            d.stop()
        self._dobles = []
        self.srv = ServidorFacturalo()
        p = mock.patch.object(facturalo.httpx, "request", self.srv.request)
        p.start()
        self.addCleanup(p.stop)
        self.t = self.ahora + timedelta(minutes=3)

    def _pagada(self, **kw):
        o = self.orden(**kw)
        self.pago(monto=str(o.precio))
        return self.evaluar(o)

    def _posts(self):
        return sum(m == "POST" for m, _ in self.srv.llamadas)

    def test_serie_exonerado_y_numero_de_orden(self):
        for datos, serie in ((dict(), "BP50"),
                             (dict(cpe_tipo="factura", cpe_doc=RUC, cpe_nombre="PERU SISTEMAS PRO EIRL"), "FP50")):
            with self.subTest(serie):
                o = self._pagada(empresa=self._otra() if serie == "FP50" else None, **datos)
                self.assertTrue(cpe.emitir_pendiente(self.db, o.id, self.t))
                c = self.srv.emitidos[-1]
                self.assertEqual((c["serie"], c["igv"], c["total"], c["referencia_externa"]),
                                 (serie, 0, 5.0, o.codigo))
                self.assertEqual((o.cpe_numero, o.cpe_error), (f"{serie}-00000001", None))

    def test_variables_de_serie_antiguas_no_cambian_la_serie(self):
        o = self._pagada()
        with mock.patch.dict(os.environ, {"FACTURALO_SERIE_BOLETA": "B050"}):
            cpe.emitir_pendiente(self.db, o.id, self.t)
        self.assertEqual(self.srv.emitidos[0]["serie"], "BP50")

    def test_siempre_busca_antes_y_tras_un_corte_no_duplica(self):
        o = self._pagada()
        self.srv.corta_post = True
        self.assertFalse(cpe.emitir_pendiente(self.db, o.id, self.t))
        self.srv.corta_post = False
        self.assertTrue(cpe.emitir_pendiente(self.db, o.id, self.t + timedelta(minutes=5)))
        buscar = ("GET", f"/buscar/referencia/{o.codigo}")
        self.assertEqual(self.srv.llamadas, [buscar, ("POST", ""), buscar])
        self.assertEqual((len(self.srv.emitidos), o.cpe_numero), (1, "BP50-00000001"))

    def test_solo_un_404_permite_emitir(self):
        o = self._pagada()
        for n, codigo in enumerate((500, 401, 503)):
            self.srv.buscar_codigo = codigo
            with self.subTest(codigo):
                self.assertFalse(cpe.emitir_pendiente(self.db, o.id, self.t + timedelta(hours=n)))
                self.assertEqual(self._posts(), 0)
        self.srv.buscar_codigo = None
        self.assertTrue(cpe.reintentar(self.db, o.id, datetime.now(timezone.utc) + timedelta(days=1)))
        self.assertEqual((self._posts(), self.srv.llamadas[-2][0]), (1, "GET"))


class TestOrden(CobrosBase):
    def test_validaciones(self):
        malos = [dict(titular="Rosa"), dict(plan="nada"), dict(cpe_doc="123"), dict(cpe_nombre="Rosa"),
                 dict(cpe_tipo="ninguno"), dict(plan="sabio", cpe_tipo="ninguno"),
                 dict(cpe_tipo="factura", cpe_doc="20615446566", cpe_nombre="X SAC")]
        for datos in malos:
            with self.subTest(datos), self.assertRaises(cobros.CobroError):
                self.orden(**datos)
        self.assertEqual(self.db.query(OrdenPago).count(), 0)

    def test_factura_toma_los_datos_de_nuestra_api(self):
        dato = {"estado": "ok", "razon_social": "PERU SISTEMAS PRO E.I.R.L.", "direccion": "JR. X 1 - IQUITOS"}
        with mock.patch.object(ruc_club, "consultar", return_value=dato):
            o = self.orden(cpe_tipo="factura", cpe_doc=RUC, cpe_nombre="OTRO NOMBRE")
        self.assertEqual((o.cpe_nombre, o.cpe_direccion), (dato["razon_social"], dato["direccion"]))
        with mock.patch.object(ruc_club, "consultar", return_value={"estado": "no_figura"}), \
                self.assertRaises(cobros.CobroError):
            self.orden(cpe_tipo="factura", cpe_doc=RUC, cpe_nombre="OTRO NOMBRE")

    def test_guarda_el_precio_aunque_cambie(self):
        o = self.orden()
        self.db.get(PlanPagook, "ok").precio = Decimal("6.00")
        self.db.commit()
        self.pago()
        o = self.evaluar(o)
        self.assertEqual((o.estado, o.precio), ("pagada", Decimal("5.00")))

    def test_corregir_datos_mantiene_la_orden_y_cambiar_de_plan_crea_otra(self):
        a = self.orden(titular="Rossa Quispe")
        b = self.orden(titular="Rosa Quispe Mamani")
        self.assertEqual((a.id, b.titular), (b.id, "Rosa Quispe Mamani"))
        c = self.orden(plan="sabio")
        self.db.refresh(a)
        self.assertNotEqual(a.id, c.id)
        self.assertEqual((a.estado, c.estado), ("cancelada", "esperando"))

    def test_si_ya_pago_no_se_cancela_al_cambiar_de_plan(self):
        a = self.orden()
        self.pago()
        self.assertEqual(self.orden(plan="sabio", ahora=self.ahora + timedelta(minutes=3)).id, a.id)
        self.db.refresh(a)
        self.assertEqual(a.estado, "pagada")

    def test_tope_de_ordenes(self):
        for i in range(cobros.MAX_ORDENES_DIA):
            self.orden(plan=("ok", "sabio")[i % 2])
        with self.assertRaises(cobros.CobroError):
            self.orden(plan="flash")

    def test_cuentas_que_no_pagan(self):
        o = self.orden()
        p = self.pago(titular="Sin Coincidencia")
        cuenta_empresa.dar_cortesia(self.cliente)
        self.db.commit()
        with self.assertRaises(cobros.CobroError):
            self.orden()
        with self.assertRaises(cobros.CobroError):          # ni a mano: le pondría fecha de fin
            cobros.confirmar_admin(self.db, o.id, p.id, self.ahora)
        self.db.refresh(p)
        self.db.refresh(self.cliente)
        self.assertEqual((p.reclamo_producto, self.cliente.estado_cuenta, self.cliente.plan_hasta),
                         (None, "cortesia", None))


class TestWeb(CobrosBase):
    def test_exige_sesion(self):
        c = self.web()
        self.assertEqual(c.get("/pagar").headers["location"], "/panel/login?siguiente=/pagar")
        self.assertEqual(c.post("/api/v1/pagar/orden", json={}).status_code, 401)

    def test_cortesia_sin_pagina_de_pago_ni_avisos(self):
        cuenta_empresa.dar_cortesia(self.cliente)
        self.db.commit()
        c = self.web(self.cliente)
        r = c.get("/pagar")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/panel"))
        inicio = c.get("/panel").text
        self.assertNotIn("/pagar", inicio)
        self.assertNotIn("Tu plan", inicio)
        r = c.post("/api/v1/pagar/orden", json={"plan": "ok", "titular": "Rosa Quispe", **BOLETA})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.web(self.empresa).get("/pagar").status_code, 303)     # activada a mano

    def test_de_punta_a_punta(self):
        c = self.web(self.cliente)
        self.assertIn('href="/pagar"', c.get("/panel").text)
        pagina = c.get("/pagar").text
        for texto in ("Plan Flash · 7 días · S/ 2", "Plan OK · 30 días · S/ 5", "Plan Sabio · 365 días · S/ 50"):
            self.assertIn(texto, pagina)
        r = c.post("/api/v1/pagar/orden", json={"plan": "ok", "titular": "Rosa Quispe Mamani", **BOLETA})
        self.assertEqual(r.status_code, 200, r.text)
        codigo = r.json()["codigo"]
        self.assertRegex(codigo, r"^PK-\d{4,6}$")
        pagina = c.get(f"/pagar/{codigo}").text
        for texto in ("S/ 5.00", "Paga a este Yape", "900 111 222", "Esperando tu pago…", codigo, "every 5s"):
            self.assertIn(texto, pagina)
        for texto in ("Plin", "900 111 333", "900111333"):     # PAGOOK_COBRO_PLIN está puesta, pero no se usa
            self.assertNotIn(texto, pagina)
        self.assertEqual(c.get(f"/pagar/{codigo}/estado?visto=esperando-0-0-0-0").status_code, 204)

        self.pago(recibido_en=datetime.now(timezone.utc).replace(tzinfo=None))
        r = c.get(f"/pagar/{codigo}/estado?visto=esperando-0-0-0-0")
        self.assertIn('aria-label="Pago validado"', r.text)
        self.assertRegex(r.text, r"Tu Plan OK está activo hasta el <b>\d\d/\d\d/\d{4}</b>\. Ya puedes cobrar tranquilo\.")
        self.assertIn("every 5s", r.text)                    # sigue hasta que salga la boleta
        cpe.ciclo(self.db)
        r = c.get(f"/pagar/{codigo}/estado")
        self.assertIn("BP50-00000001", r.text)
        self.assertNotIn("every 5s", r.text)
        self.assertIn("En camino a SUNAT · S/ 5.00", r.text)
        self.assertIn("every 30s", r.text)                   # más lento, hasta que responda SUNAT
        self.db.query(OrdenPago).filter_by(codigo=codigo).update({"cpe_sunat": "aceptado"})
        self.db.commit()
        r = c.get(f"/pagar/{codigo}/estado?visto=pagada-0-1-0-0-encolado")
        self.assertIn("Aceptada por SUNAT · S/ 5.00", r.text)
        self.assertNotIn("hx-get", r.text)
        with mock.patch.object(facturalo, "pdf", return_value=b"%PDF-1.4"):
            r = c.get(f"/pagar/{codigo}/comprobante.pdf")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "application/pdf"))
        self.assertIn("BP50-00000001", c.get("/panel/comprobantes").text)
        self.assertIn("Renovar", c.get("/panel").text)

    def test_vencida_puede_entrar_y_pagar(self):
        self.cliente.prueba_fin = self.ahora - timedelta(days=1)
        self.db.commit()
        c = self.web(self.cliente)
        self.assertIn("Tu prueba terminó.", c.get("/panel").text)
        self.assertEqual(c.get("/pagar").status_code, 200)
        r = c.post("/api/v1/pagar/orden", json={"plan": "flash", "titular": "Rosa Quispe", "cpe_tipo": "ninguno"})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_los_10_minutos_ofrece_opciones(self):
        o = self.orden(ahora=datetime.now(timezone.utc) - timedelta(minutes=11))
        c = self.web(self.cliente)
        pagina = c.get(f"/pagar/{o.codigo}").text
        for texto in ("No encontramos tu pago todavía.", "código de seguridad de Yape", "Ya pagué, revisen mi pago",
                      "Volver a intentar"):
            self.assertIn(texto, pagina)
        self.assertEqual(c.post(f"/api/v1/pagar/orden/{o.codigo}/revision", json={}).json()["estado"], "por_confirmar")
        self.assertIn("por confirmar", c.get(f"/pagar/{o.codigo}").text)

    def test_sin_sesion_solo_el_estado_sin_datos_personales(self):
        o = self.orden()
        otra = self._otra()
        for c in (self.web(), self.web(otra)):
            pagina = c.get(f"/pagar/{o.codigo}").text
            self.assertIn("Esperando tu pago…", pagina)
            for dato in ("Rosa", "Quispe", "45678912", "Bodega", "Ya pagué"):
                self.assertNotIn(dato, pagina)
        c = self.web(otra)
        self.assertEqual(c.post(f"/api/v1/pagar/orden/{o.codigo}/cancelar", json={}).status_code, 404)
        self.assertEqual(c.get(f"/pagar/{o.codigo}/comprobante.pdf").status_code, 404)
        self.assertEqual(c.get("/pagar/PK-0000").status_code, 404)

    def test_solo_el_dueno(self):
        self.db.query(Membresia).filter_by(empresa_id=self.cliente.id).update({"rol": "cajero"})
        self.db.commit()
        c = self.web(self.cliente)
        self.assertIn("Solo el dueño", c.get("/pagar").text)
        self.assertNotIn('href="/pagar"', c.get("/panel").text)
        self.assertEqual(c.post("/api/v1/pagar/orden", json={"plan": "ok"}).status_code, 403)

    def test_recuerda_los_datos_de_la_ultima_compra(self):
        o = self.orden()
        self.pago()
        self.evaluar(o)
        pagina = self.web(self.cliente).get("/pagar").text
        self.assertIn('value="45678912"', pagina)
        self.assertEqual(pagina.count('value="Rosa Quispe Mamani"'), 2)

    def test_sin_numeros_de_cobro_no_se_crean_ordenes(self):
        with mock.patch.dict(os.environ, {"PAGOOK_COBRO_YAPE": ""}):
            c = self.web(self.cliente)
            self.assertIn("todavía no está disponible", c.get("/pagar").text)
            r = c.post("/api/v1/pagar/orden", json={"plan": "ok", "titular": "Rosa Quispe", **BOLETA})
            self.assertEqual(r.status_code, 409)

    def test_ruc(self):
        c = self.web(self.cliente)
        self.assertEqual(c.get("/api/v1/pagar/ruc/20615446566").status_code, 400)
        self.assertEqual(c.get(f"/api/v1/pagar/ruc/{RUC}").json(), {"estado": "no_disponible"})
        self.assertEqual(self.web().get(f"/api/v1/pagar/ruc/{RUC}").status_code, 401)

    def test_heartbeat_dice_el_estado_sin_precio(self):
        cuenta_empresa.sumar_plan(self.cliente, "ok", 30, self.ahora)
        d = self._equipo(self.cliente)
        cuenta = TestClient(app).post("/api/v1/device/heartbeat", headers={"X-Device-Token": d.token},
                                      json=LATIDO).json()["cuenta"]
        self.assertIn("Tu plan está activo hasta el", cuenta["texto"])
        self.assertNotIn("S/", str(cuenta))


class TestVitrina(CobrosBase):
    """zWeb-24: lo que se ve en /pagar."""
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.carpeta = Path(self._tmp.name)
        self._carpeta = mock.patch.object(vitrina_pagar, "CARPETA", self.carpeta)
        self._carpeta.start()

    def tearDown(self):
        self._carpeta.stop()
        self._tmp.cleanup()
        super().tearDown()

    def paso1(self):
        pagina = self.web(self.cliente).get("/pagar").text
        return pagina.split('id="paso1"')[1].split('id="paso2"')[0].replace("&nbsp;", " ")

    def test_textos_de_los_planes(self):
        paso1 = self.paso1()
        for t in ("1 semana", "1 mes", "✓ No pagues S/ 8, ahórrate S/ 3", "1 año", "✓ Te ahorras 2 meses",
                  "★ RECOMENDADO", "Quiero mi Plan OK →", "Se activa apenas llega tu pago", "Boleta electrónica",
                  "Sin contratos", "Tus datos protegidos"):
            self.assertIn(t, paso1)
        visible = re.sub(r"<[^>]*>", " ", paso1)            # data-texto lo usan los pasos 2 y 3
        self.assertNotRegex(visible, r"\b(7|30|365) días|para probar")

    def test_el_ahorro_sale_de_los_precios(self):
        self.db.get(PlanPagook, "ok").precio = Decimal("6.50")
        self.db.commit()
        paso1 = self.paso1()
        self.assertIn("No pagues S/ 8, ahórrate S/ 1.50", paso1)
        self.assertIn("Te ahorras 4 meses", paso1)
        self.db.get(PlanPagook, "ok").precio = Decimal("9.00")
        self.db.commit()
        self.assertNotIn("No pagues", self.paso1())

    def test_ok_elegido_aunque_antes_compro_flash(self):
        o = self.orden(plan="flash")
        self.pago(monto="2.00")
        self.evaluar(o)
        c = self.web(self.cliente)
        pagina = c.get(f"/pagar/{o.codigo}").text
        self.assertIn('class="mejora" href="/pagar"', pagina)
        self.assertIn("Pasa a Plan OK · 1 mes por S/ 5 · se suma a tus días", pagina)
        self.assertRegex(self.paso1(), r'value="ok"[^>]*\bchecked')

    def test_sin_archivos_hay_recuadro_y_no_hay_boton_de_audio(self):
        paso1 = self.paso1()
        for t in ("Foto: mototaxi", "Foto: taxi", "Foto: bodega"):
            self.assertIn(t, paso1)
        for t in ("Escucha cómo suena", 'class="testimonio"', "<img"):
            self.assertNotIn(t, paso1)

    def test_con_archivos(self):
        for n in ("escena-taxi.jpg", "escena-bodega.jpg", "escena-bodega.webp", "audio-taxi.mp3"):
            (self.carpeta / n).write_bytes(b"x")
        (self.carpeta / "testimonio.json").write_text(json.dumps(
            {"frase": "Frase <b>", "nombre": "Ana", "rubro": "Bodega", "distrito": "Punchana", "foto": "../no-existe.jpg"}),
            encoding="utf-8")
        paso1 = self.paso1()
        self.assertIn('src="/static/pagar/escena-taxi.jpg"', paso1)
        self.assertIn('src="/static/pagar/escena-bodega.webp"', paso1)
        self.assertIn("Foto: mototaxi", paso1)
        self.assertEqual(paso1.count('class="escucha"'), 1)
        self.assertIn("Ana · Bodega, Punchana", paso1)
        self.assertIn("Frase &lt;b&gt;", paso1)
        for malo in ("{", "[]", '{"frase": "Sin nombre"}'):
            (self.carpeta / "testimonio.json").write_text(malo, encoding="utf-8")
            self.assertIsNone(vitrina_pagar.testimonio())

    def test_prueba_social_solo_cuenta_negocios_reales(self):
        contar = lambda: vitrina_pagar.negocios_activos(self.db, self.ahora)     # noqa: E731
        self.assertEqual(contar(), 1)                        # la cliente; la 1 está activada a mano
        def nueva(i, celular=None, **kw):
            e = self._empresa(f"n{i}", f"N{i}", celular or f"+5194000{i:04d}")
            cuenta_empresa.iniciar_prueba(e, self.ahora)
            for k, v in kw.items():
                setattr(e, k, v)
            self.db.commit()
            return e
        nueva(1, estado_cuenta="activa", plan_hasta=self.ahora + timedelta(days=5))
        self.assertEqual(contar(), 2)
        nueva(2, prueba_fin=self.ahora - timedelta(days=1))
        nueva(3, estado_cuenta="activa", plan_hasta=self.ahora - timedelta(days=1))
        nueva(4, es_cuenta_revision=True)
        nueva(5, slug="demo-revision")
        cuenta_empresa.dar_cortesia(nueva(6))
        principal = nueva(7, slug="perusistemas")
        duilio = nueva(8)
        self.db.query(Membresia).filter_by(empresa_id=duilio.id).update({"usuario_id": self._usuario(principal).id})
        nueva(9, celular="+51999888777")
        self.db.commit()
        with mock.patch.dict(os.environ, {"CELULARES_PRUEBA": "51999888777"}):
            self.assertEqual(contar(), 2)
        self.assertNotIn("negocios ya cobran", self.paso1())
        for i in range(20, 28):
            nueva(i)
        with mock.patch.dict(os.environ, {"CELULARES_PRUEBA": "51999888777"}):
            self.assertIn("10 negocios ya cobran con PagoOK", self.paso1())

    def test_el_mas_elegido_solo_si_es_verdad(self):
        def ventas(empresa, plan, n, estado="pagada"):
            for _ in range(n):
                self.num = getattr(self, "num", 1000) + 1
                self.db.add(OrdenPago(codigo=f"PK-{self.num}", empresa_id=empresa.id if empresa else None, plan_codigo=plan,
                                      plan_nombre=plan, precio=Decimal("5.00"), dias=30, estado=estado, cpe_tipo="boleta",
                                      creada_en=self.ahora, busqueda_desde=self.ahora, vence_en=self.ahora))
            self.db.commit()
        dice = lambda: vitrina_pagar.insignia(self.db)       # noqa: E731
        principal = self._empresa("perusistemas", "Peru Sistemas", "+51955555555")
        mia = self._empresa("mia", "Mía", "+51966666666")
        self.db.query(Membresia).filter_by(empresa_id=mia.id).update({"usuario_id": self._usuario(principal).id})
        familia = self._empresa("familia", "Familia", "+51977777777")
        cuenta_empresa.dar_cortesia(familia)
        for e in (principal, mia, familia, None):            # ninguna de estas cuenta
            ventas(e, "ok", 25)
        ventas(self.cliente, "ok", 25, estado="vencida")
        ventas(self.cliente, "ok", 19)
        self.assertEqual(dice(), "★ RECOMENDADO")
        ventas(self.cliente, "ok", 1)                        # 20
        self.assertEqual(dice(), "★ EL MÁS ELEGIDO")
        self.assertIn("★ EL MÁS ELEGIDO", self.paso1())
        ventas(self.cliente, "flash", 20)                    # empate
        self.assertEqual(dice(), "★ RECOMENDADO")

    def test_primer_nombre(self):
        o = self.orden(cpe_nombre="MARÍA Torres Ruiz")
        self._usuario(self.cliente).nombre = "rosa quispe"
        self.db.commit()
        self.assertEqual(vitrina_pagar.primer_nombre(self.db, o), "Rosa")
        self._usuario(self.cliente).nombre = "+51922222222"
        self.db.commit()
        self.assertEqual(vitrina_pagar.primer_nombre(self.db, o), "María")


class TestPaginaPrincipal(CobrosBase):
    def test_muestra_los_planes_de_la_base(self):
        self.db.get(PlanPagook, "ok").precio = Decimal("6.50")
        self.db.commit()
        r = self.web().get("/")
        self.assertEqual(r.status_code, 200)
        for t in ("Plan Flash", "Plan OK", "Plan Sabio", "7 días", "30 días", "365 días", "S/ 2<", "S/ 6.50", "S/ 50"):
            self.assertIn(t, r.text)
        for viejo in ("S/5", "S/10", "por cada celular", "100 clientes", "Landing en construccion"):
            self.assertNotIn(viejo, r.text)
        ld = json.loads(r.text.split('<script type="application/ld+json">')[1].split("</script>")[0])
        self.assertEqual([o["price"] for o in ld["offers"]], ["2.00", "6.50", "50.00"])

    def test_sin_la_tabla_usa_el_respaldo(self):
        with mock.patch("app.routes.cobros.planes", side_effect=OperationalError("x", {}, Exception("caída"))):
            r = self.web().get("/")
        self.assertEqual(r.status_code, 200)
        for t in ("S/ 2<", "S/ 5<", "S/ 50<"):
            self.assertIn(t, r.text)

    def test_ningun_texto_publico_dice_el_precio_viejo(self):
        for ruta in ("/llms.txt", "/static/js/pagook.js", "/videos"):
            self.assertNotIn("S/5", self.web().get(ruta).text, ruta)


class TestPoliticaV5(CobrosBase):
    def test_datos_del_comprador(self):
        fuente = Path("docs/legal/privacidad.md").read_text(encoding="utf-8")
        seccion = lambda n: fuente.split(f"## {n}.")[1].split("\n## ")[0]   # noqa: E731
        for t in ("DNI", "RUC", "titular del Yape o Plin"):
            self.assertIn(t, seccion(4))
        for t in ("Facturalo", "SUNAT"):
            self.assertIn(t, seccion(6))
        self.assertIn("número del comprobante", seccion(8))

    def test_la_v5_no_pide_aceptar_otra_vez_pero_la_siguiente_si(self):
        """La app pide aceptar si `version` es distinta de la que ya aceptó."""
        self.assertEqual(self.web().get("/api/v1/privacidad/version").json(),
                         {"version": "2026-12-v4", "publicada": "2026-12-v5"})
        with mock.patch("app.api.router_privacidad.version_politica", return_value="2027-01-v6"):
            self.assertEqual(self.web().get("/api/v1/privacidad/version").json()["version"], "2027-01-v6")

    def test_aviso_en_el_paso_del_comprobante(self):
        paso2 = self.web(self.cliente).get("/pagar").text.split('id="paso2"')[1].split("</section>")[0]
        self.assertIn("Usamos estos datos solo para emitir tu comprobante electrónico ante SUNAT.", paso2)


class TestAdmin(CobrosBase):
    def test_exige_superadmin(self):
        self.assertEqual(self.web().get("/admin/cobros").status_code, 401)
        self.assertEqual(self.web(self.cliente).get("/api/v1/admin/cobros").status_code, 401)
        self.assertEqual(self.web(self.cliente).post("/api/v1/admin/cobros/PK-1000/confirmar", json={}).status_code, 401)

    def test_es_este_pago(self):
        o = self.orden()
        p = self.pago(titular="", metodo="plin")
        self.pago(monto="2.00")
        self.evaluar(o)
        c = self.web(admin=True)
        self.assertEqual(c.get("/admin/cobros").status_code, 200)
        datos = c.get("/api/v1/admin/cobros").json()
        self.assertEqual([x["pago_id"] for x in datos["ordenes"][0]["candidatos"]], [p.id])
        r = c.post(f"/api/v1/admin/cobros/{o.codigo}/confirmar", json={"pago_id": p.id})
        self.assertEqual(r.status_code, 200, r.text)
        self.db.expire_all()
        self.assertEqual((o.estado, o.validada_por, o.cpe_estado), ("pagada", "admin", "pendiente"))
        self.assertEqual(c.post(f"/api/v1/admin/cobros/{o.codigo}/confirmar", json={"pago_id": p.id}).status_code, 409)
        datos = c.get("/api/v1/admin/cobros").json()
        self.assertEqual((datos["total"], datos["ordenes"][0]["estado_texto"]), ("5.00", "Comprobante pendiente"))
        self.assertEqual(datos["por_plan"], [{"plan": "OK", "ventas": 1, "total": "5.00"}])
        self.assertEqual(len(datos["por_dia"]), 1)

    def test_contador_por_confirmar(self):
        url = "/api/v1/admin/cobros/por-confirmar"
        self.assertEqual(self.web(self.cliente).get(url).status_code, 401)
        c = self.web(admin=True)
        o = self.orden()
        self.assertEqual(c.get(url).json(), {"por_confirmar": 0})
        cobros.pedir_revision(self.db, o.id, self.ahora)
        self.assertEqual(c.get(url).json(), {"por_confirmar": 1})
        for pagina in ("/admin/dispositivos/estado", "/admin/testers-metricas", "/admin/cobros", "/admin/embudo",
                       "/admin/marcas", "/admin/avisos", "/admin/testers-uso", "/admin/consultas-ia"):
            r = c.get(pagina)
            self.assertEqual(r.status_code, 200, pagina)
            self.assertEqual(r.text.count('id="navCobros"'), 1, pagina)
            self.assertNotIn("__BOTON", r.text)

    def test_no_acepta_otro_monto(self):
        o, p = self.orden(), self.pago(monto="4.00")
        cobros.pedir_revision(self.db, o.id, self.ahora)
        r = self.web(admin=True).post(f"/api/v1/admin/cobros/{o.codigo}/confirmar", json={"pago_id": p.id})
        self.assertEqual(r.status_code, 409)

    def test_rechazar_con_motivo(self):
        o = self.orden()
        cobros.pedir_revision(self.db, o.id, self.ahora)
        c = self.web(admin=True)
        url = f"/api/v1/admin/cobros/{o.codigo}/rechazar"
        self.assertEqual(c.post(url, json={"motivo": ""}).status_code, 409)
        self.assertEqual(c.post(url, json={"motivo": "No llegó ningún Yape."}).status_code, 200)
        self.assertIn("No llegó ningún Yape.", self.web(self.cliente).get(f"/pagar/{o.codigo}").text)
        self.assertNotIn("No llegó ningún Yape.", self.web().get(f"/pagar/{o.codigo}").text)

    def test_eliminar_la_empresa_deja_la_compra_sin_datos_personales(self):
        o = self.orden()
        self.pago()
        self.evaluar(o)
        self.assertEqual(len(eliminacion.datos_exportables(self.db, self.cliente)["compras_de_planes"]), 1)
        eliminacion.eliminar_empresa(self.db, self.cliente, "autoservicio")
        self.db.commit()
        self.db.expire_all()
        # La boleta debida todavía necesita esos datos; se borran apenas sale.
        self.assertEqual((o.empresa_id, o.titular, o.cpe_doc), (None, None, "45678912"))
        cpe.ciclo(self.db, self.ahora + timedelta(minutes=3))
        self.db.expire_all()
        self.assertEqual((o.cpe_doc, o.cpe_nombre, o.cpe_direccion), (None, None, None))
        self.assertEqual((o.precio, o.cpe_numero), (Decimal("5.00"), "BP50-00000001"))
        self.assertIn("(eliminada)", self.web(admin=True).get("/admin/cobros").text)


if __name__ == "__main__":
    unittest.main()
