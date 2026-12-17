-- ============================================================================
-- zWeb-22 — Respaldo con IA para «Pregúntale a PagoOK»: contador de consultas
-- Fecha: 2026-12-17
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Correrlo ANTES del push. Idempotente: se puede correr dos veces sin efecto.
--
-- Qué hace: crea la tabla consulta_ia (una fila por consulta enviada al modelo).
--   NO guarda la pregunta, las etiquetas ni la respuesta.
--
-- ¿El código depende de esto? SÍ: POST /api/v1/app/interpretar, la página
-- /admin/consultas-ia y la eliminación de cuentas usan esta tabla.
-- No toca datos existentes.
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS consulta_ia (
    id              SERIAL PRIMARY KEY,
    fecha           DATE NOT NULL,
    dispositivo_id  INTEGER NOT NULL REFERENCES dispositivo(id) ON DELETE CASCADE,
    entendido       BOOLEAN NOT NULL DEFAULT FALSE,
    milisegundos    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_consulta_ia_disp_fecha ON consulta_ia (dispositivo_id, fecha);
CREATE INDEX IF NOT EXISTS ix_consulta_ia_fecha ON consulta_ia (fecha);

COMMIT;

-- VERIFICACIÓN 1 (5 filas, todas is_nullable = NO:
--   id integer | fecha date | dispositivo_id integer | entendido boolean | milisegundos integer):
SELECT column_name, data_type, is_nullable, column_default
  FROM information_schema.columns
 WHERE table_name = 'consulta_ia'
 ORDER BY ordinal_position;

-- VERIFICACIÓN 2 (2 filas):
SELECT indexname FROM pg_indexes
 WHERE tablename = 'consulta_ia' AND indexname LIKE 'ix_consulta_ia%' ORDER BY indexname;

-- VERIFICACIÓN 3 (1 fila: FOREIGN KEY (dispositivo_id) REFERENCES dispositivo(id) ON DELETE CASCADE):
SELECT pg_get_constraintdef(oid) FROM pg_constraint
 WHERE conrelid = 'consulta_ia'::regclass AND contype = 'f';
