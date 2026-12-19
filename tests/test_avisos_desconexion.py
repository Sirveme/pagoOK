"""zWeb-21: aviso por WhatsApp cuando un celular deja de escuchar pagos, panel
de dispositivos que dice la verdad, desactivar desde el panel y Cortesía.

SQLite en memoria. Ejecutar:  python -m unittest tests.test_avisos_desconexion
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://dummy:dummy@localhost/dummy")
os.environ["PAGOOK_ENTORNO"] = "desarrollo"   # cookie sin Secure (TestClient usa http)
os.environ["ADMIN_TOKEN"] = "token-admin-de-prueba"

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.admin.db import Base, get_db  # noqa: E402
import app.admin.models  # noqa: E402,F401
from app.admin.models import Empresa  # noqa: E402
from app.api.models_aviso import AvisoDesconexion  # noqa: E402
from app.api.models_device import DeviceEstadoActual  # noqa: E402
from app.api.models_multiempresa import Membresia, Usuario  # noqa: E402
from app.api.models_webhook import Dispositivo  # noqa: E402
from app.api.router_device import reiniciar_rate_limit_registro  # noqa: E402
from app.api.router_panel import reiniciar_limites_panel  # noqa: E402
from app.api.router_vinculacion import reiniciar_limite_vinculacion  # noqa: E402
from app.main import app  # noqa: E402
from app.services import alerta_dispositivos as alerta  # noqa: E402
from app.services import cuenta_empresa, otp  # noqa: E402

PLANTILLA = {"WA_PLANTILLA_DESCONEXION": "pagook_celular_sin_escuchar"}
ADMIN = {"X-Admin-Token": "token-admin-de-prueba"}
DUENO = "+51911111111"
CONSENTIMIENTO = {"consentimiento_version": "2026-11-v3", "consentimiento_fecha": "2026-12-15T10:00:00-05:00"}


class EnviadorCaptura(otp.EnviadorOTP):
    def __init__(self):
        self.codigos = {}

    def enviar(self, celular_e164, codigo):
        self.codigos[celular_e164] = codigo
        return True


class Meta:
    """Doble de WhatsApp: registra los envíos y responde ok (o error)."""
    def __init__(self, ok=True):
        self.ok = ok
        self.envios = []

    def __call__(self, destino, plantilla, parametros):
        self.envios.append((destino, plantilla, parametros))
        if self.ok:
            return {"ok": True, "message_id": f"wamid.{len(self.envios)}"}
        return {"ok": False, "error": {"code": 132001, "message": "Template name does not exist"}}


class Base_(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)

        def _db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _db
        reiniciar_limites_panel()
        reiniciar_limite_vinculacion()
        reiniciar_rate_limit_registro()
        self.enviador = EnviadorCaptura()
        otp.usar_enviador(self.enviador)
        os.environ.pop("CELULARES_PRUEBA", None)
        self.db = self.Session()
        self.ahora = datetime.now(timezone.utc)
        self.empresa = self._empresa("taxi-juan", "Taxi Juan", DUENO)

    def tearDown(self):
        otp.usar_enviador(None)
        os.environ.pop("CELULARES_PRUEBA", None)
        self.db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)

    # ---------------- datos ----------------
    def _empresa(self, slug, nombre, celular, acepto=timedelta(days=30), **kw):
        """Por defecto, una empresa que ya aceptó los avisos por WhatsApp."""
        if acepto is not None:
            kw = {"avisar_desconexion": True, "avisos_wa_aceptado_en": self.ahora - acepto,
                  "avisos_wa_numero": celular, "avisos_wa_origen": "panel", **kw}
        e = Empresa(pais_codigo="PE", razon_social=nombre.upper(), nombre_comercial=nombre, slug=slug,
                    estado_cuenta="activa", prueba_fin=None, **kw)
        u = Usuario(nombre="Dueño " + nombre, celular=celular, activo=True)
        self.db.add_all([e, u])
        self.db.flush()
        self.db.add(Membresia(usuario_id=u.id, empresa_id=e.id, rol="dueno", activo=True))
        self.db.commit()
        return e

    def _equipo(self, empresa=None, hb=timedelta(minutes=2), listener=True, permiso=True,
                sin_escucha=None, activo=True, nombre="Xiaomi 2409BRN2CL"):
        empresa = empresa or self.empresa
        d = Dispositivo(empresa_id=empresa.id, token=f"tok_{empresa.slug}_{nombre}_{hb}".replace(" ", ""),
                        nombre=nombre, modelo="2409BRN2CL", activo=activo,
                        creado_en=(self.ahora - timedelta(days=20)).replace(tzinfo=None),
                        sin_escucha_desde=(self.ahora - sin_escucha) if sin_escucha else None)
        self.db.add(d)
        self.db.flush()
        if hb is not None:
            self.db.add(DeviceEstadoActual(dispositivo_id=d.id, estado="verde", ultimo_heartbeat=self.ahora - hb,
                                           listener_conectado=listener, permiso_notificaciones=permiso,
                                           manufacturer="Xiaomi", modelo="2409BRN2CL", app_version="1.9.5"))
        self.db.commit()
        return d

    def _revisar(self, meta, ahora=None):
        with mock.patch.dict(os.environ, PLANTILLA):
            out = alerta.revisar(self.db, ahora=ahora or self.ahora, enviar=meta)
        self.db.expire_all()
        return out

    def _avisos(self):
        return self.db.query(AvisoDesconexion).order_by(AvisoDesconexion.id).all()

    def _dea(self, d):
        return self.db.get(DeviceEstadoActual, d.id)


# =====================================================================
# 1. Aviso por WhatsApp
# =====================================================================
class TestAviso(Base_):
    def test_sin_reportar_45_min_envia_un_aviso_con_las_tres_variables(self):
        d = self._equipo(hb=timedelta(minutes=50))
        meta = Meta()
        out = self._revisar(meta)
        self.assertEqual(out["enviados"], 1)
        destino, plantilla, params = meta.envios[0]
        self.assertEqual((destino, plantilla), (DUENO, "pagook_celular_sin_escuchar"))
        self.assertEqual(params[0], "Taxi Juan")
        self.assertEqual(params[1], "Xiaomi 2409BRN2CL")
        self.assertEqual(params[2], alerta.hora_relativa(self.ahora - timedelta(minutes=50), self.ahora))
        self.assertRegex(params[2], r"^(hoy|ayer) \d\d:\d\d$")
        a = self._avisos()[0]
        self.assertEqual((a.dispositivo_id, a.causa, a.resultado, a.wa_message_id),
                         (d.id, "sin_heartbeat", "enviado", "wamid.1"))
        self.assertIsNotNone(self.db.get(Dispositivo, d.id).alerta_caida_en)

    def test_antes_de_45_min_no_envia(self):
        self._equipo(hb=timedelta(minutes=40))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])

    def test_lector_desconectado_cuenta_desde_que_dejo_de_escuchar(self):
        self._equipo(hb=timedelta(minutes=1), listener=False, sin_escucha=timedelta(minutes=30))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [], "solo 30 min sin escuchar")
        self._revisar(meta, ahora=self.ahora + timedelta(minutes=16))
        self.assertEqual(len(meta.envios), 1)
        self.assertEqual(self._avisos()[0].causa, "lector_desconectado")

    def test_permiso_denegado(self):
        self._equipo(hb=timedelta(minutes=1), permiso=False, sin_escucha=timedelta(hours=1))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(self._avisos()[0].causa, "sin_permiso")

    def test_un_solo_aviso_por_incidente(self):
        self._equipo(hb=timedelta(minutes=50))
        meta = Meta()
        for minutos in (0, 2, 30, 120, 13 * 60):      # sigue caído, incluso pasadas 12 h
            self._revisar(meta, ahora=self.ahora + timedelta(minutes=minutos))
        self.assertEqual(len(meta.envios), 1)

    def test_vuelve_a_verde_cierra_el_incidente_y_el_tope_de_12_horas(self):
        d = self._equipo(hb=timedelta(minutes=50))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(len(meta.envios), 1)
        # Vuelve a verde: se cierra el incidente.
        t1 = self.ahora + timedelta(hours=1)
        self._dea(d).ultimo_heartbeat = t1
        self.db.commit()
        self._revisar(meta, ahora=t1 + timedelta(minutes=1))
        self.assertIsNone(self.db.get(Dispositivo, d.id).alerta_caida_en)
        # Se vuelve a caer: incidente nuevo, pero dentro de 12 h del aviso -> no envía.
        self._revisar(meta, ahora=t1 + timedelta(minutes=50))
        self.assertEqual(len(meta.envios), 1)
        # Pasadas 12 h del primer aviso, el incidente sigue sin avisarse -> ahora sí.
        self._revisar(meta, ahora=self.ahora + timedelta(hours=12, minutes=1))
        self.assertEqual(len(meta.envios), 2)

    def test_amarillo_no_cierra_el_incidente(self):
        d = self._equipo(hb=timedelta(minutes=50))
        meta = Meta()
        self._revisar(meta)
        self._dea(d).ultimo_heartbeat = self.ahora - timedelta(minutes=30)   # 20-45 min: amarillo
        self.db.commit()
        self._revisar(meta)
        self.assertIsNotNone(self.db.get(Dispositivo, d.id).alerta_caida_en)


class TestExclusiones(Base_):
    def test_desactivado_e_inactivo(self):
        self._equipo(hb=timedelta(hours=2), activo=False, nombre="Desactivado")
        self._equipo(hb=timedelta(days=8), nombre="Inactivo")
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])

    def test_revision_play(self):
        rev = self._empresa("revision-play", "Revisión", "+51900000111", es_cuenta_revision=True)
        self._equipo(empresa=rev, hb=timedelta(hours=2))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])

    def test_celulares_prueba(self):
        self._equipo(hb=timedelta(hours=2))
        os.environ["CELULARES_PRUEBA"] = "+51 911 111 111, +51900000000"
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])

    def test_interruptor_apagado(self):
        self.empresa.avisar_desconexion = False
        self.db.commit()
        self._equipo(hb=timedelta(hours=2))
        meta = Meta()
        self._revisar(meta)
        self.assertEqual(meta.envios, [])
        self.assertEqual(self._avisos(), [])


class TestPlantilla(Base_):
    def test_sin_variable_no_envia_nada_y_deja_warning(self):
        self._equipo(hb=timedelta(hours=2))
        meta = Meta()
        alerta._ultima_advertencia = 0.0
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WA_PLANTILLA_DESCONEXION", None)
            with self.assertLogs("pagook", level="WARNING") as logs:
                out = alerta.revisar(self.db, ahora=self.ahora, enviar=meta)
        self.assertTrue(out["sin_plantilla"])
        self.assertEqual(meta.envios, [])
        self.assertEqual(self._avisos(), [])
        self.assertTrue(any("WA_PLANTILLA_DESCONEXION" in m for m in logs.output))

    def test_plantilla_no_aprobada_registra_error_y_reintenta_en_una_hora(self):
        d = self._equipo(hb=timedelta(hours=2))
        meta = Meta(ok=False)
        with self.assertLogs("pagook", level="WARNING"):
            self._revisar(meta)
        a = self._avisos()
        self.assertEqual((len(a), a[0].resultado), (1, "error"))
        self.assertIn("Template", a[0].detalle)
        self.assertIsNone(self.db.get(Dispositivo, d.id).alerta_caida_en)
        self._revisar(meta, ahora=self.ahora + timedelta(minutes=30))
        self.assertEqual(len(meta.envios), 1, "no reintenta antes de 1 h")
        meta.ok = True
        self._revisar(meta, ahora=self.ahora + timedelta(minutes=61))
        self.assertEqual([x.resultado for x in self._avisos()], ["error", "enviado"])

    def test_si_el_envio_lanza_excepcion_no_rompe_la_vuelta(self):
        self._equipo(hb=timedelta(hours=2))

        def explota(*a):
            raise RuntimeError("red caída")
        with self.assertLogs("pagook", level="WARNING"):
            self._revisar(explota)
        self.assertEqual(self._avisos()[0].resultado, "error")


class TestHeartbeatMarcaElInicio(Base_):
    def _hb(self, d, **extra):
        body = {"estado": "verde", "ultimo_ping_guardian_ok": 0, "ultimo_pago_bancario": 0,
                "pings_fallidos_consecutivos": 0, "veces_zombie_total": 0, "manufacturer": "Xiaomi",
                "modelo": "2409BRN2CL", "android_version": "15", "app_version": "1.9.5",
                "listener_conectado": True, "permiso_notificaciones": True, **extra}
        r = TestClient(app).post("/api/v1/device/heartbeat", json=body, headers={"X-Device-Token": d.token})
        self.assertEqual(r.status_code, 200, r.text)
        self.db.expire_all()
        return self.db.get(Dispositivo, d.id)

    def test_fija_una_vez_y_limpia_al_recuperarse(self):
        d = self._equipo()
        primero = self._hb(d, permiso_notificaciones=False).sin_escucha_desde
        self.assertIsNotNone(primero)
        self.assertEqual(self._hb(d, permiso_notificaciones=False).sin_escucha_desde, primero)
        self.assertIsNone(self._hb(d).sin_escucha_desde)


# =====================================================================
# 2 y 4. Panel del dueño: estado real, desactivados y desactivar
# =====================================================================
class TestPanel(Base_):
    def login(self):
        c = TestClient(app)
        c.post("/panel/login/otp", json={"celular": DUENO})
        r = c.post("/panel/login/verificar", json={"celular": DUENO, "codigo": self.enviador.codigos[DUENO]})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def _lista(self, c):
        r = c.get("/api/v1/panel/dispositivos")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_estado_por_hora_del_ultimo_reporte(self):
        verde = self._equipo(hb=timedelta(minutes=5), nombre="Verde")
        amarillo = self._equipo(hb=timedelta(minutes=30), nombre="Amarillo")
        viejo = self._equipo(hb=timedelta(days=2), nombre="Viejo")          # el panel decía "verde"
        inactivo = self._equipo(hb=timedelta(days=9), nombre="Inactivo")
        lector = self._equipo(hb=timedelta(minutes=1), listener=False, sin_escucha=timedelta(minutes=10),
                              nombre="Lector")
        por_id = {d["id"]: d for d in self._lista(self.login())["dispositivos"]}
        self.assertEqual(por_id[verde.id]["estado"], "verde")
        self.assertTrue(por_id[verde.id]["texto"].startswith("Último reporte: "))
        self.assertEqual(por_id[amarillo.id]["estado"], "amarillo")
        self.assertEqual(por_id[viejo.id]["estado"], "rojo")
        hora = alerta.hora_relativa(self.ahora - timedelta(days=2))
        self.assertEqual(por_id[viejo.id]["texto"], f"Sin reportar desde {hora}")
        self.assertEqual(por_id[inactivo.id]["estado"], "inactivo")
        self.assertTrue(por_id[inactivo.id]["texto"].startswith("Sin reportar desde "))
        self.assertEqual(por_id[lector.id]["estado"], "rojo")
        self.assertTrue(por_id[lector.id]["texto"].startswith("No escucha notificaciones desde "))

    def test_desactivar_con_aislamiento_y_volver_a_vincular(self):
        d = self._equipo(hb=timedelta(minutes=5))
        d.instalacion_id = "inst-xiaomi"
        self.db.commit()
        otra = self._empresa("otra", "Otra", "+51922222222")
        ajeno = self._equipo(empresa=otra)
        c = self.login()
        self.assertEqual(c.post(f"/api/v1/panel/dispositivos/{ajeno.id}/desactivar").status_code, 404)
        r = c.post(f"/api/v1/panel/dispositivos/{d.id}/desactivar")
        self.assertEqual(r.status_code, 200, r.text)
        datos = self._lista(c)
        self.assertEqual(datos["empresa"], "Taxi Juan")
        fila = next(x for x in datos["dispositivos"] if x["id"] == d.id)
        self.assertEqual((fila["activo"], fila["estado"]), (False, "desactivado"))
        # Su token deja de servir.
        hb = TestClient(app).post("/api/v1/device/heartbeat", json={}, headers={"X-Device-Token": d.token})
        self.assertEqual(hb.status_code, 401)
        # Se vuelve a vincular con el flujo normal (código del panel): equipo nuevo y activo.
        codigo = c.post("/api/v1/panel/dispositivos/codigo").json()["codigo"]
        r = TestClient(app).post("/api/v1/dispositivos/vincular", json={
            "codigo": codigo, "instalacion_id": "inst-xiaomi", "manufacturer": "Xiaomi",
            "modelo": "2409BRN2CL", "app_version": "1.9.5", **CONSENTIMIENTO})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(r.json()["dispositivo_id"], d.id)
        self.assertTrue(self.db.get(Dispositivo, r.json()["dispositivo_id"]).activo)

    def test_interruptor_de_avisos(self):
        c = self.login()
        self.assertTrue(self._lista(c)["avisos_whatsapp"])
        self.assertEqual(c.post("/api/v1/panel/avisos", json={"whatsapp": "no"}).status_code, 400)
        r = c.post("/api/v1/panel/avisos", json={"whatsapp": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(self._lista(c)["avisos_whatsapp"])
        self.db.expire_all()
        self.assertFalse(self.db.get(Empresa, self.empresa.id).avisar_desconexion)

    def test_pagina_y_placeholder_de_la_clave(self):
        c = self.login()
        self.assertIn("Avisarme por WhatsApp si un celular deja de escuchar pagos", c.get("/panel/dispositivos").text)
        html = c.get("/panel/api-keys").text
        self.assertIn("Ej.: Mi sistema de ventas", html)
        self.assertNotIn("Sistema de MITA", html)


# =====================================================================
# 1. /admin/avisos
# =====================================================================
class TestAdminAvisos(Base_):
    def test_lista_los_ultimos_7_dias_solo_superadmin(self):
        d = self._equipo(hb=timedelta(hours=2))
        self.db.add(AvisoDesconexion(dispositivo_id=d.id, empresa_id=self.empresa.id, causa="sin_heartbeat",
                                     enviado_en=self.ahora - timedelta(days=8), resultado="enviado"))
        self.db.commit()
        self._revisar(Meta())
        self.assertEqual(TestClient(app).get("/api/v1/admin/avisos").status_code, 401)
        r = TestClient(app).get("/api/v1/admin/avisos", headers=ADMIN)
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual((j["total"], j["enviados"]), (1, 1))
        self.assertEqual(j["avisos"][0]["wa_message_id"], "wamid.1")
        self.assertEqual(TestClient(app).get("/admin/avisos").status_code, 401)


# =====================================================================
# 5. Cortesía
# =====================================================================
class TestCortesia(Base_):
    def test_sin_vencimiento_sin_contador_ni_aviso(self):
        e = self.empresa
        cuenta_empresa.iniciar_prueba(e, dias=1)
        cuenta_empresa.dar_cortesia(e)
        self.db.commit()
        info = cuenta_empresa.info_cuenta(self.db, e, ahora=self.ahora + timedelta(days=400))
        self.assertEqual(info, {"estado": "activa", "dias_restantes": None, "puede_ampliar": False,
                                "cortesia": True})
        self.assertEqual(e.estado_cuenta, "cortesia")
        self.assertFalse(cuenta_empresa.esta_bloqueada(self.db, e))

    def test_heartbeat_informa_activa_a_la_app(self):
        d = self._equipo()
        cuenta_empresa.dar_cortesia(self.empresa)
        self.db.commit()
        body = {"estado": "verde", "ultimo_ping_guardian_ok": 0, "ultimo_pago_bancario": 0,
                "pings_fallidos_consecutivos": 0, "veces_zombie_total": 0, "manufacturer": "Xiaomi",
                "modelo": "x", "android_version": "15", "app_version": "1.9.5"}
        r = TestClient(app).post("/api/v1/device/heartbeat", json=body, headers={"X-Device-Token": d.token})
        self.assertEqual(r.json()["cuenta"]["estado"], "activa")
        self.assertIsNone(r.json()["cuenta"]["dias_restantes"])

    def test_admin_da_y_quita_cortesia(self):
        e = self.empresa
        cuenta_empresa.iniciar_prueba(e, dias=2)
        self.db.commit()
        c = TestClient(app)
        url = f"/api/v1/admin/empresas/{e.id}/cortesia"
        self.assertEqual(c.post(url, json={"cortesia": True}).status_code, 401)
        r = c.post(url, json={"cortesia": True}, headers=ADMIN)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["cuenta_texto"], "Cortesía")
        r = c.post(url, json={"cortesia": False}, headers=ADMIN)
        self.assertEqual(r.json()["estado_cuenta"], "prueba")
        self.assertEqual(c.post(url, json={"cortesia": False}, headers=ADMIN).status_code, 409)

    def test_perusistemas_no_necesita_cortesia(self):
        psp = Empresa(pais_codigo="PE", razon_social="PSP", slug="perusistemas", estado_cuenta="activa")
        with self.assertRaises(cuenta_empresa.CuentaError):
            cuenta_empresa.dar_cortesia(psp)


if __name__ == "__main__":
    unittest.main()
