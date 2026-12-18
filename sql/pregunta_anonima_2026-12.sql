-- ============================================================================
-- zWeb-22 (parte 2) — Preguntas anonimizadas de «Pregúntale a PagoOK»
-- Fecha: 2026-12-17
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Correrlo ANTES del push y DESPUÉS de sql/consulta_ia_2026-12.sql.
-- Idempotente: se puede correr dos veces sin efecto.
--
-- Qué hace:
--   1. Crea pregunta_anonima: texto sin nombres, país, idioma, versión de la app,
--      vía, entendido, intención y fecha. Sin dispositivo, empresa ni hora.
--   2. consulta_ia.dispositivo_id acepta NULL: el contador del tope diario olvida
--      el celular al día siguiente. Así no se puede cruzar con las preguntas.
--
-- ¿El código depende de esto? SÍ (interpretar, /api/v1/app/preguntas,
-- /admin/consultas-ia y la purga diaria). Este SQL no borra datos.
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS pregunta_anonima (
    id           UUID PRIMARY KEY,
    texto        VARCHAR(400) NOT NULL,
    pais         VARCHAR(3) NOT NULL,
    idioma       VARCHAR(10) NOT NULL,
    app_version  VARCHAR(30),
    via          VARCHAR(10) NOT NULL CONSTRAINT ck_pregunta_anonima_via CHECK (via IN ('reglas', 'ia')),
    entendido    BOOLEAN NOT NULL,
    intencion    VARCHAR(20),
    fecha        DATE NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_pregunta_anonima_fecha_pais ON pregunta_anonima (fecha, pais);

ALTER TABLE consulta_ia ALTER COLUMN dispositivo_id DROP NOT NULL;

COMMIT;

-- VERIFICACIÓN 1 (9 filas; is_nullable = YES solo en app_version e intencion):
SELECT column_name, data_type, character_maximum_length, is_nullable
  FROM information_schema.columns
 WHERE table_name = 'pregunta_anonima'
 ORDER BY ordinal_position;

-- VERIFICACIÓN 2 (1 fila: CHECK con 'reglas' e 'ia'):
SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_pregunta_anonima_via';

-- VERIFICACIÓN 3 (1 fila: ix_pregunta_anonima_fecha_pais):
SELECT indexname FROM pg_indexes WHERE tablename = 'pregunta_anonima' AND indexname LIKE 'ix_%';

-- VERIFICACIÓN 4 (1 fila: dispositivo_id | YES):
SELECT column_name, is_nullable FROM information_schema.columns
 WHERE table_name = 'consulta_ia' AND column_name = 'dispositivo_id';
