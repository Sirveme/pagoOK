"""Panel simple, «Mi plan», cobro por contrato, promociones y la vista /panel/app.

SQLite en memoria. Ejecutar:  python -m unittest tests.test_panel_simple
"""
import base64
import re
import unittest
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from tests.test_planes_cobros import BOLETA, CobrosBase

from app.admin.models import Empresa
from app.api.models_cobro import OrdenPago
from app.api.models_eventos import EntregaEvento, SuscripcionWebhook
from app.api.models_mi_plan import Promocion
from app.api.models_multiempresa import Membresia, Usuario
from app.services import cuenta_empresa as ce, eventos, mi_plan, vitrina_pagar

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40
PAGAR = 'href="/pagar"'


class Panel(CobrosBase):
    def poner(self, empresa=None, **campos):
        empresa = empresa or self.cliente
        for k, v in campos.items():
            setattr(empresa, k, v)
        self.db.commit()

    def rol(self, rol):
        self.db.query(Membresia).filter_by(empresa_id=self.cliente.id).update({"rol": rol})
        self.db.commit()

    def inicio(self, ruta="/panel"):
        r = self.web(self.cliente).get(ruta)
        self.assertEqual(r.status_code, 200)
        return r.text

    def admin(self, ruta, cuerpo):
        return self.web(admin=True).post("/api/v1/admin/" + ruta, json=cuerpo)

    def contrato(self, activo=True, empresa=None):
        r = self.admin(f"empresas/{(empresa or self.cliente).id}/contrato", {"activo": activo})
        self.db.expire_all()
        return r


class TestSinVencimiento(Panel):
    """Una cuenta activada a mano puede comprar y, al acabarse, no se bloquea."""
    def setUp(self):
        super().setUp()
        ce.activar(self.cliente)
        self.db.commit()

    def test_ve_pagar_y_los_dias_cuentan_desde_hoy(self):
        html = self.inicio()
        self.assertIn("Activo, sin vencimiento", html)
        self.assertEqual(html.count(PAGAR), 2)                      # menú y tarjeta
        self.assertEqual(self.web(self.cliente).get("/pagar").status_code, 200)
        o = self.orden()
        self.pago()
        self.evaluar(o)
        self.db.refresh(self.cliente)
        dia = lambda dt: ce._aware(dt).astimezone(ce.TZ_LIMA).date()       # noqa: E731
        self.assertEqual(dia(self.cliente.plan_hasta), dia(self.ahora + timedelta(days=30)))
        self.assertTrue(self.cliente.vuelve_sin_vencimiento)
        self.assertIn("Después, tu cuenta sigue sin vencimiento.", self.inicio())

    def test_al_acabarse_vuelve_a_sin_vencimiento(self):
        ce.sumar_plan(self.cliente, "ok", 30, self.ahora)
        ce.sumar_plan(self.cliente, "flash", 7, self.ahora)          # renovar no pierde la marca
        self.assertTrue(self.cliente.vuelve_sin_vencimiento)
        despues = self.ahora + timedelta(days=40)
        self.assertEqual(ce.refrescar_estado(self.db, self.cliente, despues), "activa")
        self.assertEqual((self.cliente.plan_hasta, self.cliente.plan_codigo, self.cliente.vuelve_sin_vencimiento),
                         (None, None, False))
        ce.sumar_plan(self.cliente, "ok", 30, despues)               # y puede volver a comprar
        self.assertTrue(self.cliente.vuelve_sin_vencimiento)

    def test_compra_justo_despues_de_acabarse(self):
        ce.sumar_plan(self.cliente, "flash", 7, self.ahora)
        ce.sumar_plan(self.cliente, "flash", 7, self.ahora + timedelta(days=20))
        self.assertTrue(self.cliente.vuelve_sin_vencimiento)

    def test_una_prueba_que_compra_si_vence(self):
        ce.iniciar_prueba(self.cliente, self.ahora)
        ce.sumar_plan(self.cliente, "flash", 7, self.ahora)
        self.assertFalse(self.cliente.vuelve_sin_vencimiento)
        self.assertEqual(ce.refrescar_estado(self.db, self.cliente, self.ahora + timedelta(days=30)), "vencida")


class TestWebhooks(Panel):
    """El envío decide con SQL: tiene que coincidir con refrescar_estado()."""
    def test_mismas_reglas_que_la_cuenta(self):
        ayer, manana = self.ahora - timedelta(days=1), self.ahora + timedelta(days=1)
        casos = [
            dict(estado_cuenta="activa", plan_hasta=ayer), dict(estado_cuenta="activa", plan_hasta=manana),
            dict(estado_cuenta="activa", plan_hasta=ayer, vuelve_sin_vencimiento=True),
            dict(estado_cuenta="activa", plan_hasta=ayer, cobro_contrato=True),
            dict(estado_cuenta="vencida"), dict(estado_cuenta="vencida", cobro_contrato=True),
            dict(estado_cuenta="prueba", prueba_fin=ayer), dict(estado_cuenta="prueba", prueba_fin=ayer, cobro_contrato=True),
            dict(estado_cuenta="suspendida"), dict(estado_cuenta="suspendida", cobro_contrato=True),
            dict(estado_cuenta="activa"), dict(estado_cuenta="cortesia"),
        ]
        esperadas = set()
        for i, caso in enumerate(casos):
            e = self._empresa(f"w{i}", f"W{i}", f"+5196000{i:04d}")
            self.poner(e, **caso)
            s = SuscripcionWebhook(empresa_id=e.id, url_destino="https://x.pe/h", secreto_hmac=f"s{i}")
            self.db.add(s)
            self.db.flush()
            en = EntregaEvento(suscripcion_id=s.id, evento_id=str(uuid.uuid4()), tipo="pago.confirmado", payload={},
                               proximo_reintento_en=ayer)
            self.db.add(en)
            self.db.commit()
            if ce.refrescar_estado(None, e, self.ahora) not in ce.ESTADOS_BLOQUEADOS:
                esperadas.add(en.id)
            self.db.rollback()
        self.assertEqual(len(esperadas), 7)
        self.assertEqual(set(eventos._tomar_lote(self.db, self.ahora, 50)), esperadas)


class TestContrato(Panel):
    def test_sin_pagar_ni_mi_plan_y_no_vence(self):
        self.poner(prueba_fin=self.ahora - timedelta(days=1))
        self.assertEqual(self.contrato().status_code, 200)
        self.assertEqual((self.cliente.estado_cuenta, self.cliente.prueba_fin), ("activa", None))
        for ruta in ("/panel", "/panel/mas", "/panel/dispositivos"):
            html = self.inicio(ruta)
            for t in (PAGAR, "Mi plan", "Mis comprobantes", "sin vencimiento"):
                self.assertNotIn(t, html, ruta)
        c = self.web(self.cliente)
        self.assertEqual(c.get("/pagar").headers["location"], "/panel")
        r = c.post("/api/v1/pagar/orden", json={"plan": "ok", "titular": "Rosa Quispe", **BOLETA})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(ce.info_cuenta(self.db, self.cliente),
                         {"estado": "activa", "dias_restantes": None, "puede_ampliar": False})

    def test_nunca_vence_por_plan(self):
        """Aunque la marca se ponga por SQL, sin limpiar las fechas."""
        for campos in (dict(estado_cuenta="vencida"), dict(estado_cuenta="prueba", prueba_fin=self.ahora - timedelta(days=9)),
                       dict(estado_cuenta="activa", plan_hasta=self.ahora - timedelta(days=9))):
            self.poner(cobro_contrato=True, **campos)
            self.assertEqual(ce.refrescar_estado(self.db, self.cliente, self.ahora), "activa", campos)
        self.poner(estado_cuenta="suspendida")                       # suspender a mano sí
        self.assertEqual(ce.refrescar_estado(self.db, self.cliente, self.ahora), "suspendida")

    def test_no_cuenta_en_ventas_ni_prueba_social(self):
        self.db.add_all([OrdenPago(codigo=f"PK-{2000 + i}", empresa_id=self.cliente.id, plan_codigo="ok", plan_nombre="OK",
                                   precio=5, dias=30, estado="pagada", cpe_tipo="boleta", creada_en=self.ahora,
                                   busqueda_desde=self.ahora, vence_en=self.ahora) for i in range(20)])
        self.poner(estado_cuenta="activa", plan_hasta=self.ahora + timedelta(days=9))
        self.assertEqual((vitrina_pagar.insignia(self.db), vitrina_pagar.negocios_activos(self.db)), ("★ EL MÁS ELEGIDO", 1))
        self.poner(cobro_contrato=True)
        self.assertEqual((vitrina_pagar.insignia(self.db), vitrina_pagar.negocios_activos(self.db)), ("★ RECOMENDADO", 0))

    def test_una_orden_abierta_no_le_pone_fecha_de_fin(self):
        o = self.orden()
        self.contrato()
        self.pago()
        o = self.evaluar(o)
        self.assertEqual(o.estado, "por_confirmar")
        self.assertIsNone(self.cliente.plan_hasta)

    def test_apagarlo_no_corta_el_servicio(self):
        self.contrato()
        self.contrato(False)
        self.assertEqual((self.cliente.estado_cuenta, self.cliente.plan_hasta), ("activa", None))
        self.assertIn(PAGAR, self.inicio())

    def test_no_se_mezcla_con_cortesia_ni_con_perusistemas(self):
        ce.dar_cortesia(self.cliente)
        self.db.commit()
        self.assertEqual(self.contrato().status_code, 409)
        ce.quitar_cortesia(self.cliente)
        self.db.commit()
        self.assertEqual(self.contrato().status_code, 200)
        with self.assertRaises(ce.CuentaError):
            ce.dar_cortesia(self.cliente)
        principal = self._empresa("perusistemas", "Peru Sistemas", "+51955555555")
        self.assertEqual(self.contrato(empresa=principal).status_code, 409)

    def test_solo_superadmin(self):
        url = f"/api/v1/admin/empresas/{self.cliente.id}/"
        for c in (self.web(), self.web(self.cliente)):
            self.assertEqual(c.get("/admin/cuentas").status_code, 401)
            self.assertEqual(c.get("/api/v1/admin/cuentas").status_code, 401)
            for que in ("contrato", "avanzado"):
                self.assertEqual(c.post(url + que, json={"activo": True}).status_code, 401)
        self.db.expire_all()
        self.assertFalse(self.cliente.cobro_contrato)
        self.assertEqual(self.contrato("si").status_code, 400)
        c = self.web(admin=True)
        self.assertIn("Cobro por contrato", c.get("/admin/cuentas").text)
        self.contrato()
        fila = next(f for f in c.get("/api/v1/admin/cuentas").json()["cuentas"] if f["id"] == self.cliente.id)
        self.assertEqual((fila["cuenta"], fila["ve_pagar"], fila["contrato"]), ("Por contrato", False, True))


class TestQuienVePagar(Panel):
    def test_excepciones(self):
        self.assertIn(PAGAR, self.inicio())
        for campos in (dict(slug="perusistemas"), dict(es_cuenta_revision=True), dict(estado_cuenta="suspendida"),
                       dict(pais_codigo="MX"), dict(estado_cuenta="cortesia"), dict(cobro_contrato=True)):
            antes = {k: getattr(self.cliente, k) for k in campos}
            self.poner(**campos)
            self.assertNotIn(PAGAR, self.inicio(), campos)
            self.assertNotIn(PAGAR, self.inicio("/panel/mas"), campos)
            self.assertIsNotNone(ce.motivo_sin_pago(self.cliente), campos)
            self.poner(**{**antes, "estado_cuenta": "prueba"})
        for rol in ("cajero", "almacen", "contador"):
            self.rol(rol)
            self.assertNotIn(PAGAR, self.inicio(), rol)

    def test_suspendida_y_fuera_de_peru_saben_que_hacer(self):
        self.poner(estado_cuenta="suspendida")
        html = self.inicio()
        self.assertIn("Tu cuenta está suspendida", html)
        self.assertIn("Ayuda por WhatsApp", html)
        self.poner(estado_cuenta="vencida", pais_codigo="MX")
        self.assertIn("Escríbenos para activar tu cuenta", self.inicio())


class TestTarjeta(Panel):
    def tarjeta(self, dias=0):
        return mi_plan.tarjeta(self.db, self.cliente, self.ahora + timedelta(days=dias))

    def test_estados(self):
        self.poner(prueba_fin=self.ahora + timedelta(days=9))
        for dias, texto, urgente in ((0, "Prueba gratis: te quedan 9 días", False), (5, "Prueba gratis: te quedan 4 días", False),
                                     (6, "Prueba gratis: te quedan 3 días", True), (8, "Prueba gratis: te queda 1 día", True),
                                     (10, "Tu prueba gratis terminó", True)):
            t = self.tarjeta(dias)
            self.assertEqual((t["texto"], t["urgente"]), (texto, urgente))
        ce.sumar_plan(self.cliente, "ok", 30, self.ahora)            # vencida: cuenta desde hoy
        fin = (self.ahora + timedelta(days=30)).astimezone(ce.TZ_LIMA)
        self.assertEqual((self.tarjeta()["texto"], self.tarjeta()["urgente"]), (f"Plan OK hasta el {fin:%d/%m}", False))
        self.assertTrue(self.tarjeta(28)["urgente"])
        self.assertEqual((self.tarjeta(32)["texto"], self.tarjeta(32)["vencida"]), ("Tu plan venció", True))

    def test_plan_de_un_anio_lleva_el_anio(self):
        ce.sumar_plan(self.cliente, "sabio", 365, self.ahora)
        self.assertRegex(self.tarjeta()["texto"], r"^Plan Sabio hasta el \d\d/\d\d/\d{4}$")

    def test_urgente_va_primero(self):
        self._equipo(self.cliente)
        html = self.inicio()                                         # 3 días de prueba
        self.assertLess(html.index("Mi plan"), html.index("Cobrado hoy"))
        self.poner(prueba_fin=self.ahora + timedelta(days=9))
        html = self.inicio()
        self.assertLess(html.index("Cobrado hoy"), html.index("Mi plan"))


class TestNivelesDeImportancia(Panel):
    """Inicio: una sola tarjeta Urgente (la del único botón amarillo); el resto,
    Importante o Para tu información, cada una con su «¿Para qué sirve?»."""
    AMARILLO = re.compile(r'class="btn(?: ancho)?"')

    def tarjetas(self, html):
        return re.findall(r'<section class="tarjeta nivel-(\w+)[^"]*"[^>]*>(.*?)</section>', html, re.S)

    def nivel_de(self, html, texto):
        return next(n for n, cuerpo in self.tarjetas(html) if texto in cuerpo)

    def revisar(self, html):
        tarjetas = self.tarjetas(html)
        self.assertLessEqual([n for n, _ in tarjetas].count("urgente"), 1)
        for nivel, cuerpo in tarjetas:
            self.assertIn({"urgente": "Urgente", "importante": "Importante", "info": "Para tu información"}[nivel], cuerpo)
            self.assertIn("¿Para qué sirve?", cuerpo)
            self.assertRegex(cuerpo, r'<p class="explica oculto" id="ayuda-\w+">\w')
        amarillos = self.AMARILLO.findall(html)
        urgente = next((c for n, c in tarjetas if n == "urgente"), "")
        self.assertEqual(len(amarillos), len(self.AMARILLO.findall(urgente)))
        self.assertLessEqual(len(amarillos), 1)
        return tarjetas

    def test_sin_celular_solo_vincular(self):
        self.poner(estado_cuenta="vencida")
        html = self.inicio()
        self.revisar(html)
        self.assertEqual(self.nivel_de(html, "Vincula tu celular"), "urgente")
        self.assertEqual(self.nivel_de(html, "Mi plan"), "importante")      # vencido, pero no es la urgente
        for t in ("Cobrado hoy", "Últimos pagos", 'id="tarjetaAvisos"'):
            self.assertNotIn(t, html)
        self.assertIn("PUEDE_VER = false", html)

    def test_celular_en_rojo(self):
        self._equipo(self.cliente, hb=timedelta(hours=2))
        html = self.inicio()                                         # además, 3 días de prueba
        self.revisar(html)
        self.assertEqual(self.nivel_de(html, "Tu celular dejó de escuchar pagos"), "urgente")
        self.assertEqual(self.nivel_de(html, "Mi plan"), "importante")
        self.assertIn('class="btn ancho sec" href="/pagar"', html)
        self.assertEqual(self.nivel_de(html, "Cobrado hoy"), "importante")

    def test_plan_por_vencer(self):
        self._equipo(self.cliente)
        html = self.inicio()
        self.revisar(html)
        self.assertEqual(self.nivel_de(html, "Mi plan"), "urgente")
        self.assertIn('class="btn ancho" href="/pagar"', html)
        self.assertEqual(self.nivel_de(html, "Tu celular está escuchando pagos"), "info")

    def test_nada_urgente(self):
        self._equipo(self.cliente)
        self.poner(prueba_fin=self.ahora + timedelta(days=9), avisos_wa_aceptado_en=None, avisar_desconexion=False)
        html = self.inicio()
        tarjetas = self.revisar(html)
        self.assertNotIn("urgente", [n for n, _ in tarjetas])
        self.assertEqual([n for n, c in tarjetas if "Cobrado hoy" in c or "Últimos pagos" in c], ["importante", "importante"])
        self.assertTrue(tarjetas[0][1].count("Cobrado hoy"))                # arriba
        for t in ("Mi plan", "¿Quieres que te avisemos", "Tu celular está escuchando pagos"):
            self.assertEqual(self.nivel_de(html, t), "info", t)
        self.assertEqual(self.AMARILLO.findall(html), [])

    def test_otros_roles_y_la_app(self):
        self.rol("cajero")
        html = self.inicio()
        self.revisar(html)
        self.assertEqual(self.nivel_de(html, "¿Llegó este pago?"), "importante")
        self.rol("dueno")
        html = self.inicio("/panel/app")                             # sin celular: igual en la app
        self.revisar(html)
        self.assertEqual(self.nivel_de(html, "Vincula tu celular"), "urgente")


class TestPromocion(Panel):
    def crear(self, desde=0, hasta=3, **kw):
        hoy = mi_plan.hoy_lima()
        return self.admin("promociones", {"inicio": (hoy + timedelta(days=desde)).isoformat(),
                                          "fin": (hoy + timedelta(days=hasta)).isoformat(), **kw})

    def test_se_ve_solo_en_sus_fechas(self):
        self.assertNotIn('class="promo"', self.inicio())
        self.crear(1, 5, texto="Futura")
        self.crear(-5, -1, texto="Pasada")
        self.assertNotIn('class="promo"', self.inicio())
        r = self.crear(0, 0, texto="Solo <b>hoy</b>")
        self.assertIn("Solo &lt;b&gt;hoy&lt;/b&gt;", self.inicio())
        self.assertEqual([p["estado"] for p in self.web(admin=True).get("/api/v1/admin/promociones").json()["promociones"]],
                         ["Se ve ahora", "Terminada", "Programada"])
        self.admin(f"promociones/{r.json()['id']}/activa", {"activo": False})
        self.assertNotIn('class="promo"', self.inicio())

    def test_solo_a_quien_ve_pagar_y_nunca_en_la_app(self):
        self.crear(texto="Gran promo")
        self.assertIn("Gran promo", self.inicio())
        self.assertNotIn("Gran promo", self.inicio("/panel/app"))
        self.contrato()
        self.assertNotIn("Gran promo", self.inicio())

    def test_imagen(self):
        b64 = lambda b: base64.b64encode(b).decode()                 # noqa: E731
        for malo in (b"<svg onload=alert(1)>", b"\x89PNG\r\n\x1a\n" + b"0" * 160_000):
            self.assertEqual(self.crear(imagen_base64=b64(malo)).status_code, 400)
        self.assertEqual(self.crear(imagen_base64="%%%").status_code, 400)
        url = f"/panel/promocion/{self.crear(imagen_base64=b64(PNG)).json()['id']}/imagen"
        self.assertIn(url, self.inicio())
        r = self.web(self.cliente).get(url)
        self.assertEqual((r.status_code, r.headers["content-type"], r.content), (200, "image/png", PNG))
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.web().get(url).status_code, 401)
        self.assertEqual(self.web(admin=True).get(url).status_code, 200)

    def test_validaciones_y_permisos(self):
        self.assertEqual(self.crear().status_code, 400)              # ni texto ni imagen
        self.assertEqual(self.crear(3, 1, texto="x").status_code, 400)
        self.assertEqual(self.crear(texto="x" * 161).status_code, 400)
        self.assertEqual(self.admin("promociones", {"texto": "x"}).status_code, 400)
        c = self.web(self.cliente)
        self.assertEqual(c.post("/api/v1/admin/promociones", json={"texto": "x"}).status_code, 401)
        self.assertEqual(c.get("/admin/promociones").status_code, 401)
        self.assertEqual(self.web(admin=True).get("/admin/promociones").status_code, 200)
        i = self.crear(texto="x").json()["id"]
        self.assertEqual(c.post(f"/api/v1/admin/promociones/{i}/eliminar", json={}).status_code, 401)
        self.assertEqual(self.admin(f"promociones/{i}/eliminar", {}).status_code, 200)
        self.assertEqual(self.db.query(Promocion).count(), 0)


class TestNiveles(Panel):
    def test_simple_y_avanzado(self):
        mas = self.inicio("/panel/mas")
        for t in ("¿Llegó este pago?", "Ingresos", "Egresos", "Descargar para Excel", "Mis celulares", "Avisos por WhatsApp",
                  "Mi equipo", "Mis comprobantes", "Descargar o eliminar mis datos", "Cerrar sesión", "Modo avanzado"):
            self.assertIn(t, mas)
        self.assertNotIn("/panel/api-keys", mas)
        self.assertNotIn("/panel/correo", mas)
        self.assertIn("PUEDE_MARCAR = false", self.inicio())
        c = self.web(self.cliente)
        self.assertEqual(c.post("/api/v1/panel/avanzado", json={"activo": True}).status_code, 200)
        mas = self.inicio("/panel/mas")
        self.assertIn("/panel/api-keys", mas)
        self.assertIn("/panel/correo", mas)
        self.assertIn("PUEDE_MARCAR = true", self.inicio())
        self.assertEqual(c.post("/api/v1/panel/avanzado", json={"activo": "x"}).status_code, 400)
        self.rol("cajero")
        self.assertEqual(self.web(self.cliente).post("/api/v1/panel/avanzado", json={"activo": False}).status_code, 403)

    def test_cada_rol_ve_lo_suyo(self):
        for rol, si, no in (("cajero", ("Cobrado hoy", "¿Llegó este pago?"), ("Mi plan", "/panel/dispositivos")),
                            ("almacen", ("¿Llegó este pago?",), ("Cobrado hoy", "/ingresos", "Mi plan")),
                            ("contador", ("Cobrado hoy",), ("Mi plan", "/panel/dispositivos"))):
            self.rol(rol)
            html = self.inicio()
            for t in si:
                self.assertIn(t, html, rol)
            for t in no:
                self.assertNotIn(t, html, rol)
        mas = self.inicio("/panel/mas")                              # contador
        self.assertIn("/egresos", mas)
        for t in ("Mi negocio", "Modo avanzado", "/panel/eliminar"):
            self.assertNotIn(t, mas)

    def test_estado_del_celular_en_una_linea(self):
        self.assertIn("Vincula tu celular", self.inicio())
        d = self._equipo(self.cliente)
        self.assertIn("Tu celular está escuchando pagos", self.inicio())
        viejo = self._equipo(self.cliente, hb=timedelta(days=30))    # sin uso: no da falsa alarma
        self.assertIn("Tu celular está escuchando pagos", self.inicio())
        d.activo = False
        self.db.commit()
        html = self.inicio()
        self.assertIn("Tu celular no se conecta hace más de 7 días", html)
        self.assertIn("Arreglar", html)
        viejo.activo = False
        self._equipo(self.cliente, hb=timedelta(hours=2))
        self.assertIn("Tu celular dejó de escuchar pagos", self.inicio())

    def test_sin_ruc_no_dice_none(self):
        self.poner(id_fiscal=None, panel_avanzado=True)
        for ruta in ("/panel", "/panel/mas", "/panel/eliminar", "/panel/api-keys"):
            self.assertNotIn("None", self.inicio(ruta), ruta)

    def test_ingresos(self):
        self.poner(nombre_comercial="Bodega <script>x")
        html = self.inicio(f"/{self.cliente.slug}/ingresos")
        self.assertIn('class="volver" href="/panel"', html)
        self.assertIn("Bodega &lt;script&gt;x", html)
        self.assertNotRegex(html, r"__[A-Z_]+__")


class TestAyudaYApp(Panel):
    PAGINAS = ("", "/mas", "/buscar", "/avisos", "/dispositivos", "/equipo", "/eliminar", "/ingresos", "/egresos")

    def test_boton_de_ayuda(self):
        self.poner(nombre_comercial="Café & Té <Ñ>")
        for ruta in ("/panel", "/panel/app"):
            enlace = re.search(r'class="btn whatsapp ancho" href="([^"]+)"[^>]*>([^<]+)<', self.inicio(ruta))
            self.assertEqual(enlace[2], "Ayuda por WhatsApp")
            url = urlsplit(enlace[1])
            texto = f"Hola, soy Dueño Bodega Rosa, escribo de Café & Té <Ñ> (cuenta {self.cliente.id}) y necesito ayuda con PagoOK."
            self.assertEqual((url.netloc, url.path, parse_qs(url.query)), ("wa.me", "/51967317946", {"text": [texto]}))

    def test_la_vista_de_la_app_no_habla_de_planes(self):
        self._equipo(self.cliente)
        for estado in (dict(), dict(prueba_fin=self.ahora - timedelta(days=1)), dict(estado_cuenta="vencida", plan_hasta=self.ahora),
                       dict(estado_cuenta="suspendida"), dict(estado_cuenta="activa", plan_hasta=self.ahora + timedelta(days=2))):
            self.poner(**estado)
            for pagina in self.PAGINAS:
                html = self.inicio("/panel/app" + pagina)
                # Lo que se ve y los enlaces; el JS común solo elige el texto por la dirección.
                visible = re.sub(r"(?s)<script.*?</script>|<link[^>]*>", "", html)
                for t in ("/pagar", "Mi plan", "precio", "comprobante", "Modo avanzado", "vencimiento"):
                    self.assertNotIn(t, visible, (estado, pagina))
                self.assertNotRegex(visible, r"(?i)\bplan(es)?\b|S/ ?\d", (estado, pagina))
                for enlace in re.findall(r'href="(/[^"]*)"', visible):
                    self.assertRegex(enlace, r"^/panel/app(/|$)|^/api/v1/panel/", (estado, pagina))
        self.poner(estado_cuenta="vencida")
        self.assertIn("solo lectura", self.inicio("/panel/app"))

    def test_ingresar_desde_la_app_vuelve_a_su_vista(self):
        c = self.web()
        for pagina in self.PAGINAS:
            r = c.get("/panel/app" + pagina)
            self.assertEqual((r.status_code, r.headers["location"]), (303, f"/panel/login?siguiente=/panel/app{pagina}"))
        c = self.web(self.cliente)
        self.assertEqual(c.get("/panel/login?siguiente=/panel/app").headers["location"], "/panel/app")
        self.assertEqual(c.get("/panel/login").headers["location"], "/panel")
        self.assertIn('BASE = "/panel/app"', c.get("/panel/app").text)

    def test_permisos_en_la_app(self):
        self.rol("almacen")
        c = self.web(self.cliente)
        for pagina in ("/avisos", "/dispositivos", "/equipo", "/eliminar", "/ingresos", "/egresos"):
            r = c.get("/panel/app" + pagina)
            self.assertEqual((r.status_code, r.headers["location"]), (303, "/panel/app"), pagina)

    def test_el_panel_normal_si_tiene_pagar_despues_de_usar_la_app(self):
        c = self.web(self.cliente)
        c.get("/panel/app")
        self.assertIn(PAGAR, c.get("/panel").text)


if __name__ == "__main__":
    unittest.main()
