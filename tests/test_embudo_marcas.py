"""zWeb-18: /admin/embudo (embudo de testers) y /admin/marcas (confiabilidad por marca).

SQLite en memoria. Ejecutar:  python -m unittest tests.test_embudo_marcas
"""
import csv
import io
import os
import secrets
import sys
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://dummy:dummy@localhost/dummy")
os.environ["ADMIN_TOKEN"] = "token-admin-de-prueba"
os.environ["PAGOOK_ENTORNO"] = "desarrollo"
os.environ.pop("SLUGS_DEMO", None)

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.admin.db import Base, get_db  # noqa: E402
import app.admin.models  # noqa: E402,F401
from app.admin.models import Empresa  # noqa: E402
from app.api.models_device import DeviceEstadoActual, DeviceEstadoHistorico  # noqa: E402
from app.api.models_incidente import DispositivoIncidente  # noqa: E402
from app.api.models_multiempresa import Membresia, Otp, TicketAcceso, Usuario  # noqa: E402
from app.api.models_webhook import Dispositivo, NotificacionRaw, PagoDetectado  # noqa: E402
from app.main import app  # noqa: E402
from app.services import confiabilidad_marcas as cm  # noqa: E402

TOKEN = "token-admin-de-prueba"
ADMIN = {"X-Admin-Token": TOKEN}


class _Base(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        Base.metadata.create_all(self.engine)

        def _override():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override
        self.client = TestClient(app)
        self.ahora = datetime.now(timezone.utc)
        db = self.Session()
        try:
            self._seed(db)
            db.commit()
        finally:
            db.close()

    def tearDown(self):
        app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)

    def hace(self, **kw):
        return (self.ahora - timedelta(**kw)).replace(tzinfo=None)

    def _empresa(self, db, slug, tipo="independiente", creada_hace=timedelta(days=1), **kw):
        e = Empresa(pais_codigo="PE", razon_social=slug.title(), nombre_comercial=slug.title(), slug=slug,
                    tipo_empresa=tipo, rubro="bodega", creada_en=(self.ahora - creada_hace).replace(tzinfo=None), **kw)
        db.add(e)
        db.flush()
        return e

    def _equipo(self, db, emp, marca="Xiaomi", modelo="Redmi 13", creado_hace=timedelta(hours=20),
                hb_hace=timedelta(minutes=2), activo=True, android="14", instalacion=None):
        d = Dispositivo(empresa_id=emp.id, token="tok_" + secrets.token_hex(8), nombre=modelo,
                        activo=activo, creado_en=(self.ahora - creado_hace).replace(tzinfo=None),
                        instalacion_id=instalacion)
        db.add(d)
        db.flush()
        if hb_hace is not None:
            db.add(DeviceEstadoActual(dispositivo_id=d.id, estado="verde", manufacturer=marca, modelo=modelo,
                                      android_version=android, app_version="1.7.1", listener_conectado=True,
                                      ultimo_heartbeat=self.ahora - hb_hace))
        return d

    def _seed(self, db):
        raise NotImplementedError


class EmbudoTest(_Base):
    def _otp(self, db, cel, hace, usado=False):
        db.add(Otp(celular=cel, codigo_hash="x", proposito="app", creado_en=self.ahora - hace,
                   expira_en=self.ahora - hace + timedelta(minutes=5),
                   usado_en=(self.ahora - hace + timedelta(minutes=1)) if usado else None))

    def _dueno(self, db, cel, emp, nombre, rol="dueno"):
        u = db.query(Usuario).filter(Usuario.celular == cel).first()
        if u is None:
            u = Usuario(nombre=nombre, celular=cel, activo=True)
            db.add(u)
            db.flush()
        db.add(Membresia(usuario_id=u.id, empresa_id=emp.id, rol=rol, activo=True))

    def _pago(self, db, disp, hace, **kw):
        raw = NotificacionRaw(empresa_id=disp.empresa_id, dispositivo_id=disp.id, package_app="com.bcp.innovacxion.yapeapp",
                              titulo="Yape", texto="Te yapearon S/ 987.65", estado_parseo="parseada",
                              timestamp_servidor=self.hace(**hace))
        db.add(raw)
        db.flush()
        db.add(PagoDetectado(empresa_id=disp.empresa_id, notificacion_raw_id=raw.id, metodo="yape",
                             monto=Decimal("987.65"), titular="Juan Secreto", recibido_en=self.hace(**hace), **kw))

    def _registro(self, db, cel):
        db.add(TicketAcceso(tipo="registro", celular=cel, pais="PE", token_hash="h" + cel, datos_equipo={},
                            expira_en=self.ahora, usado_en=self.ahora - timedelta(days=1)))

    def _seed(self, db):
        os.environ["CELULARES_PRUEBA"] = "+51 988 888 888"
        # 1) Pidió código 2 veces y no verificó.
        self._otp(db, "+51911111111", timedelta(days=3))
        self._otp(db, "+51911111111", timedelta(days=3, minutes=-10))
        # 2) Verificó, pero abandonó el registro.
        self._otp(db, "+51922222222", timedelta(days=2), usado=True)
        # 3) Creó cuenta y no tiene equipo (lo archivó).
        self._otp(db, "+51933333333", timedelta(days=2), usado=True)
        e3 = self._empresa(db, "sin-equipo")
        self._dueno(db, "+51933333333", e3, "Rosa")
        self._registro(db, "+51933333333")
        self._equipo(db, e3, activo=False)
        # 4) Se vinculó a un negocio existente: su equipo nuevo, no el viejo del negocio.
        self._otp(db, "+51944444444", timedelta(days=1), usado=True)
        tienda = self._empresa(db, "tienda", tipo="negocio", creada_hace=timedelta(days=200))
        self._equipo(db, tienda, marca="Samsung", modelo="Viejo", creado_hace=timedelta(days=100))
        self._dueno(db, "+51944444444", tienda, "Luis")
        self._equipo(db, tienda, marca="motorola", modelo="moto g06", creado_hace=timedelta(hours=23))
        # 5) Creó cuenta, equipo y pago real, pero sin heartbeat hace 10 días (no activo).
        self._otp(db, "+51955555555", timedelta(days=20), usado=True)
        e5 = self._empresa(db, "con-pago", creada_hace=timedelta(days=20))
        self._dueno(db, "+51955555555", e5, "Ana")
        self._registro(db, "+51955555555")
        d5 = self._equipo(db, e5, creado_hace=timedelta(days=20), hb_hace=timedelta(days=10))
        self._pago(db, d5, {"days": 19}, es_prueba=True)          # prueba: no cuenta
        self._pago(db, d5, {"days": 15})                          # el primero real
        self._pago(db, d5, {"days": 12})
        # 6) Llegó hasta el final: activo.
        self._otp(db, "+51966666666", timedelta(days=5), usado=True)
        e6 = self._empresa(db, "activo", creada_hace=timedelta(days=5))
        self._dueno(db, "+51966666666", e6, "Pedro")
        self._registro(db, "+51966666666")
        d6 = self._equipo(db, e6, creado_hace=timedelta(days=5))
        self._pago(db, d6, {"days": 1})
        # 7) Revisión de Google Play: oculto por defecto.
        self._otp(db, "+51977777777", timedelta(days=1), usado=True)
        rev = self._empresa(db, "revision-play", tipo="negocio", es_cuenta_revision=True)
        self._dueno(db, "+51977777777", rev, "Revisor")
        self._equipo(db, rev, marca="Google", modelo="Pixel", creado_hace=timedelta(hours=1))
        # 8) Número de prueba (CELULARES_PRUEBA): oculto por defecto.
        self._otp(db, "+51988888888", timedelta(days=1))

    def tearDown(self):
        os.environ.pop("CELULARES_PRUEBA", None)
        super().tearDown()

    def _get(self, **params):
        r = self.client.get("/api/v1/admin/embudo", params=params, headers=ADMIN)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_conteos_del_embudo(self):
        d = self._get()
        self.assertEqual([p["cantidad"] for p in d["embudo"]], [6, 5, 4, 3, 2, 1])
        self.assertIsNone(d["embudo"][0]["pct_anterior"])
        self.assertEqual([p["pct_anterior"] for p in d["embudo"][1:]], [83.3, 80.0, 75.0, 66.7, 50.0])
        pasos = {n["celular_mascara"][-3:]: n["paso"] for n in d["numeros"]}
        self.assertEqual(pasos, {"111": "codigo", "222": "verifico", "333": "cuenta",
                                 "444": "equipo", "555": "pago", "666": "activo"})
        por = {n["celular_mascara"][-3:]: n for n in d["numeros"]}
        self.assertEqual(por["111"]["codigos_pedidos"], 2)
        self.assertEqual(por["333"]["cuenta"], "creo")
        self.assertEqual(por["444"]["cuenta"], "vinculo")
        self.assertEqual((por["444"]["marca"], por["444"]["modelo"], por["444"]["equipos"]), ("Motorola", "moto g06", 1))
        self.assertEqual(por["666"]["estado"], "verde")
        self.assertIsNone(por["222"]["estado"])
        # Fecha del primer pago REAL (no el de prueba).
        esperado = (self.ahora - timedelta(days=15)).astimezone(timezone(timedelta(hours=-5))).strftime("%Y-%m-%d")
        self.assertTrue(por["555"]["primer_pago_lima"].startswith(esperado))
        self.assertFalse(por["555"]["activo_7d"])

    def test_exclusion_revision_y_numeros_de_prueba(self):
        d = self._get()
        finales = {n["celular_mascara"][-3:] for n in d["numeros"]}
        self.assertNotIn("777", finales)
        self.assertNotIn("888", finales)
        self.assertEqual(d["ocultas_prueba"], 2)
        d = self._get(prueba="1")
        motivos = {n["celular_mascara"][-3:]: n["motivo_prueba"] for n in d["numeros"]}
        self.assertEqual(motivos["777"], "cuenta de revisión o demo")
        self.assertEqual(motivos["888"], "número de prueba")
        self.assertEqual(d["embudo"][0]["cantidad"], 8)

    def test_filtros(self):
        d = self._get(paso="verifico")
        self.assertEqual([n["celular_mascara"][-3:] for n in d["numeros"]], ["222"])
        self.assertEqual(d["embudo"][0]["cantidad"], 6)            # el embudo no se recorta por paso
        d = self._get(alcance="independientes")
        self.assertNotIn("444", {n["celular_mascara"][-3:] for n in d["numeros"]})
        hoy = self.ahora.astimezone(timezone(timedelta(hours=-5))).date()
        d = self._get(desde=(hoy - timedelta(days=4)).isoformat())
        self.assertEqual({n["celular_mascara"][-3:] for n in d["numeros"]}, {"111", "222", "333", "444"})

    def test_privacidad_sin_numeros_montos_ni_textos(self):
        r = self.client.get("/api/v1/admin/embudo", headers=ADMIN)
        for prohibido in ("+51955555555", "987.65", "Te yapearon", "Juan Secreto"):
            self.assertNotIn(prohibido, r.text)
        self.client.post("/admin/acceso", data={"token": TOKEN, "destino": "/admin/embudo"})
        html = self.client.get("/admin/embudo").text
        for prohibido in ("+51955555555", "987.65", "Te yapearon", "Juan Secreto"):
            self.assertNotIn(prohibido, html)
        self.assertIn("••• 555", html)

    def test_ver_numero_completo_queda_en_auditoria(self):
        ref = next(n["ref"] for n in self._get()["numeros"] if n["celular_mascara"].endswith("555"))
        with self.assertLogs("pagook", level="INFO") as logs:
            r = self.client.get(f"/api/v1/admin/embudo/celular/{ref}", headers=ADMIN)
        self.assertEqual(r.json()["celular"], "+51955555555")
        self.assertTrue(any("AUDITORIA" in m and "número completo" in m for m in logs.output))

    def test_csv_con_auditoria(self):
        with self.assertLogs("pagook", level="INFO") as logs:
            r = self.client.get("/admin/embudo.csv", headers=ADMIN)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(any("AUDITORIA embudo: CSV exportado" in m and "filas=6" in m for m in logs.output))
        filas = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
        self.assertEqual(len(filas), 7)
        self.assertIn("+51955555555", r.text)
        self.assertNotIn("987.65", r.text)

    def test_acceso_denegado_sin_superadmin(self):
        for url in ("/api/v1/admin/embudo", "/admin/embudo.csv", "/api/v1/admin/embudo/celular/1",
                    "/api/v1/admin/marcas"):
            self.assertEqual(self.client.get(url).status_code, 401, url)
            self.assertEqual(self.client.get(url, headers={"X-Admin-Token": "otro"}).status_code, 401, url)
        for url in ("/admin/embudo", "/admin/marcas"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 401)
            self.assertIn('action="/admin/acceso"', r.text)
            # El X-Admin-Token no abre las páginas HTML (solo la cookie de sesión).
            self.assertEqual(self.client.get(url, headers=ADMIN).status_code, 401)


class MarcasTest(_Base):
    def _historico(self, db, disp, horas, rojo_cada=0):
        for k in range(1, horas + 1):
            est = "rojo" if rojo_cada and k % rojo_cada == 0 else "verde"
            db.add(DeviceEstadoHistorico(dispositivo_id=disp.id,
                                         hora_inicio=self.ahora - timedelta(hours=k) + timedelta(minutes=1),
                                         hora_fin=self.ahora - timedelta(hours=k - 1), estado_predominante=est))

    def _seed(self, db):
        semana = timedelta(days=10)
        # Xiaomi: 3 equipos en verde todo el tiempo (uno con marca en minúsculas).
        self.xiaomi = []
        for i, marca in enumerate(("Xiaomi", "xiaomi", "XIAOMI")):
            e = self._empresa(db, f"x{i}")
            d = self._equipo(db, e, marca=marca, modelo="Redmi 13", creado_hace=semana, android=("13", "14", "14")[i])
            self._historico(db, d, 168)
            self.xiaomi.append(d)
        # Uno con 1 incidente cerrado en 30 min.
        db.add(DispositivoIncidente(dispositivo_id=self.xiaomi[0].id, empresa_id=self.xiaomi[0].empresa_id,
                                    tipo="alarma", causa="lector_desconectado", mensaje="m",
                                    ocurrido_en=self.ahora - timedelta(days=1),
                                    cerrada_en=self.ahora - timedelta(days=1) + timedelta(minutes=30), activa=False))
        # Samsung A15: 3 equipos, 1 de cada 4 horas en rojo (75 %).
        for i in range(3):
            e = self._empresa(db, f"s{i}")
            self._historico(db, self._equipo(db, e, marca="samsung", modelo="Galaxy A15", creado_hace=semana), 168, 4)
        # Motorola: un solo equipo -> sin probar.
        e = self._empresa(db, "m0")
        self._historico(db, self._equipo(db, e, marca="motorola", modelo="moto g06", creado_hace=semana), 168)
        # Fuera: archivado (reemplazado), sin heartbeat hace 9 días, y revisión de Google.
        e = self._empresa(db, "fuera")
        self._equipo(db, e, marca="Xiaomi", modelo="Redmi 13", activo=False, creado_hace=semana)
        self._equipo(db, e, marca="Xiaomi", modelo="Redmi 13", creado_hace=timedelta(days=30), hb_hace=timedelta(days=9))
        rev = self._empresa(db, "revision-play", tipo="negocio", es_cuenta_revision=True)
        self._equipo(db, rev, marca="Google", modelo="Pixel", creado_hace=semana)

    def _get(self, **params):
        r = self.client.get("/api/v1/admin/marcas", params=params, headers=ADMIN)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_agrupacion_por_marca_y_modelo(self):
        d = self._get()
        marcas = {m["marca"]: m for m in d["marcas"]}
        self.assertEqual(set(marcas), {"Xiaomi", "Samsung", "Motorola"})
        self.assertEqual(d["total_equipos"], 7)
        x = marcas["Xiaomi"]
        self.assertEqual(x["equipos"], 3)                          # sin archivado ni inactivo
        self.assertEqual([m["modelo"] for m in x["modelos"]], ["Redmi 13"])
        self.assertEqual(x["androids"], ["13", "14"])
        self.assertEqual(len(x["modelos"][0]["dispositivos"]), 3)
        self.assertEqual(x["verde_pct"], 100.0)
        self.assertEqual((x["cobertura_pct"], x["verde_reportado_pct"]), (100.0, 100.0))
        self.assertEqual(marcas["Samsung"]["verde_reportado_pct"], 75.0)
        self.assertEqual(x["alarmas"], 1)
        self.assertEqual(x["recuperacion_mediana"], cm_fmt(1800))
        self.assertEqual(x["causas"], [{"causa": "lector desconectado", "veces": 1}])
        self.assertIsNone(x["motivos_cierre"])
        self.assertEqual(marcas["Samsung"]["verde_pct"], 75.0)

    def test_nivel_sugerido_en_la_pagina(self):
        marcas = {m["marca"]: m for m in self._get()["marcas"]}
        self.assertEqual(marcas["Xiaomi"]["nivel"]["clave"], "recomendado")
        self.assertEqual(marcas["Samsung"]["nivel"]["clave"], "problemas")
        self.assertEqual(marcas["Motorola"]["nivel"]["clave"], "sin_probar")

    def test_exclusion_revision(self):
        self.assertNotIn("Google", {m["marca"] for m in self._get()["marcas"]})
        d = self._get(prueba="1")
        self.assertIn("Google", {m["marca"] for m in d["marcas"]})

    def test_html_con_sesion(self):
        self.client.post("/admin/acceso", data={"token": TOKEN, "destino": "/admin/marcas"})
        r = self.client.get("/admin/marcas")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Redmi 13", r.text)


def cm_fmt(segundos):
    from app.services.incidentes import fmt_duracion
    return fmt_duracion(segundos)


class NivelSugeridoTest(unittest.TestCase):
    def test_reglas(self):
        n = cm.nivel_sugerido
        self.assertEqual(n(3, 3, 99.0, 0.0)["clave"], "recomendado")
        self.assertEqual(n(3, 3, 98.0, 0.1)["clave"], "recomendado")
        self.assertEqual(n(3, 3, 99.0, 0.5)["clave"], "compatible")    # muchos incidentes
        self.assertEqual(n(5, 7, 95.0, 0.0)["clave"], "compatible")
        self.assertEqual(n(5, 7, 90.0, 0.0)["clave"], "compatible")
        self.assertEqual(n(5, 7, 89.9, 0.0)["clave"], "problemas")
        self.assertEqual(n(2, 7, 100.0, 0.0)["clave"], "sin_probar")   # pocos equipos
        self.assertEqual(n(5, 2, 100.0, 0.0)["clave"], "sin_probar")   # pocos días
        self.assertEqual(n(5, 7, None, None)["clave"], "sin_probar")
        self.assertEqual(n(3, 3, 99.0, None)["icono"], "🟢")


if __name__ == "__main__":
    unittest.main()
