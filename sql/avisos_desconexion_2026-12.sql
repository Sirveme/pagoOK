-- ============================================================================
-- zWeb-21 — Aviso por WhatsApp cuando un celular deja de escuchar pagos
--           + tipo de cuenta «Cortesía»
-- Fecha: 2026-12-15
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Correrlo ANTES del push. Idempotente: se puede correr dos veces sin efecto.
--
-- Qué hace:
--   1. dispositivo.sin_escucha_desde: desde cuándo el celular reporta el lector
--      de notificaciones desconectado o el permiso denegado (lo fija el heartbeat).
--   2. empresa.avisar_desconexion: interruptor del panel «Avisarme por WhatsApp
--      si mi celular deja de escuchar pagos». TRUE por defecto (también para
--      las empresas que ya existen).
--   3. Tabla aviso_desconexion: registro de cada aviso (dispositivo, causa, hora
--      de envío, id del mensaje de Meta, resultado). Se ve en /admin/avisos.
--   4. El CHECK de empresa.estado_cuenta acepta 'cortesia'.
--
-- ¿El código depende de esto? SÍ. El modelo del ORM mapea las dos columnas
-- nuevas: sin este SQL, el panel, el heartbeat y los paneles de admin fallan.
-- No cambia datos existentes (salvo dejar avisar_desconexion = TRUE).
-- ============================================================================

BEGIN;

-- 1) Inicio del incidente «no escucha» por dispositivo.
ALTER TABLE dispositivo ADD COLUMN IF NOT EXISTS sin_escucha_desde TIMESTAMPTZ;

-- 2) Interruptor del dueño, activado por defecto.
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS avisar_desconexion BOOLEAN NOT NULL DEFAULT TRUE;

-- 3) Registro de avisos.
CREATE TABLE IF NOT EXISTS aviso_desconexion (
    id              SERIAL PRIMARY KEY,
    dispositivo_id  INTEGER NOT NULL REFERENCES dispositivo(id) ON DELETE CASCADE,
    empresa_id      INTEGER NOT NULL REFERENCES empresa(id) ON DELETE CASCADE,
    causa           VARCHAR(30) NOT NULL,
    desde           TIMESTAMPTZ,
    enviado_en      TIMESTAMPTZ NOT NULL DEFAULT now(),
    destino         VARCHAR(20),
    wa_message_id   VARCHAR(120),
    resultado       VARCHAR(20) NOT NULL,
    detalle         VARCHAR(300)
);
CREATE INDEX IF NOT EXISTS ix_aviso_desconexion_disp_enviado
    ON aviso_desconexion (dispositivo_id, enviado_en DESC);
CREATE INDEX IF NOT EXISTS ix_aviso_desconexion_enviado
    ON aviso_desconexion (enviado_en DESC);

-- 4) estado_cuenta acepta 'cortesia' (se rehace el CHECK con el valor nuevo).
ALTER TABLE empresa DROP CONSTRAINT IF EXISTS ck_empresa_estado_cuenta;
ALTER TABLE empresa ADD CONSTRAINT ck_empresa_estado_cuenta
    CHECK (estado_cuenta IN ('prueba', 'activa', 'vencida', 'suspendida', 'cortesia'));

COMMIT;

-- VERIFICACIÓN 1 (1 fila: sin_escucha_desde | timestamp with time zone | YES):
SELECT column_name, data_type, is_nullable
  FROM information_schema.columns
 WHERE table_name = 'dispositivo' AND column_name = 'sin_escucha_desde';

-- VERIFICACIÓN 2 (1 fila: avisar_desconexion | boolean | NO | true):
SELECT column_name, data_type, is_nullable, column_default
  FROM information_schema.columns
 WHERE table_name = 'empresa' AND column_name = 'avisar_desconexion';

-- VERIFICACIÓN 3 (todas las empresas quedan con avisos activados):
SELECT avisar_desconexion, count(*) FROM empresa GROUP BY avisar_desconexion;

-- VERIFICACIÓN 4 (10 columnas de aviso_desconexion):
SELECT column_name, data_type, is_nullable
  FROM information_schema.columns
 WHERE table_name = 'aviso_desconexion'
 ORDER BY ordinal_position;

-- VERIFICACIÓN 5 (2 índices):
SELECT indexname FROM pg_indexes WHERE tablename = 'aviso_desconexion' AND indexname LIKE 'ix_aviso%';

-- VERIFICACIÓN 6 (el CHECK incluye 'cortesia'):
SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_empresa_estado_cuenta';
