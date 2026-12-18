-- ============================================================================
-- RAM total del celular (campo ram_total_mb del heartbeat)
-- Fecha: 2026-12-18
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Correrlo ANTES del push. Idempotente: se puede correr dos veces sin efecto.
--
-- Qué hace: agrega dispositivo.ram_total_mb (MB que informa Android). Queda NULL
--   hasta que la app envíe el campo. Se ve en /admin/testers-metricas.
--
-- ¿El código depende de esto? SÍ. El modelo del ORM mapea la columna: sin este
-- SQL fallan el heartbeat, la captura de pagos y los paneles.
-- No cambia datos existentes.
-- ============================================================================

BEGIN;

ALTER TABLE dispositivo ADD COLUMN IF NOT EXISTS ram_total_mb INTEGER;

COMMIT;

-- VERIFICACIÓN (1 fila: ram_total_mb | integer | YES):
SELECT column_name, data_type, is_nullable
  FROM information_schema.columns
 WHERE table_name = 'dispositivo' AND column_name = 'ram_total_mb';
