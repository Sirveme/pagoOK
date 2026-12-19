-- ============================================================================
-- zWeb-23 — Avisos por WhatsApp solo con aceptación, nombre del celular y
--           celulares reemplazados
-- Fecha: 2026-12-19
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Va ANTES del push. Idempotente: correrlo dos veces no borra ninguna
-- aceptación ya registrada.
--
-- Se puede correr HOY, aunque el push espere: el código publicado sigue
-- funcionando con estas columnas y respeta empresa.avisar_desconexion, así que
-- el punto 2 detiene de inmediato los avisos a quienes no los aceptaron.
--
-- Qué hace:
--   1. empresa.avisos_wa_*: cuándo aceptó (UTC), a qué número se envía, desde
--      dónde aceptó, cuándo se dio de baja y cuándo respondió «Ahora no».
--   2. empresa.avisar_desconexion: FALSE por defecto, y FALSE para toda empresa
--      sin aceptación registrada (hoy, todas).
--   3. dispositivo.alias: nombre que pone el dueño (máximo 30 caracteres).
--   4. dispositivo.reemplazado_por / reemplazado_en: el registro viejo de un
--      teléfono que se volvió a vincular.
--
-- ¿El código nuevo depende de esto? SÍ: sin este SQL fallan el panel, el
-- heartbeat y los paneles de admin.
-- ============================================================================

BEGIN;

-- 1) Aceptación de los avisos por WhatsApp.
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS avisos_wa_aceptado_en TIMESTAMPTZ;
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS avisos_wa_numero      VARCHAR(20);
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS avisos_wa_origen      VARCHAR(20);
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS avisos_wa_baja_en     TIMESTAMPTZ;
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS avisos_wa_ahora_no_en TIMESTAMPTZ;

-- 2) Desactivados por defecto; nadie queda activado sin haber aceptado.
ALTER TABLE empresa ALTER COLUMN avisar_desconexion SET DEFAULT FALSE;
UPDATE empresa SET avisar_desconexion = FALSE
 WHERE avisos_wa_aceptado_en IS NULL AND avisar_desconexion;

-- 3) Nombre que el dueño le pone al celular.
ALTER TABLE dispositivo ADD COLUMN IF NOT EXISTS alias VARCHAR(30);

-- 4) Celulares reemplazados.
ALTER TABLE dispositivo ADD COLUMN IF NOT EXISTS reemplazado_por INTEGER
    REFERENCES dispositivo(id) ON DELETE SET NULL;
ALTER TABLE dispositivo ADD COLUMN IF NOT EXISTS reemplazado_en TIMESTAMPTZ;

COMMIT;

-- ============================================================================
-- VERIFICACIÓN (una sola tabla; las 11 filas deben decir «ok»)
-- ============================================================================
SELECT c.tabla, c.columna,
       CASE WHEN i.column_name IS NULL THEN 'FALTA'
            WHEN i.data_type <> c.tipo THEN 'TIPO DISTINTO: ' || i.data_type
            WHEN c.largo IS NOT NULL AND i.character_maximum_length <> c.largo
                 THEN 'LARGO DISTINTO: ' || i.character_maximum_length
            ELSE 'ok' END AS estado
  FROM (VALUES ('empresa', 'avisos_wa_aceptado_en', 'timestamp with time zone', NULL::int),
               ('empresa', 'avisos_wa_numero', 'character varying', 20),
               ('empresa', 'avisos_wa_origen', 'character varying', 20),
               ('empresa', 'avisos_wa_baja_en', 'timestamp with time zone', NULL),
               ('empresa', 'avisos_wa_ahora_no_en', 'timestamp with time zone', NULL),
               ('dispositivo', 'alias', 'character varying', 30),
               ('dispositivo', 'reemplazado_por', 'integer', NULL),
               ('dispositivo', 'reemplazado_en', 'timestamp with time zone', NULL)
       ) AS c(tabla, columna, tipo, largo)
  LEFT JOIN information_schema.columns i
         ON i.table_schema = current_schema() AND i.table_name = c.tabla AND i.column_name = c.columna
UNION ALL
SELECT 'empresa', 'avisar_desconexion: FALSE por defecto',
       CASE WHEN (SELECT column_default FROM information_schema.columns
                   WHERE table_schema = current_schema() AND table_name = 'empresa'
                     AND column_name = 'avisar_desconexion') = 'false' THEN 'ok' ELSE 'REVISAR' END
UNION ALL
SELECT 'empresa', 'activadas sin aceptación: 0',
       CASE WHEN count(*) = 0 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM empresa WHERE avisar_desconexion AND avisos_wa_aceptado_en IS NULL
UNION ALL
SELECT 'dispositivo', 'llave foránea reemplazado_por',
       CASE WHEN count(*) = 1 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM pg_constraint
 WHERE contype = 'f' AND conrelid = 'dispositivo'::regclass AND confrelid = 'dispositivo'::regclass;
