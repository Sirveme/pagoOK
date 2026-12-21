"""zWeb-23: avisos por WhatsApp solo con aceptación, nombre del celular, «Sin
uso» y «Reemplazado».

SQLite en memoria. Ejecutar:  python -m unittest tests.test_avisos_aceptacion
"""
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.admin.models import Empresa
from app.api.models_device import DeviceEstadoActual
from app.api.models_multiempresa import Membresia, Usuario
from app.api.models_webhook import Dispositivo
from app.main import app
from app.services import celulares, whatsapp
from app.services import alerta_dispositivos as alerta
from tests import test_avisos_desconexion as base

DUENO, ADMIN, Meta = base.DUENO, base.ADMIN, base.Meta
OTRO = "+51933333333"


class Comun(base.Base_):
    def login(self, celular=DUENO):
        c = TestClient(app)
        c.post("/panel/login/otp", json={"celular": celular})
        r = c.post("/panel/login/verificar", json={"celular": celular, "codigo": self.enviador.codigos[celular]})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def lista(self, c):
        self.db.expire_all()
        return c.get("/api/v1/panel/dispositivos").json()

    def fila(self, c, d):
        return next(x for x in self.lista(c)["dispositivos"] if x["id"] == d.id)

    def emp(self):
        self.db.expire_all()
        return self.db.get(Empresa, self.empresa.id)

    def sin_respuesta(self):
        e = self.empresa
        e.avisar_desconexion, e.avisos_wa_aceptado_en, e.avisos_wa_numero, e.avisos_wa_origen = False, None, None, None
        self.db.commit()


class TestNombre(Comun):
    def test_poner_editar_y_borrar(self):
        d = self._equipo()
        d.manufacturer = "Xiaomi"
        self.db.commit()
        c = self.login()
        url = f"/api/v1/panel/dispositivos/{d.id}/nombre"
        self.assertEqual(c.post(url, json={"nombre": "  Caja\n 1 "}).json()["nombre"], "Caja 1 (Xiaomi)")
        f = self.fila(c, d)
        self.assertEqual((f["nombre"], f["alias"], f["equipo"]), ("Caja 1 (Xiaomi)", "Caja 1", "Xiaomi 2409BRN2CL"))
        self.assertEqual(c.post(url, json={"nombre": "x" * 31}).status_code, 400)
        self.assertEqual(c.post(url, json={"nombre": 5}).status_code, 400)
        self.assertEqual(c.post(url, json={"nombre": "x" * 30}).status_code, 200)
        self.assertEqual(c.post(url, json={"nombre": " "}).json()["nombre"], "Xiaomi 2409BRN2CL")
        self.assertIsNone(self.fila(c, d)["alias"])

    def test_aislamiento_y_cuenta_vencida(self):
        ajeno = self._equipo(empresa=self._empresa("otra", "Otra", OTRO))
        propio = self._equipo()
        c = self.login()
        self.assertEqual(c.post(f"/api/v1/panel/dispositivos/{ajeno.id}/nombre", json={"nombre": "x"}).status_code, 404)
        self.empresa.estado_cuenta = "vencida"
        self.db.commit()
        self.assertEqual(c.post(f"/api/v1/panel/dispositivos/{propio.id}/nombre", json={"nombre": "x"}).status_code, 402)

    def test_mismo_nombre_en_el_aviso_y_en_admin(self):
        d = self._equipo(hb=timedelta(minutes=50))       # la marca solo está en el heartbeat
        d.alias = "Caja 1"
        self.db.commit()
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios[0][2][1], "Caja 1 (Xiaomi)")
        c = TestClient(app)
        for url in ("/api/v1/admin/dispositivos", "/api/v1/admin/testers-metricas"):
            j = c.get(url, headers=ADMIN).json()
            self.assertEqual(next(x for x in j["dispositivos"] if x["dispositivo_id"] == d.id)["nombre"],
                             "Caja 1 (Xiaomi)", url)

    def test_variables_limpias_para_meta(self):
        with mock.patch.object(whatsapp.otp, "enviar_plantilla_whatsapp_detalle", return_value={"ok": True}) as env:
            whatsapp.enviar_plantilla_detalle("51911111111", "p", ["Bodega\tRosa\r\nSur", "Caja      1", "\n"])
        textos = [p["text"] for p in env.call_args[0][3][0]["parameters"]]
        self.assertEqual(textos, ["Bodega Rosa Sur", "Caja 1", "-"])


class TestAceptacion(Comun):
    def test_empresa_nueva_nace_sin_avisos(self):
        e = Empresa(pais_codigo="PE", razon_social="NUEVA", slug="nueva")
        self.db.add(e)
        self.db.commit()
        self.assertFalse(e.avisar_desconexion)
        self.assertFalse(alerta.avisos_aceptados(e))

    def test_sin_aceptacion_no_envia_y_el_panel_sigue_en_rojo(self):
        self.sin_respuesta()
        self.empresa.avisar_desconexion = True     # valor por defecto antiguo: no es aceptación
        self.db.commit()
        d = self._equipo(hb=timedelta(minutes=50))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual((meta.envios, self._avisos()), ([], []))
        c = self.login()
        self.assertEqual(self.fila(c, d)["estado"], "rojo")
        self.assertFalse(self.lista(c)["avisos_whatsapp"])

    def test_aceptar_y_dar_de_baja_guardan_fecha_numero_y_origen(self):
        self.sin_respuesta()
        c = self.login()
        r = c.post("/api/v1/panel/avisos", json={"whatsapp": True}).json()
        self.assertEqual((r["avisos_whatsapp"], r["avisos_numero"]), (True, DUENO))
        e = self.emp()
        aceptado = e.avisos_wa_aceptado_en
        self.assertAlmostEqual(aceptado.replace(tzinfo=timezone.utc).timestamp(), self.ahora.timestamp(), delta=60)
        self.assertEqual((e.avisos_wa_numero, e.avisos_wa_origen, e.avisos_wa_baja_en), (DUENO, "panel", None))
        c.post("/api/v1/panel/avisos", json={"whatsapp": True})      # repetir no mueve la fecha
        self.assertEqual(self.emp().avisos_wa_aceptado_en, aceptado)
        c.post("/api/v1/panel/avisos", json={"whatsapp": False})
        e = self.emp()
        self.assertFalse(alerta.avisos_aceptados(e))
        self.assertIsNotNone(e.avisos_wa_baja_en)
        self.assertEqual(e.avisos_wa_aceptado_en, aceptado)
        self.assertIsNone(e.avisos_wa_ahora_no_en)

    def test_tarjeta_del_inicio(self):
        pregunta = "¿Quieres que te avisemos por WhatsApp"
        c = self.login()
        self._equipo()                                               # sin celular vinculado no se pregunta
        self.assertNotIn(pregunta, c.get("/panel").text)             # ya aceptó
        self.sin_respuesta()
        html = c.get("/panel").text
        for t in (pregunta, "Sí, avísame", "Ahora no"):
            self.assertIn(t, html)
        c.post("/api/v1/panel/avisos", json={"whatsapp": False})
        self.assertNotIn(pregunta, c.get("/panel").text)
        e = self.emp()
        self.assertIsNotNone(e.avisos_wa_ahora_no_en)
        self.assertIsNone(e.avisos_wa_baja_en)

    def test_tarjeta_solo_para_quien_administra(self):
        self.sin_respuesta()
        u = Usuario(nombre="Conta", celular=OTRO, activo=True)
        self.db.add(u)
        self.db.flush()
        self.db.add(Membresia(usuario_id=u.id, empresa_id=self.empresa.id, rol="contador", activo=True))
        self.db.commit()
        c = self.login(OTRO)
        self.assertNotIn('id="tarjetaAvisos"', c.get("/panel").text)
        self.assertEqual(c.post("/api/v1/panel/avisos", json={"whatsapp": True}).status_code, 403)

    def test_se_envia_a_quien_acepto_mientras_sea_dueno(self):
        u = Usuario(nombre="Socia", celular=OTRO, activo=True)
        self.db.add(u)
        self.db.flush()
        m = Membresia(usuario_id=u.id, empresa_id=self.empresa.id, rol="dueno", activo=True)
        self.db.add(m)
        self.empresa.avisos_wa_numero = OTRO
        self.db.commit()
        self._equipo(hb=timedelta(minutes=50))
        meta = Meta()
        m.activo = False
        self.db.commit()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])
        self.db.get(Membresia, m.id).activo = True
        self.db.commit()
        self._revisar(meta)
        self.assertEqual([x[0] for x in meta.envios], [OTRO])

    def test_columna_en_admin(self):
        self._equipo()
        a = TestClient(app).get("/api/v1/admin/dispositivos", headers=ADMIN).json()["dispositivos"][0]["avisos_wa"]
        self.assertTrue(a["activos"])
        self.assertIsNotNone(a["aceptado_lima"])
        c = TestClient(app)
        c.post("/admin/acceso", data={"token": "token-admin-de-prueba"})
        html = c.get("/admin/dispositivos/estado").text
        self.assertIn("<th>Avisos WA</th>", html)


class TestAvisosViejos(Comun):
    def test_incidente_anterior_a_la_aceptacion_nunca_se_avisa(self):
        self.empresa.avisos_wa_aceptado_en = self.ahora - timedelta(minutes=30)
        self.db.commit()
        self._equipo(hb=timedelta(minutes=50))
        self._equipo(hb=timedelta(minutes=1), listener=False, sin_escucha=timedelta(hours=3), nombre="Lector")
        meta = Meta()
        for h in (0, 1, 5, 20):
            self._revisar(meta, ahora=self.ahora + timedelta(hours=h))
        self.assertEqual(meta.envios, [])

    def test_mas_de_24_horas_no_se_avisa(self):
        self._equipo(hb=timedelta(hours=24), nombre="Viejo")
        self._equipo(hb=timedelta(hours=23, minutes=59), nombre="Reciente")
        meta = Meta()
        self._revisar(meta)
        self.assertEqual([x[2][1] for x in meta.envios], ["Reciente"])

    def test_sin_uso_en_el_panel(self):
        d = self._equipo(hb=timedelta(days=8))
        f = self.fila(self.login(), d)
        self.assertEqual((f["estado"], f["estado_texto"]), ("inactivo", "Sin uso"))
        self.assertIn("desactívalo", f["motivo"])


class TestReemplazado(Comun):
    def par(self, hb_viejo=timedelta(days=2), alta_nuevo=timedelta(days=1), modelo_nuevo="2409BRN2CL"):
        viejo = self._equipo(hb=hb_viejo, nombre="Viejo")
        nuevo = self._equipo(hb=timedelta(minutes=1), nombre="Nuevo")
        for d, modelo in ((viejo, "2409BRN2CL"), (nuevo, modelo_nuevo)):
            d.manufacturer, d.modelo = "Xiaomi", modelo
        nuevo.creado_en = (self.ahora - alta_nuevo).replace(tzinfo=None)
        self.db.commit()
        return viejo, nuevo

    def test_reinstalacion_solo_se_sugiere_y_el_dueno_confirma(self):
        viejo, nuevo = self.par()
        viejo.alias = "Caja 1"
        self.db.commit()
        c = self.login()
        f = self.fila(c, viejo)
        self.assertEqual(f["reemplazo"]["id"], nuevo.id)
        self.assertTrue(f["activo"], "sugerir no desactiva")
        self.assertIsNone(self.fila(c, nuevo)["reemplazo"])
        url = "/api/v1/panel/dispositivos/{}/reemplazado"
        self.assertEqual(c.post(url.format(nuevo.id)).status_code, 409)
        self.assertEqual(c.post(url.format(viejo.id)).status_code, 200)
        f = self.fila(c, viejo)
        self.assertEqual((f["activo"], f["estado_texto"]), (False, "Reemplazado"))
        self.assertEqual(self.fila(c, nuevo)["alias"], "Caja 1")
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])

    def test_no_se_sugiere_si_siguio_reportando_o_es_otro_modelo(self):
        for kw in ({"hb_viejo": timedelta(hours=2)}, {"hb_viejo": timedelta(minutes=5), "alta_nuevo": timedelta(minutes=2)},
                   {"modelo_nuevo": "otro"}):
            with self.subTest(**kw):
                self.db.query(DeviceEstadoActual).delete()
                self.db.query(Dispositivo).delete()
                self.db.commit()
                viejo, _ = self.par(**kw)
                self.assertIsNone(self.fila(self.login(), viejo)["reemplazo"])

    def test_no_cruza_empresas(self):
        viejo, _ = self.par()
        ajeno = self._equipo(empresa=self._empresa("otra", "Otra", OTRO), hb=timedelta(days=2))
        c = self.login()
        self.assertEqual(c.post(f"/api/v1/panel/dispositivos/{ajeno.id}/reemplazado").status_code, 404)

    def test_misma_instalacion_se_reemplaza_sola(self):
        viejo, nuevo = self.par()
        viejo.instalacion_id = nuevo.instalacion_id = "uuid-1"
        self.db.commit()
        self.assertEqual(celulares.reemplazar_misma_instalacion(self.db, nuevo), 1)
        self.db.commit()
        self.assertEqual((viejo.activo, viejo.reemplazado_por), (False, nuevo.id))
        self.assertTrue(nuevo.activo)


class TestPolitica(unittest.TestCase):
    def test_explica_los_avisos(self):
        fuente = Path("docs/legal/privacidad.md").read_text(encoding="utf-8")
        parrafo = fuente.split("**Avisos por WhatsApp (opcionales).**")[1].split("\n")[0]
        for t in ("nombre de tu negocio", "nombre o modelo del celular", "hora", "WhatsApp (Meta)", "apagarlos"):
            self.assertIn(t, parrafo)


class TestExportacion(Comun):
    def test_incluye_aceptacion_y_nombre(self):
        from app.services.eliminacion import datos_exportables
        d = self._equipo()
        d.alias = "Caja 1"
        self.db.commit()
        datos = datos_exportables(self.db, self.empresa)
        self.assertEqual(datos["empresa"][0]["avisos_whatsapp_numero"], DUENO)
        self.assertEqual(datos["dispositivos"][0]["nombre_propio"], "Caja 1")


if __name__ == "__main__":
    unittest.main()
