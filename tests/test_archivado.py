"""Empresas archivadas e internas, ayuda por WhatsApp configurable y textos.

SQLite en memoria. Ejecutar:  python -m unittest tests.test_archivado
"""
import os
import re
import unittest
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from tests.test_panel_simple import Panel

from app.api.models_cobro import OrdenPago
from app.api.models_cuenta import CuentaApi, hash_api_key
from app.api.models_multiempresa import Membresia
from app.main import app
from app.services import ayuda, cuenta_empresa as ce, metricas_testers, vitrina_pagar

CLAVE = "pk_live_prueba_archivado_0001"


class TestArchivada(Panel):
    def setUp(self):
        super().setUp()
        self.disp = self._equipo(self.cliente)
        self.db.add(CuentaApi(empresa_id=self.cliente.id, nombre="Mi sistema", api_key_hash=hash_api_key(CLAVE),
                              prefijo=CLAVE[:14], activa=True))
        self.db.commit()
        self.dueno = self.web(self.cliente)                          # sesión abierta antes de archivar

    def archivar(self, si=True, empresa=None):
        r = self.admin(f"empresas/{(empresa or self.cliente).id}/archivada", {"activo": si})
        self.db.expire_all()
        return r

    def accesos(self):
        c = TestClient(app, follow_redirects=False)
        return (self.dueno.get("/panel").status_code,
                c.post("/api/v1/device/heartbeat", json={}, headers={"X-Device-Token": self.disp.token}).status_code == 401,
                c.get("/api/v1/pagos", headers={"X-API-Key": CLAVE}).status_code)

    def test_corta_el_acceso_y_recuperar_lo_devuelve(self):
        self.assertEqual(self.accesos(), (200, False, 200))
        self.assertEqual(self.archivar().status_code, 200)
        self.assertIsNotNone(self.cliente.archivada_en)
        self.assertEqual(self.accesos(), (303, True, 401))
        self.assertEqual(self.archivar(False).status_code, 200)
        self.assertIsNone(self.cliente.archivada_en)
        self.assertEqual(self.accesos(), (200, False, 200))

    def test_no_borra_nada(self):
        antes = (self.cliente.nombre_comercial, self.cliente.estado_cuenta, self.cliente.prueba_fin)
        self.archivar()
        self.archivar(False)
        self.assertEqual((self.cliente.nombre_comercial, self.cliente.estado_cuenta, self.cliente.prueba_fin), antes)
        self.assertTrue(self.disp.activo)

    def test_al_entrar_no_se_ofrece(self):
        from app.api.router_panel import _membresias_activas
        usuario = self._usuario(self.cliente).id
        self.assertEqual(len(_membresias_activas(self.db, usuario)), 1)
        self.archivar()
        self.assertEqual(_membresias_activas(self.db, usuario), [])

    def test_vista_archivadas(self):
        c = self.web(admin=True)
        ids = lambda ver="": [f["id"] for f in c.get("/api/v1/admin/cuentas?ver=" + ver).json()["cuentas"]]  # noqa: E731
        self.assertIn(self.cliente.id, ids())
        self.archivar()
        self.assertNotIn(self.cliente.id, ids())
        self.assertEqual(ids("archivadas"), [self.cliente.id])
        self.assertEqual(c.get("/api/v1/admin/cuentas").json()["archivadas"], 1)
        html = c.get("/admin/cuentas?ver=archivadas").text
        self.assertIn("Cuentas archivadas", html)
        self.assertIn("Recuperar", html)

    def test_fuera_de_cifras_y_de_testers(self):
        self.poner(nombre_comercial="Bodega Rosa Visible", visible_en_testers=True)
        self.db.add(OrdenPago(codigo="PK-9001", empresa_id=self.cliente.id, plan_codigo="ok", plan_nombre="OK", precio=5,
                              dias=30, estado="pagada", cpe_tipo="boleta", creada_en=self.ahora,
                              busqueda_desde=self.ahora, vence_en=self.ahora))
        self.poner(prueba_fin=self.ahora + timedelta(days=9))
        self.assertEqual(vitrina_pagar.negocios_activos(self.db), 1)
        self.assertIn("Bodega Rosa Visible", TestClient(app).get("/testers").text)
        self.archivar()
        self.assertEqual(vitrina_pagar.negocios_activos(self.db), 0)
        self.assertTrue(metricas_testers.empresa_excluida(self.cliente))
        self.assertNotIn("Bodega Rosa Visible", TestClient(app).get("/testers").text)

    def test_no_se_archiva_la_principal_ni_la_revision(self):
        principal = self._empresa("perusistemas", "Peru Sistemas", "+51955555555")
        revision = self._empresa("revision-play", "Revisión", "+51955555556", es_cuenta_revision=True)
        for e in (principal, revision):
            self.assertEqual(self.archivar(empresa=e).status_code, 409)

    def test_solo_superadmin(self):
        url = f"/api/v1/admin/empresas/{self.cliente.id}/"
        for c in (self.web(), self.web(self.cliente)):
            for que in ("archivada", "interna"):
                self.assertEqual(c.post(url + que, json={"activo": True}).status_code, 401)
            self.assertEqual(c.get("/admin/cuentas?ver=archivadas").status_code, 401)
        self.db.expire_all()
        self.assertIsNone(self.cliente.archivada_en)
        self.assertFalse(self.cliente.es_interna)


class TestInterna(Panel):
    def test_fuera_de_cifras_pero_ve_pagar(self):
        self._equipo(self.cliente)
        self.poner(nombre_comercial="Software Interno", visible_en_testers=True, prueba_fin=self.ahora + timedelta(days=9))
        self.assertEqual(vitrina_pagar.negocios_activos(self.db), 1)
        self.assertEqual(self.admin(f"empresas/{self.cliente.id}/interna", {"activo": True}).status_code, 200)
        self.db.expire_all()
        self.assertTrue(self.cliente.es_interna)
        self.assertEqual(vitrina_pagar.negocios_activos(self.db), 0)
        self.assertTrue(metricas_testers.empresa_excluida(self.cliente))
        self.assertNotIn("Software Interno", TestClient(app).get("/testers").text)
        self.assertIn('href="/pagar"', self.inicio())               # como Software a Medida
        self.assertEqual(self.admin(f"empresas/{self.cliente.id}/interna", {"activo": "si"}).status_code, 400)

    def test_pagook_demo_no_ve_pagar(self):
        self.poner(slug="demo-revision", es_interna=True)
        self.assertTrue(ce.nunca_vence(self.cliente))
        self.assertIsNotNone(ce.motivo_sin_pago(self.cliente))
        html = self.inicio()
        self.assertNotIn('href="/pagar"', html)
        self.assertNotIn("Mi plan", html)
        self.assertEqual(self.web(self.cliente).get("/pagar").status_code, 303)


class TestAyuda(Panel):
    def test_numero_configurable(self):
        for valor, esperado in (("", "51967317946"), ("+51 999 888 777", "51999888777"), ("abc", "51967317946")):
            with mock.patch.dict(os.environ, {"PAGOOK_AYUDA_WHATSAPP": valor}):
                self.assertEqual(ayuda.numero(), esperado, valor)
        with mock.patch.dict(os.environ, {"PAGOOK_AYUDA_WHATSAPP": "51911222333"}):
            enlace = re.search(r'class="btn whatsapp ancho" href="([^"]+)"', self.inicio())[1]
            self.assertEqual(urlsplit(enlace).path, "/51911222333")
            self.assertIn('href="https://wa.me/51911222333?', self.inicio("/panel/app"))   # menú de la app

    def test_mensaje(self):
        self.assertEqual(ayuda.mensaje("  Rosa  Quispe ", "Bodega Rosa", 7),
                         "Hola, soy Rosa Quispe, escribo de Bodega Rosa (cuenta 7) y necesito ayuda con PagoOK.")
        self.assertEqual(ayuda.mensaje(None, "Bodega Rosa", 7),
                         "Hola, escribo de Bodega Rosa (cuenta 7) y necesito ayuda con PagoOK.")
        self.assertEqual(ayuda.mensaje("Rosa", "Bodega Rosa", None), "Hola, escribo de Bodega Rosa y necesito ayuda con PagoOK.")
        # Nunca un punto pegado al nombre del negocio.
        for usuario, cuenta in (("Rosa", 7), (None, 7), (None, None)):
            self.assertNotIn("..", ayuda.mensaje(usuario, "Comercial Rosa E.I.R.L.", cuenta))
        for plantilla in ayuda.VARIANTES.values():
            self.assertNotIn("{negocio}.", plantilla)
        self._usuario(self.cliente).nombre = "  "
        self.db.commit()
        url = re.search(r'class="btn whatsapp ancho" href="([^"]+)"', self.inicio())[1]
        self.assertEqual(parse_qs(urlsplit(url).query)["text"],
                         [f"Hola, escribo de Bodega Rosa (cuenta {self.cliente.id}) y necesito ayuda con PagoOK."])

    def test_la_app_lo_recibe(self):
        with mock.patch.dict(os.environ, {"PAGOOK_AYUDA_WHATSAPP": "51911222333"}):
            for url in ("/api/v1/app/registro/config", "/api/v1/app/registro/config?pais=PE"):
                d = TestClient(app).get(url).json()
                self.assertEqual(d["ayuda_whatsapp"], "51911222333")
                self.assertEqual(d["ayuda_whatsapp_mensaje"], ayuda.PLANTILLA)
                self.assertEqual(list(d["ayuda_whatsapp_mensajes"]), ["con_usuario", "sin_usuario", "sin_usuario_ni_cuenta"])
                self.assertEqual(d["ayuda_whatsapp_mensajes"]["con_usuario"], d["ayuda_whatsapp_mensaje"])
        for plantilla in ayuda.VARIANTES.values():
            for t in ("pag", "plan", "precio", "S/"):
                self.assertNotIn(t, plantilla.replace("PagoOK", ""))


class TestCuposDeTesters(Panel):
    def cupos(self):
        html = TestClient(app).get("/testers").text
        adentro = re.search(r"(\d+) negocios? ya est", html)
        return re.search(r"(\d+) <small>/ 50 cupos", html)[1], adentro and adentro[1]

    def nueva(self, slug, celular, **campos):
        e = self._empresa(slug, slug.title(), celular)
        for campo, valor in campos.items():
            setattr(e, campo, valor)
        self.db.commit()
        return e

    def test_criterio_estricto_de_pagar(self):
        # Bodega Rosa nace en prueba vigente: cuenta.
        self.assertEqual(self.cupos(), ("49", "1"))
        # Activadas a mano, sin plan pagado (como Taxi Juan): no cuentan.
        ce.activar(self.cliente)
        self.db.commit()
        self.assertEqual(self.cupos(), ("50", None))
        self.assertNotRegex(TestClient(app).get("/testers").text, r"negocios? ya est")     # con 0 no aparece
        self.poner(plan_hasta=self.ahora + timedelta(days=20))
        self.assertEqual(self.cupos(), ("49", "1"))
        html = TestClient(app).get("/testers").text
        self.assertIn("1 negocio ya está adentro", html)
        self.assertIn("Quedan 49 cupos en la beta gratuita", html)
        vigente = dict(plan_hasta=self.ahora + timedelta(days=20))
        en_prueba = dict(estado_cuenta="prueba", prueba_fin=self.ahora + timedelta(days=5))
        self.nueva("otra", "+51933333333", **en_prueba)
        self.assertEqual(self.cupos(), ("48", "2"))
        # No cuentan: cortesía, contrato, interna, archivada, PagoOK mismo y otra empresa del mismo dueño.
        self.nueva("familia", "+51944444444", estado_cuenta="cortesia")
        self.nueva("contrato", "+51966666666", cobro_contrato=True, **vigente)
        self.nueva("interna", "+51977777777", es_interna=True, **vigente)
        self.nueva("archivada", "+51988888888", archivada_en=self.ahora, **vigente)
        psp = self.nueva("perusistemas", "+51955555555", **vigente)
        self.assertEqual(self.cupos(), ("48", "2"))
        dueno = self.db.query(Membresia).filter_by(empresa_id=psp.id).one().usuario_id
        otra_mia = self.nueva("mia", "+51900000123", **en_prueba)
        self.assertEqual(self.cupos(), ("47", "3"))
        self.db.query(Membresia).filter_by(empresa_id=otra_mia.id).update({"usuario_id": dueno})
        self.db.commit()
        self.assertEqual(self.cupos(), ("48", "2"))


class TestTextos(Panel):
    def test_un_solo_amarillo_en_el_menu(self):
        css = open("static/panel/panel.css", encoding="utf-8").read()
        self.assertNotIn(".menu .pagar", css)

    def test_testers_sin_testimonios_inventados(self):
        html = TestClient(app).get("/testers").text
        for t in ("Pedro De Almeyda", "Aldo Castillo", "Multiservicios Shevalche", "Selva Viva"):
            self.assertNotIn(t, html)

    def test_paginas_de_eliminar_sin_jerga(self):
        self.poner(id_fiscal="20600000001")
        paginas = {"/eliminar-cuenta": TestClient(app).get("/eliminar-cuenta").text,
                   "/panel/app/eliminar": self.inicio("/panel/app/eliminar")}
        for ruta, html in paginas.items():
            visible = re.sub(r"(?s)<script.*?</script>|<style.*?</style>|<[^>]+>", " ", html)
            for t in ("API key", "webhook", "credencial", "egreso", "identificador fiscal", "notificaciones capturadas",
                      "de tu empresa", "ZIP", "registro mínimo"):
                self.assertNotIn(t, visible, (ruta, t))
            self.assertIn("Conexiones con otros sistemas, si las usas" if ruta == "/eliminar-cuenta"
                          else "conexiones con otros sistemas, si las usas", visible)
            self.assertIn("los gastos que anotaste", visible)
        self.assertIn("Los datos de tu cuenta.", paginas["/eliminar-cuenta"])
        self.assertIn(" · RUC ", paginas["/panel/app/eliminar"].replace("\n", " "))
        css = open("static/panel/panel.css", encoding="utf-8").read()
        self.assertIn('input:where([type="radio"], [type="checkbox"])', css)    # opciones de tamaño normal


if __name__ == "__main__":
    unittest.main()
