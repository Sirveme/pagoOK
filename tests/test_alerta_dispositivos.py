"""Regla pura del aviso de celular sin escuchar (zWeb-21) y el advisory lock.

Los casos con base de datos (un aviso por incidente, tope de 12 h,
exclusiones, interruptor, plantilla faltante) están en test_avisos_desconexion.

Ejecutar:  python -m unittest tests.test_alerta_dispositivos
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://dummy:dummy@localhost/dummy")

from app.services.alerta_dispositivos import (  # noqa: E402
    UMBRAL_AVISO, diagnosticar, hora_relativa, revisar_con_lock,
)

# 15-dic-2026 16:00 UTC = 11:00 en Lima.
AHORA = datetime(2026, 12, 15, 16, 0, 0, tzinfo=timezone.utc)


def _diag(hb=timedelta(minutes=2), listener=True, permiso=True, sin_escucha=None, creado=timedelta(days=30)):
    return diagnosticar(
        ultimo_heartbeat=(AHORA - hb) if hb is not None else None,
        creado_en=AHORA - creado, listener_conectado=listener, permiso_notificaciones=permiso,
        sin_escucha_desde=(AHORA - sin_escucha) if sin_escucha is not None else None, ahora=AHORA,
    )


class DiagnosticarTest(unittest.TestCase):
    def test_verde_si_reporta_hace_poco_y_escucha(self):
        d = _diag()
        self.assertIsNone(d.causa)
        self.assertTrue(d.verde)

    def test_amarillo_entre_20_y_45_min_no_es_verde_ni_causa(self):
        d = _diag(hb=timedelta(minutes=30))
        self.assertIsNone(d.causa)
        self.assertFalse(d.verde)

    def test_sin_heartbeat_mas_de_45_min(self):
        d = _diag(hb=timedelta(minutes=50))
        self.assertEqual(d.causa, "sin_heartbeat")
        self.assertEqual(d.desde, AHORA - timedelta(minutes=50))

    def test_justo_en_45_min_todavia_no(self):
        self.assertIsNone(_diag(hb=UMBRAL_AVISO).causa)

    def test_nunca_reporto_cuenta_desde_el_alta(self):
        d = _diag(hb=None, creado=timedelta(hours=2))
        self.assertEqual(d.causa, "sin_heartbeat")
        self.assertEqual(d.desde, AHORA - timedelta(hours=2))

    def test_lector_desconectado_cuenta_desde_sin_escucha_desde(self):
        d = _diag(listener=False, sin_escucha=timedelta(minutes=50))
        self.assertEqual(d.causa, "lector_desconectado")
        self.assertEqual(d.desde, AHORA - timedelta(minutes=50))
        self.assertFalse(d.verde)

    def test_permiso_denegado_gana_sobre_el_lector(self):
        d = _diag(listener=False, permiso=False, sin_escucha=timedelta(hours=1))
        self.assertEqual(d.causa, "sin_permiso")

    def test_inactivo_mas_de_7_dias(self):
        self.assertTrue(_diag(hb=timedelta(days=8)).inactivo)
        self.assertFalse(_diag(hb=timedelta(days=6)).inactivo)


class HoraRelativaTest(unittest.TestCase):
    def test_hoy_ayer_y_fecha(self):
        self.assertEqual(hora_relativa(datetime(2026, 12, 15, 15, 20, tzinfo=timezone.utc), AHORA), "hoy 10:20")
        self.assertEqual(hora_relativa(datetime(2026, 12, 14, 23, 5, tzinfo=timezone.utc), AHORA), "ayer 18:05")
        self.assertEqual(hora_relativa(datetime(2026, 12, 12, 14, 30, tzinfo=timezone.utc), AHORA), "12/12 09:30")

    def test_medianoche_de_lima_no_de_utc(self):
        # 15-dic 03:00 UTC = 14-dic 22:00 en Lima -> "ayer".
        self.assertEqual(hora_relativa(datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc), AHORA), "ayer 22:00")

    def test_naive_se_toma_como_utc(self):
        self.assertEqual(hora_relativa(datetime(2026, 12, 15, 15, 20), AHORA), "hoy 10:20")


# --- Fakes mínimos para probar el advisory lock sin PostgreSQL ---
class _FakeResult:
    def __init__(self, val):
        self._val = val

    def scalar(self):
        return self._val


class _FakeQuery:
    def join(self, *a, **k):
        return self

    outerjoin = join
    filter = join

    def all(self):
        return []


class _FakeDB:
    def __init__(self, lock_val):
        self.lock_val = lock_val
        self.commits = 0

    def execute(self, *a, **k):
        return _FakeResult(self.lock_val)       # resultado de pg_try_advisory_xact_lock

    def query(self, *_):
        return _FakeQuery()

    def commit(self):
        self.commits += 1


class AdvisoryLockTest(unittest.TestCase):
    """Con varios workers, solo el que toma el lock revisa; el otro lo salta."""

    def _no_enviar(self, *a, **k):
        raise AssertionError("no debería enviarse nada")

    def test_no_revisa_si_otro_worker_tiene_el_lock(self):
        db = _FakeDB(lock_val=False)
        out = revisar_con_lock(db, ahora=AHORA, enviar=self._no_enviar)
        self.assertEqual(out["lider"], False)
        self.assertEqual(db.commits, 0)

    def test_revisa_si_es_el_lider(self):
        db = _FakeDB(lock_val=True)
        out = revisar_con_lock(db, ahora=AHORA, enviar=self._no_enviar)
        self.assertEqual(out["lider"], True)
        self.assertEqual(out["enviados"], 0)
        self.assertEqual(db.commits, 1)


if __name__ == "__main__":
    unittest.main()
