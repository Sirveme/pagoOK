"""zWeb-22: POST /api/v1/app/interpretar (preguntas con IA) y /admin/consultas-ia.

El modelo está simulado a nivel HTTP: se usa el SDK real, sin red. SQLite en
memoria. Ejecutar:  python -m unittest tests.test_interpretar
"""
import json
import os
import subprocess
import sys
import time
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://dummy:dummy@localhost/dummy")
os.environ["PAGOOK_ENTORNO"] = "desarrollo"
os.environ["ADMIN_TOKEN"] = "token-admin-de-prueba"

import anthropic  # noqa: E402
import httpx2  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.admin.db import Base, get_db  # noqa: E402
import app.admin.models  # noqa: E402,F401
from app.admin.models import Empresa  # noqa: E402
from app.api import router_interpretar as ri  # noqa: E402
from app.api.models_consulta_ia import ConsultaIA  # noqa: E402
from app.api.models_pregunta import PreguntaAnonima  # noqa: E402
from app.api.models_webhook import Dispositivo  # noqa: E402
from app.main import app  # noqa: E402
from app.services import eliminacion  # noqa: E402
from app.services import interprete_ia as ia  # noqa: E402
from app.services import preguntas, vocabulario  # noqa: E402
from app.services.anonimizar import anonimizar  # noqa: E402

TOKEN = "token-admin-de-prueba"
URL = "/api/v1/app/interpretar"
NO = {"entendido": False}
CLAVE = "sk-ant-clave-de-prueba"
PREGUNTA = {"texto": "¿cuánto me cayó desde que abrí?", "ahora": "2026-12-17T16:05:00-05:00",
            "alias": ["mi esposo", "mis hijos"]}
BUENA = {"entendido": True, "intencion": "total", "desde": "2026-12-17T06:00:00-05:00",
         "hasta": "2026-12-17T16:05:00-05:00", "billetera": "todas", "persona": None, "monto": None,
         "limite": None, "aclarar": None}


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
        preguntas.reiniciar_cupo()
        self.c = TestClient(app)
        self.db = self.Session()
        self.empresa = Empresa(pais_codigo="PE", razon_social="TAXI JUAN", nombre_comercial="Taxi Juan",
                               slug="taxi-juan", estado_cuenta="activa")
        self.db.add(self.empresa)
        self.db.flush()
        self.disp = [Dispositivo(empresa_id=self.empresa.id, token=f"tok-{i}", nombre=f"Cel {i}", activo=True,
                                 app_version="1.9.9")
                     for i in (1, 2)]
        self.db.add_all(self.disp)
        self.db.commit()

        self.pedidos = []
        self.modelo = dict(BUENA)          # lo que «responde» el modelo
        self.estado_http, self.stop, self.demora = 200, "end_turn", 0
        self.sdk = anthropic.Anthropic(api_key=CLAVE, max_retries=0, http_client=anthropic.DefaultHttpxClient(
            transport=httpx2.MockTransport(self._anthropic)))
        for p in (mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": CLAVE}),
                  mock.patch.object(ia, "_cliente", lambda: self.sdk)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)

    def _anthropic(self, request):
        self.pedidos.append(json.loads(request.content))
        time.sleep(self.demora)
        if self.estado_http != 200:
            return httpx2.Response(self.estado_http, json={
                "type": "error", "error": {"type": "api_error", "message": "eco " + PREGUNTA["texto"]}})
        texto = self.modelo if isinstance(self.modelo, str) else json.dumps(self.modelo)
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": ia.MODELO,
            "content": [{"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": texto}],
            "stop_reason": self.stop, "stop_sequence": None, "usage": {"input_tokens": 900, "output_tokens": 90}})

    def preguntar(self, token="tok-1", **cambios):
        r = self.c.post(URL, json={**PREGUNTA, **cambios}, headers={"X-Device-Token": token})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def filas(self):
        self.db.expire_all()
        return self.db.query(ConsultaIA).all()


class InterpretarTest(Base_):
    def test_formato_valido(self):
        self.assertEqual(self.preguntar(), BUENA)
        f, = self.filas()
        self.assertEqual((f.dispositivo_id, f.entendido, f.fecha), (self.disp[0].id, True, ri._hoy_lima()))

    def test_lo_que_se_envia_al_proveedor(self):
        self.preguntar()
        p, = self.pedidos
        self.assertEqual(p["model"], "claude-haiku-5-5")
        self.assertEqual(p["output_config"]["format"]["type"], "json_schema")
        self.assertNotIn("temperature", p)      # este modelo la rechaza con 400
        self.assertEqual(json.loads(p["messages"][0]["content"]), {
            "pregunta": PREGUNTA["texto"], "ahora": "jueves 2026-12-17T16:05:00-05:00",
            "etiquetas": PREGUNTA["alias"]})
        self.assertNotIn("Taxi Juan", json.dumps(p))

    def test_exige_token_de_dispositivo(self):
        self.assertEqual(self.c.post(URL, json=PREGUNTA).status_code, 401)
        self.assertEqual(self.c.post(URL, json=PREGUNTA, headers={"X-Device-Token": "x"}).status_code, 401)
        self.assertEqual(self.pedidos, [])

    def test_respuestas_invalidas_del_modelo(self):
        casos = ["esto no es json", "[]", {"entendido": False}, {**BUENA, "entendido": "si"},
                 {**BUENA, "intencion": "borrar"}, {**BUENA, "intencion": None}, {**BUENA, "billetera": "bcp"},
                 {**BUENA, "desde": None}, {**BUENA, "desde": "ayer"}, {**BUENA, "hasta": "2026-12-16T00:00:00-05:00"},
                 {**BUENA, "desde": "2026-12-18T00:00:00-05:00", "hasta": "2026-12-18T10:00:00-05:00"},
                 {**BUENA, "monto": -5}, {**BUENA, "intencion": "quienes_monto"}]
        for caso in casos:
            with self.subTest(caso=caso):
                self.modelo = caso
                self.assertEqual(self.preguntar(), NO)
        self.assertFalse(any(f.entendido for f in self.filas()))

    def test_fechas_en_lima_y_nunca_en_el_futuro(self):
        self.modelo = {**BUENA, "desde": "2026-12-17T11:00:00Z", "hasta": "2026-12-17T23:59:59-05:00"}
        r = self.preguntar(ahora="2026-12-17T21:05:00Z")
        self.assertEqual((r["desde"], r["hasta"]), ("2026-12-17T06:00:00-05:00", "2026-12-17T16:05:00-05:00"))

    def test_monto_y_aclarar(self):
        self.modelo = {**BUENA, "intencion": "quienes_monto", "monto": 8, "aclarar": " ¿De hoy o de ayer? "}
        r = self.preguntar(texto="¿quién me yapeó 8 soles?")
        self.assertEqual((r["monto"], r["aclarar"]), (8.0, "¿De hoy o de ayer?"))

    def test_ranking(self):
        base = {**BUENA, "intencion": "ranking", "desde": "2026-12-01T00:00:00-05:00"}
        for del_modelo, esperado in ((None, 1), (1, 1), (5, 5), (500, ia.MAX_LIMITE)):
            with self.subTest(limite=del_modelo):
                self.modelo = {**base, "limite": del_modelo}
                self.assertEqual(self.preguntar(texto="mis mejores clientes del mes"), {**base, "limite": esperado})
        del self.modelo["limite"]
        self.assertEqual(self.preguntar()["limite"], 1)
        for cambio in ({"limite": 0}, {"limite": -3}, {"limite": 2.5}, {"limite": "3"}, {"limite": True},
                       {"monto": 8}):
            with self.subTest(**cambio):
                self.modelo = {**base, **cambio}
                self.assertEqual(self.preguntar(), NO)

    def test_limite_solo_en_ranking(self):
        for intencion in set(ia.INTENCIONES) - {"ranking"}:
            with self.subTest(intencion=intencion):
                self.modelo = {**BUENA, "intencion": intencion, "monto": 8, "limite": 3}
                self.assertIsNone(self.preguntar()["limite"])

    def test_persona_solo_del_texto_o_de_las_etiquetas(self):
        casos = [("¿me pagó Rosa Quispe hoy?", "rosa quispe", "Rosa Quispe"),
                 ("¿cuánto mandó José?", "Jose", "José"),
                 ("¿cuánto mandaron los chicos?", "Mis hijos", "mis hijos"),      # etiqueta
                 ("¿me pagó Rosa hoy?", "Rosa Quispe", None),                     # apellido inventado
                 ("¿cuánto mandó mi hermana?", "Carmen", None),                   # nombre inventado
                 ("¿cuánto mandó Rosalía?", "Rosa", None),                        # no es la palabra completa
                 ("¿cuánto cayó?", "  ", None)]
        for texto, del_modelo, esperado in casos:
            with self.subTest(texto=texto, persona=del_modelo):
                self.modelo = {**BUENA, "persona": del_modelo}
                r = self.preguntar(texto=texto)
                if esperado is None:
                    self.assertEqual(r, NO)
                else:
                    self.assertEqual(r["persona"], esperado)

    def test_tiempo_maximo(self):
        self.demora = 0.6
        with mock.patch.object(ia, "TIEMPO_MAX_S", 0.1), self.assertLogs("pagook", "WARNING") as logs:
            inicio = time.monotonic()
            self.assertEqual(self.preguntar(), NO)
            self.assertLess(time.monotonic() - inicio, 0.5)
        self.assertIn("tiempo máximo", logs.output[0])
        self.assertEqual(ia.TIEMPO_MAX_S, 4.0)
        self.assertFalse(self.filas()[0].entendido)
        time.sleep(0.6)      # deja terminar el hilo antes de cerrar la prueba

    def test_fallas_del_proveedor(self):
        for estado in (400, 401, 429, 500, 529):
            with self.subTest(estado=estado):
                self.estado_http = estado
                self.assertEqual(self.preguntar(), NO)
        self.assertEqual(len(self.pedidos), 5)       # sin reintentos
        self.estado_http = 200
        for stop in ("refusal", "max_tokens"):
            with self.subTest(stop=stop):
                self.stop = stop
                self.assertEqual(self.preguntar(), NO)

    def test_el_sdk_se_carga_al_arrancar(self):
        """Importarlo en la primera pregunta consumiría el tiempo máximo."""
        codigo = ("import sys; import app.services.interprete_ia; "
                  "sys.exit('anthropic.resources.messages' not in sys.modules)")
        self.assertEqual(subprocess.run([sys.executable, "-c", codigo]).returncode, 0)

    def test_sin_clave(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": " "}), self.assertLogs("pagook", "WARNING") as logs:
            self.assertEqual(self.preguntar(), NO)
        self.assertIn("falta ANTHROPIC_API_KEY", logs.output[0])
        self.assertEqual((self.pedidos, self.filas()), ([], []))

    def test_tope_diario_por_dispositivo(self):
        self.db.add_all([ConsultaIA(fecha=ri._hoy_lima(), dispositivo_id=self.disp[0].id) for _ in range(29)])
        self.db.add_all([ConsultaIA(fecha=ri._hoy_lima() - timedelta(days=1), dispositivo_id=self.disp[0].id)
                         for _ in range(30)])
        self.db.commit()
        self.assertEqual(self.preguntar(), BUENA)           # la número 30 del día
        self.assertEqual(self.preguntar(), NO)              # la 31 no llega al modelo
        self.assertEqual(len(self.pedidos), 1)
        self.assertEqual(self.preguntar(token="tok-2"), BUENA)

    def test_texto_vacio_o_muy_largo_no_gasta(self):
        self.assertEqual(self.preguntar(texto="  "), NO)
        self.assertEqual(self.preguntar(texto="a" * 301), NO)
        self.assertEqual((self.pedidos, self.filas()), ([], []))

    def test_ni_la_base_ni_los_logs_tienen_la_pregunta(self):
        self.assertEqual({c.name for c in ConsultaIA.__table__.columns},
                         {"id", "fecha", "dispositivo_id", "entendido", "milisegundos"})
        with self.assertLogs(level="INFO") as logs:
            self.preguntar()
            self.estado_http = 500                          # el error repite la pregunta
            self.preguntar()
        salida = "\n".join(logs.output)
        self.assertIn("InternalServerError", salida)
        for privado in ("cayó", "mis hijos", "esposo", CLAVE):
            self.assertNotIn(privado, salida)

    def test_eliminar_la_cuenta_borra_el_conteo(self):
        self.preguntar()
        conteos = eliminacion.eliminar_empresa(self.db, self.db.get(Empresa, self.empresa.id), "autoservicio")
        self.db.commit()
        self.assertEqual((conteos["consulta_ia"], self.filas()), (1, []))


class PreguntasTest(Base_):
    LOTE = "/api/v1/app/preguntas"

    def guardadas(self):
        self.db.expire_all()
        return self.db.query(PreguntaAnonima).order_by(PreguntaAnonima.texto).all()

    def lote(self, *items, token="tok-1", **extra):
        cuerpo = {"preguntas": [{"id": str(uuid.uuid4()), **i} for i in items], **extra}
        return cuerpo, self.c.post(self.LOTE, json=cuerpo, headers={"X-Device-Token": token})

    def test_la_tabla_no_identifica_a_nadie(self):
        self.assertEqual({c.name for c in PreguntaAnonima.__table__.columns},
                         {"id", "texto", "pais", "idioma", "app_version", "via", "entendido", "intencion", "fecha"})
        self.assertFalse(PreguntaAnonima.__table__.foreign_keys)

    def test_interpretar_guarda_solo_con_permiso(self):
        self.preguntar()
        self.assertEqual(self.guardadas(), [])
        self.modelo = {**BUENA, "persona": "Yuleisy"}
        self.preguntar(texto="¿Cuánto me pagó Yuleisy hoy?", guardar_pregunta=True, idioma="es-PE")
        f, = self.guardadas()
        self.assertEqual((f.texto, f.pais, f.idioma, f.app_version, f.via, f.entendido, f.intencion, f.fecha),
                         ("cuánto me pagó [NOMBRE] hoy", "PE", "es-PE", "1.9.9", "ia", True, "total", ri._hoy_lima()))

    def test_guarda_tambien_lo_no_entendido(self):
        self.modelo = NO
        self.preguntar(guardar_pregunta=True)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.preguntar(guardar_pregunta=True)
        self.assertEqual([(f.entendido, f.intencion) for f in self.guardadas()], [(False, None)] * 2)

    def test_si_no_se_puede_guardar_igual_responde(self):
        with mock.patch.object(preguntas, "nueva", side_effect=RuntimeError("cuánto cayó")), \
                self.assertLogs("pagook", "WARNING") as logs:
            self.assertEqual(self.preguntar(guardar_pregunta=True), BUENA)
        self.assertNotIn("cayó", "\n".join(logs.output))

    def test_nombre_oculto_por_la_app(self):
        for del_modelo in ("[NOMBRE]", "NOMBRE"):
            self.modelo = {**BUENA, "persona": del_modelo}
            self.assertEqual(self.preguntar(texto="¿cuánto me pagó [NOMBRE]?")["persona"], "[NOMBRE]")
        self.assertEqual(self.preguntar(texto="¿cuánto me pagó?"), NO)

    def test_lote(self):
        hoy = ri._hoy_lima()
        ayer = hoy - timedelta(days=1)
        cuerpo, r = self.lote(
            {"texto": "¿Cuánto hice hoy?", "intencion": "total", "fecha": ayer.isoformat()},
            {"texto": "me pagó Rosa Quispe", "intencion": "inventada", "fecha": "2020-01-01"},
            {"texto": "algo raro", "entendido": False, "intencion": "total"}, {"texto": " "}, idioma="x' --")
        self.assertEqual((r.status_code, r.json()), (200, {"recibidas": 4, "guardadas": 3}))
        self.assertEqual([(f.texto, f.via, f.entendido, f.intencion, f.fecha, f.idioma) for f in self.guardadas()],
                         [("algo [NOMBRE]", "reglas", False, None, hoy, "es"),
                          ("cuánto hice hoy", "reglas", True, "total", ayer, "es"),
                          ("me pagó [NOMBRE]", "reglas", True, None, hoy, "es")])
        # Reenviar el mismo lote no duplica.
        r = self.c.post(self.LOTE, json=cuerpo, headers={"X-Device-Token": "tok-1"})
        self.assertEqual((r.json()["guardadas"], len(self.guardadas())), (0, 3))

    def test_lote_acepta_ranking(self):
        self.lote({"texto": "top 5 de clientes", "intencion": "ranking"})
        self.assertEqual([(f.texto, f.intencion) for f in self.guardadas()], [("top 5 de clientes", "ranking")])

    def test_lote_limites(self):
        self.assertEqual(self.c.post(self.LOTE, json={"preguntas": []}).status_code, 401)
        self.assertEqual(self.lote(*[{"texto": "hoy"}] * 101)[1].status_code, 422)
        for _ in range(5):
            self.assertEqual(self.lote(*[{"texto": "hoy"}] * 100)[1].status_code, 200)
        self.assertEqual(self.lote({"texto": "hoy"})[1].status_code, 429)
        self.assertEqual(self.lote({"texto": "hoy"}, token="tok-2")[1].status_code, 200)

    def test_el_contador_olvida_el_celular_al_dia_siguiente(self):
        ayer = ri._hoy_lima() - timedelta(days=1)
        self.db.add(ConsultaIA(fecha=ayer, dispositivo_id=self.disp[1].id))
        self.db.commit()
        self.preguntar()
        self.assertEqual({f.fecha: f.dispositivo_id for f in self.filas()},
                         {ayer: None, ri._hoy_lima(): self.disp[0].id})

    def test_la_purga_diaria_tambien_desvincula(self):
        from scripts.purgar_crudos import desvincular_consultas_ia
        self.db.add(ConsultaIA(fecha=ri._hoy_lima() - timedelta(days=1), dispositivo_id=self.disp[0].id))
        self.db.commit()
        self.assertEqual(desvincular_consultas_ia(self.db), 1)
        self.assertEqual(desvincular_consultas_ia(self.db), 0)


class AnonimizarTest(unittest.TestCase):
    def test_reemplaza_nombres_y_numeros(self):
        casos = {
            "¿Me pagó Rosa Quispe hoy?": "me pagó [NOMBRE] hoy",
            "me pagó hoy yuleisy": "me pagó hoy [NOMBRE]",              # nombre raro, en minúscula
            "JUAN PEREZ PAGO 20": "[NOMBRE] pago 20",
            "me pagó [nombre] Mamani": "me pagó [NOMBRE]",              # apellido que se le escapó a la app
            "cuánto mandó julio": "cuánto mandó [NOMBRE]",
            "pagos del 987 654 321": "pagos del [NUMERO]",
            "DNI 45678912": "dni [NUMERO]",
            "rosalinda@gmail.com me pagó": "[NOMBRE] me pagó",
        }
        for texto, esperado in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(anonimizar(texto), esperado)
        self.assertEqual(anonimizar("me pagó Plata hoy", "Plata"), "me pagó [NOMBRE] hoy")   # lo marcó la IA

    def test_conserva_lo_util(self):
        for texto in ("fue yape o plin", "después de las 2 de la tarde mellapearon", "cuánto llevo desde el almuerzo",
                      "quién me mandó plata ayer en la noche", "cuánto me cayó de mis hijos esta semana",
                      "quién me yapeó 15 lucas", "cuánto hice en julio", "me yapearon 8.50 a las 2:30"):
            with self.subTest(texto=texto):
                self.assertEqual(anonimizar(texto), texto)


class VocabularioTest(Base_):
    def test_paises(self):
        pe = self.c.get("/api/v1/app/vocabulario?pais=pe").json()
        self.assertEqual((pe["pais"], pe["completo"], [b["clave"] for b in pe["billeteras"]]),
                         ("PE", True, ["yape", "plin"]))
        self.assertTrue(all(pe["frases"][i] for i in ia.INTENCIONES))
        for pais in ("BO", "CO", "MX", "AR", "CL", "EC"):
            with self.subTest(pais=pais):
                d = self.c.get("/api/v1/app/vocabulario", params={"pais": pais}).json()
                self.assertEqual(set(d), set(pe))
                self.assertEqual(set(d["frases"]), set(ia.INTENCIONES))
                self.assertFalse(d["completo"])
                self.assertGreaterEqual(len(d["billeteras"]), 4)
        r = self.c.get("/api/v1/app/vocabulario?pais=XX")
        self.assertEqual((r.status_code, r.json()["detail"]["codigo"]), (404, "pais_no_disponible"))


    def test_preguntas_rapidas(self):
        for pais in vocabulario.PAISES:
            rapidas = self.c.get("/api/v1/app/vocabulario", params={"pais": pais}).json()["preguntas_rapidas"]
            self.assertGreaterEqual(len(rapidas), 5)
            self.assertEqual(len({r["texto"] for r in rapidas}), len(rapidas))
            for r in rapidas:
                with self.subTest(pais=pais, texto=r["texto"]):
                    q = r["consulta"]
                    self.assertEqual(set(q) - {"periodo"}, set(BUENA) - {"entendido", "desde", "hasta", "aclarar"})
                    self.assertIn(q["intencion"], ia.INTENCIONES)
                    self.assertIn(q["periodo"], vocabulario.PERIODOS)
                    self.assertIn(q["billetera"], ia.BILLETERAS if pais == "PE" else ("todas",))
                    self.assertEqual(q["limite"] is not None, q["intencion"] == "ranking")
                    self.assertEqual(q["monto"] is not None, q["intencion"] == "quienes_monto")
                    self.assertNotIn("[NOMBRE]", anonimizar(r["texto"]))


class AdminTest(Base_):
    def test_preguntas_por_pais(self):
        hoy = ri._hoy_lima()
        for texto, pais, ok, n in (("cuánto hice hoy", "PE", True, 3), ("fue yape o plin", "PE", False, 2),
                                   ("cuánto por nequi", "CO", False, 1)):
            self.db.add_all([PreguntaAnonima(texto=texto, pais=pais, idioma="es", via="reglas" if ok else "ia",
                                             entendido=ok, fecha=hoy) for _ in range(n)])
        self.db.commit()

        def pedir(**params):
            return self.c.get("/api/v1/admin/consultas-ia", params=params,
                              headers={"X-Admin-Token": TOKEN}).json()["preguntas"]

        p = pedir()
        self.assertEqual([(x["texto"], x["veces"]) for x in p["frecuentes"]],
                         [("cuánto hice hoy", 3), ("fue yape o plin", 2), ("cuánto por nequi", 1)])
        self.assertEqual([x["texto"] for x in p["no_entendidas"]], ["fue yape o plin", "cuánto por nequi"])
        self.assertEqual((p["paises"], p["reglas"], p["ia"]), (["CO", "PE"], 3, 3))
        co = pedir(pais="co")
        self.assertEqual([x["texto"] for x in co["frecuentes"]], ["cuánto por nequi"])
        self.assertEqual(co["paises"], ["CO", "PE"])

    def test_resumen_por_dia(self):
        hoy = ri._hoy_lima()
        for dias, disp, ok, ms in ((0, 0, True, 1000), (0, 0, False, 2000), (0, 1, True, 3000), (1, 0, True, 500),
                                   (40, 0, True, 1)):
            self.db.add(ConsultaIA(fecha=hoy - timedelta(days=dias), dispositivo_id=self.disp[disp].id,
                                   entendido=ok, milisegundos=ms))
        self.db.commit()
        d = self.c.get("/api/v1/admin/consultas-ia", headers={"X-Admin-Token": TOKEN}).json()
        self.assertEqual([(x["consultas"], x["porcentaje_entendido"], x["ms_promedio"])
                          for x in d["por_dia"]], [(3, 66.7, 2000), (1, 100.0, 500)])
        self.assertEqual((d["total"]["consultas"], d["total"]["porcentaje_entendido"]), (4, 75.0))
        self.assertAlmostEqual(d["total"]["costo_usd_aprox"], 4 * ri.USD_POR_CONSULTA, places=4)

    def probar(self):
        r = self.c.post("/api/v1/admin/consultas-ia/probar", headers={"X-Admin-Token": TOKEN})
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_probar_ia(self):
        fin = ri.datetime.now(ia.LIMA).replace(microsecond=0)
        self.modelo = {**BUENA, "billetera": "yape", "desde": fin.replace(hour=0, minute=0, second=0).isoformat(),
                       "hasta": fin.isoformat()}
        d = self.probar()
        self.assertEqual((d["ok"], d["detalle"], d["respuesta"]["intencion"]), (True, None, "total"))
        self.assertEqual(json.loads(self.pedidos[0]["messages"][0]["content"])["pregunta"], ia.PREGUNTA_PRUEBA)
        self.assertEqual((self.filas(), self.db.query(PreguntaAnonima).count()), ([], 0))      # no guarda nada

    def test_probar_ia_explica_el_error(self):
        for estado, texto in ((401, "rechazó la clave"), (403, "permiso"), (429, "límite"), (500, "error 500")):
            with self.subTest(estado=estado), self.assertLogs("pagook", "WARNING") as logs:
                self.estado_http = estado
                d = self.probar()
                self.assertFalse(d["ok"])
                self.assertIn(texto, d["detalle"])
                self.assertNotIn("eco", json.dumps(d) + "".join(logs.output))     # sin el mensaje del proveedor
        self.estado_http, self.modelo = 200, NO
        self.assertIn("no entendió", self.probar()["detalle"])
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertIn("Falta la variable", self.probar()["detalle"])
        self.demora = 0.4
        with mock.patch.object(ia, "TIEMPO_MAX_S", 0.1):
            self.assertIn("no respondió", self.probar()["detalle"])
        time.sleep(0.4)

    def test_solo_superadmin(self):
        self.assertEqual(self.c.post("/api/v1/admin/consultas-ia/probar").status_code, 401)
        self.assertEqual(self.c.post("/api/v1/admin/consultas-ia/probar",
                                     headers={"X-Device-Token": "tok-1"}).status_code, 401)
        self.assertEqual(self.pedidos, [])
        self.assertEqual(self.c.get("/api/v1/admin/consultas-ia").status_code, 401)
        self.assertEqual(self.c.get("/admin/consultas-ia").status_code, 401)
        self.c.post("/admin/acceso", data={"token": TOKEN, "destino": "/admin/consultas-ia"})
        r = self.c.get("/admin/consultas-ia")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("__", r.text.split("<script>")[0])
        self.assertNotIn(CLAVE, r.text)


class PrivacidadTest(unittest.TestCase):
    def test_la_politica_explica_microfono_e_ia(self):
        fuente = Path("docs/legal/privacidad.md").read_text(encoding="utf-8")
        for frase in ("El micrófono se usa solo para escuchar tu pregunta", "Ayudar a mejorar PagoOK", "no podemos saber quién hizo cada pregunta",
                      "Anthropic", "hasta 30 días", "No se envían tus pagos", "memoria RAM total"):
            self.assertIn(frase, fuente)


if __name__ == "__main__":
    unittest.main()
