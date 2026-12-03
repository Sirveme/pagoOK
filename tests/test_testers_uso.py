"""zWeb-19: /admin/testers-uso (calificación de testers por uso, con nombre y WhatsApp).

SQLite en memoria. Ejecutar:  python -m unittest tests.test_testers_uso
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

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.admin.db import Base, get_db  # noqa: E402
import app.admin.models  # noqa: E402,F401
from app.admin.models import Empresa  # noqa: E402
from app.api.models_device import DeviceEstadoActual  # noqa: E402
from app.api.models_multiempresa import Membresia, Usuario  # noqa: E402
from app.api.models_webhook import Dispositivo, PagoDetectado  # noqa: E402
from app.main import app  # noqa: E402
from app.services import uso_testers as ut  # noqa: E402

TOKEN = "token-admin-de-prueba"
ADMIN = {"X-Admin-Token": TOKEN}
URL = "/api/v1/admin/testers-uso"


class _Base(unittest.TestCase):
    CON_COLUMNA = True

    def setUp(self):
        os.environ["CELULARES_PRUEBA"] = "+51988888888"
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        Base.metadata.create_all(self.engine)
        if self.CON_COLUMNA:   # sql/acepta_contacto_2026-12.sql
            with self.engine.begin() as c:
                c.execute(text("ALTER TABLE empresa ADD COLUMN acepta_contacto BOOLEAN NOT NULL DEFAULT 1"))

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
        os.environ.pop("CELULARES_PRUEBA", None)
        app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)

    def _cuenta(self, db, slug, celular, nombre, hb_hace=timedelta(minutes=5), con_equipo=True, **kw):
        e = Empresa(pais_codigo="PE", razon_social=slug.title(), nombre_comercial=slug.title(), slug=slug,
                    tipo_empresa="independiente", rubro="bodega",
                    creada_en=(self.ahora - timedelta(days=20)).replace(tzinfo=None), **kw)
        db.add(e)
        db.flush()
        u = Usuario(nombre=nombre, celular=celular, activo=True)
        db.add(u)
        db.flush()
        db.add(Membresia(usuario_id=u.id, empresa_id=e.id, rol="dueno", activo=True))
        if con_equipo:
            d = Dispositivo(empresa_id=e.id, token="tok_" + secrets.token_hex(8), nombre="x", activo=True,
                            creado_en=(self.ahora - timedelta(days=20)).replace(tzinfo=None))
            db.add(d)
            db.flush()
            db.add(DeviceEstadoActual(dispositivo_id=d.id, estado="verde", manufacturer="xiaomi", modelo="Redmi 13",
                                      ultimo_heartbeat=self.ahora - hb_hace))
        return e

    def _pagos(self, db, emp, dias, por_dia, monto="10.00", **kw):
        for k in range(1, dias + 1):
            for s in range(por_dia):
                db.add(PagoDetectado(empresa_id=emp.id, metodo="yape", monto=Decimal(monto), titular="Juan Secreto",
                                     recibido_en=(self.ahora - timedelta(days=k, seconds=s)).replace(tzinfo=None), **kw))

    def _seed(self, db):
        self.necesita = self._cuenta(db, "necesita", "+51911111111", "Ana Pérez")
        self._pagos(db, self.necesita, dias=9, por_dia=4)
        self.frecuente = self._cuenta(db, "frecuente", "+51922222222", "Beto Ruiz")
        self._pagos(db, self.frecuente, dias=6, por_dia=1)
        self.ocasional = self._cuenta(db, "ocasional", "+51933333333", "Carla")
        self._pagos(db, self.ocasional, dias=1, por_dia=2)
        # Solo pagos de prueba, dudosos y egresos: no cuentan -> sin pagos aún.
        self.sin_pagos = self._cuenta(db, "sin-pagos", "+51944444444", "Diego")
        self._pagos(db, self.sin_pagos, dias=10, por_dia=5, es_prueba=True)
        self._pagos(db, self.sin_pagos, dias=2, por_dia=1, tipo_incierto=True)
        self._pagos(db, self.sin_pagos, dias=2, por_dia=1, tipo="egreso")
        # Mucho uso, pero sin heartbeat hace 4 días -> inactivo.
        self.inactivo = self._cuenta(db, "inactivo", "+51955555555", "Elena", hb_hace=timedelta(days=4))
        self._pagos(db, self.inactivo, dias=10, por_dia=5)
        self.sin_equipo = self._cuenta(db, "sin-equipo", "+51966666666", "Fito", con_equipo=False)
        # Excluidas: revisión de Google, demo y número de prueba.
        rev = self._cuenta(db, "revision-play", "+51977777777", "Revisor", es_cuenta_revision=True)
        self._pagos(db, rev, dias=9, por_dia=4)
        self._cuenta(db, "perusistemas", "+51999999999", "Demo")
        self._cuenta(db, "prueba", "+51988888888", "Tester interno")

    def _get(self, **params):
        r = self.client.get(URL, params=params, headers=ADMIN)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _por_slug(self, datos):
        return {c["empresa"].lower(): c for c in datos["cuentas"]}


class TestersUsoTest(_Base):
    def test_cada_calificacion(self):
        c = self._por_slug(self._get())
        esperado = {"necesita": "necesita", "frecuente": "frecuente", "ocasional": "ocasional",
                    "sin-pagos": "sin_pagos", "inactivo": "inactivo", "sin-equipo": "inactivo"}
        self.assertEqual({k: v["calificacion"] for k, v in c.items()}, esperado)
        n = c["necesita"]
        self.assertEqual((n["pagos_reales"], n["dias_con_pagos"], n["pagos_por_dia"]), (36, 9, 4.0))
        self.assertEqual(n["total_recibido"], "S/ 360.00")
        self.assertEqual(n["whatsapp"], "+51911111111")
        self.assertEqual((n["marca"], n["modelo"]), ("Xiaomi", "Redmi 13"))
        self.assertIsNotNone(n["ultimo_pago_lima"])
        self.assertEqual(c["inactivo"]["pagos_reales"], 50)          # los números se ven igual

    def test_orden_y_resumen(self):
        d = self._get()
        self.assertEqual([x["calificacion"] for x in d["cuentas"]],
                         ["necesita", "frecuente", "ocasional", "sin_pagos", "inactivo", "inactivo"])
        self.assertEqual({r["calificacion"]: r["cantidad"] for r in d["resumen"]},
                         {"necesita": 1, "frecuente": 1, "ocasional": 1, "sin_pagos": 1, "inactivo": 2})

    def test_pagos_de_prueba_no_cuentan(self):
        s = self._por_slug(self._get())["sin-pagos"]
        self.assertEqual((s["pagos_reales"], s["dias_con_pagos"], s["total_recibido"], s["ultimo_pago_lima"]),
                         (0, 0, None, None))

    def test_exclusiones(self):
        nombres = set(self._por_slug(self._get()))
        self.assertNotIn("revision-play", nombres)
        self.assertNotIn("perusistemas", nombres)
        self.assertNotIn("prueba", nombres)

    def test_filtros(self):
        d = self._get(calificacion="inactivo")
        self.assertEqual({c["empresa"].lower() for c in d["cuentas"]}, {"inactivo", "sin-equipo"})
        self.assertEqual(self._get(rubro="restaurante")["total"], 0)
        manana = (self.ahora + timedelta(days=2)).astimezone(timezone(timedelta(hours=-5))).date().isoformat()
        self.assertEqual(self._get(desde=manana)["total"], 0)

    def test_saludo_y_enlace_whatsapp(self):
        c = self._por_slug(self._get())
        s = c["sin-pagos"]
        self.assertEqual(s["saludo"], "Hola Diego, vi que instalaste PagoOK. ¿Te ayudo a dejarlo listo?")
        self.assertTrue(s["whatsapp_url"].startswith("https://wa.me/51944444444?text=Hola%20Diego"))

    def test_no_contactar_oculta_el_boton(self):
        with self.assertLogs("pagook", level="INFO") as logs:
            r = self.client.post(f"{URL}/{self.frecuente.id}/contacto", json={"acepta": False}, headers=ADMIN)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(any("AUDITORIA testers-uso: preferencia de contacto" in m for m in logs.output))
        f = self._por_slug(self._get())["frecuente"]
        self.assertFalse(f["acepta_contacto"])
        self.assertIsNone(f["whatsapp_url"])
        self.assertIsNone(f["saludo"])
        filas = list(csv.DictReader(io.StringIO(self.client.get("/admin/testers-uso.csv", headers=ADMIN).text.lstrip("﻿"))))
        fila = next(x for x in filas if x["Nombre"] == "Beto Ruiz")
        self.assertEqual(fila["WhatsApp"], "No contactar")
        # La página: la fila muestra «No contactar» y solo las demás tienen botón.
        self.client.post("/admin/acceso", data={"token": TOKEN, "destino": "/admin/testers-uso"})
        html = self.client.get("/admin/testers-uso").text
        self.assertIn("No contactar", html)
        self.assertNotIn("wa.me/51922222222", html)
        self.assertIn("wa.me/51911111111", html)
        # Se puede volver a permitir.
        self.client.post(f"{URL}/{self.frecuente.id}/contacto", json={"acepta": True}, headers=ADMIN)
        self.assertTrue(self._por_slug(self._get())["frecuente"]["acepta_contacto"])

    def test_contacto_valida_entrada(self):
        u = f"{URL}/{self.frecuente.id}/contacto"
        self.assertEqual(self.client.post(u, data={"acepta": "false"}, headers=ADMIN).status_code, 415)
        self.assertEqual(self.client.post(u, json={"acepta": "no"}, headers=ADMIN).status_code, 400)
        self.assertEqual(self.client.post(f"{URL}/99999/contacto", json={"acepta": False}, headers=ADMIN).status_code, 404)

    def test_csv_con_auditoria_y_sin_montos_individuales(self):
        with self.assertLogs("pagook", level="INFO") as logs:
            r = self.client.get("/admin/testers-uso.csv", headers=ADMIN)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(any("AUDITORIA testers-uso: CSV exportado" in m and "filas=6" in m for m in logs.output))
        filas = list(csv.DictReader(io.StringIO(r.text.lstrip("﻿"))))
        self.assertEqual(len(filas), 6)
        self.assertEqual(filas[0]["WhatsApp"], "+51911111111")
        self.assertEqual(filas[0]["Calificación"], "Lo necesita")
        for texto in (r.text, self.client.get(URL, headers=ADMIN).text):
            self.assertNotIn("Juan Secreto", texto)
            self.assertNotIn("10.00", texto)                     # ningún pago uno por uno

    def test_acceso_denegado_sin_superadmin(self):
        for url in (URL, "/admin/testers-uso.csv"):
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, headers={"X-Admin-Token": "otro"}).status_code, 401)
        r = self.client.post(f"{URL}/{self.frecuente.id}/contacto", json={"acepta": False})
        self.assertEqual(r.status_code, 401)
        r = self.client.get("/admin/testers-uso")
        self.assertEqual(r.status_code, 401)
        self.assertIn('action="/admin/acceso"', r.text)
        self.assertNotIn("+51911111111", r.text)
        self.assertEqual(self.client.get("/admin/testers-uso", headers=ADMIN).status_code, 401)


class SinColumnaTest(_Base):
    """Antes de correr el SQL: la página funciona y todas aceptan contacto."""
    CON_COLUMNA = False

    def test_sin_sql(self):
        d = self._get()
        self.assertFalse(d["contacto_disponible"])
        self.assertTrue(all(c["acepta_contacto"] for c in d["cuentas"]))
        r = self.client.post(f"{URL}/{self.frecuente.id}/contacto", json={"acepta": False}, headers=ADMIN)
        self.assertEqual(r.status_code, 503)


class CalificarTest(unittest.TestCase):
    def test_reglas(self):
        c = ut.calificar
        self.assertEqual(c(True, 1, 24, 8), "necesita")
        self.assertEqual(c(True, 1, 23, 8), "frecuente")        # 2,9 por día
        self.assertEqual(c(True, 1, 30, 7), "frecuente")        # 7 días < 8
        self.assertEqual(c(True, 1, 5, 5), "frecuente")
        self.assertEqual(c(True, 1, 4, 4), "ocasional")
        self.assertEqual(c(True, 1, 1, 1), "ocasional")
        self.assertEqual(c(True, 1, 0, 0), "sin_pagos")
        self.assertEqual(c(True, 72, 0, 0), "sin_pagos")         # justo 3 días: todavía activo
        self.assertEqual(c(True, 73, 50, 10), "inactivo")
        self.assertEqual(c(True, None, 0, 0), "inactivo")        # nunca envió heartbeat
        self.assertEqual(c(False, 1, 50, 10), "inactivo")        # sin equipo

    def test_saludo_sin_nombre(self):
        self.assertEqual(ut.saludo("sin_pagos", None), "Hola, vi que instalaste PagoOK. ¿Te ayudo a dejarlo listo?")


if __name__ == "__main__":
    unittest.main()
