-- ============================================================================
-- Empresas archivadas e internas
-- Fecha: 2026-12-21
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Va ANTES del push. Idempotente: correrlo dos veces no cambia nada más, y no
-- deshace lo que cambies después en /admin/cuentas (archivar, recuperar, interna).
--
-- Se puede correr aunque el push espere: el código publicado ignora estas columnas.
--
-- Qué hace:
--   1. empresa.archivada_en: archivar NO borra nada. La empresa archivada no
--      permite entrar, sus celulares y claves API no sirven, y no sale en
--      estadísticas, ventas, prueba social ni /testers. «Recuperar» la deja igual.
--      Se archivan: CCPL, Multiservicios Shevalche, Pollería Bolognesi,
--      AyF Conting y Oficinas & Depas (ninguna tiene personas, pagos ni claves).
--   2. empresa.es_interna: empresas de PagoOK para pruebas; fuera de
--      estadísticas, ventas, prueba social y /testers.
--      Se marcan: Software a Medida (duilio) y PagoOK Demo (demo-revision).
--
-- ¿El código nuevo depende de esto? SÍ: sin este SQL fallan el panel, la app y la API.
-- ============================================================================

BEGIN;

-- Las marcas se ponen solo la PRIMERA vez (cuando la columna no existe): así,
-- correrlo de nuevo no deshace un cambio hecho en /admin/cuentas.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'empresa'
                      AND column_name = 'archivada_en') THEN
        ALTER TABLE empresa ADD COLUMN archivada_en TIMESTAMPTZ;
        UPDATE empresa SET archivada_en = now()
         WHERE (slug, id_fiscal) IN (('ccpl', '20103830991'),
                                     ('20615643735', '20615643735'),   -- Multiservicios Shevalche
                                     ('10462121496', '10462121496'),   -- Pollería Bolognesi
                                     ('ayf', '20602620221'),           -- AyF Conting
                                     ('selvaviva', '20600488121'));    -- Oficinas & Depas
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'empresa'
                      AND column_name = 'es_interna') THEN
        ALTER TABLE empresa ADD COLUMN es_interna BOOLEAN NOT NULL DEFAULT FALSE;
        UPDATE empresa SET es_interna = TRUE
         WHERE (slug = 'duilio' AND id_fiscal = '10053937760') OR slug = 'demo-revision';
    END IF;
END $$;

COMMIT;

-- ============================================================================
-- VERIFICACIÓN (una sola tabla; TODAS las filas deben decir «ok»)
-- ============================================================================
SELECT c.columna AS que,
       CASE WHEN i.column_name IS NULL THEN 'FALTA'
            WHEN i.data_type <> c.tipo THEN 'TIPO DISTINTO: ' || i.data_type
            ELSE 'ok' END AS estado
  FROM (VALUES ('archivada_en', 'timestamp with time zone'),
               ('es_interna', 'boolean')) AS c(columna, tipo)
  LEFT JOIN information_schema.columns i
         ON i.table_schema = current_schema() AND i.table_name = 'empresa' AND i.column_name = c.columna
UNION ALL
SELECT 'archivadas: ' || coalesce(string_agg(slug, ', ' ORDER BY slug), '—'),
       CASE WHEN count(*) FILTER (WHERE slug IN ('ccpl', '20615643735', '10462121496', 'ayf', 'selvaviva')) = 5
            THEN 'ok' ELSE 'REVISAR: faltan de las 5 (normal si recuperaste alguna)' END
  FROM empresa WHERE archivada_en IS NOT NULL
UNION ALL
SELECT 'internas: ' || coalesce(string_agg(slug, ', ' ORDER BY slug), '—'),
       CASE WHEN count(*) FILTER (WHERE slug IN ('duilio', 'demo-revision')) = 2
            THEN 'ok' ELSE 'REVISAR: faltan duilio o demo-revision (normal si lo cambiaste)' END
  FROM empresa WHERE es_interna
UNION ALL
SELECT 'ninguna archivada tiene personas que entren',
       CASE WHEN count(*) = 0 THEN 'ok' ELSE 'REVISAR: ' || count(*) || ' personas activas' END
  FROM membresia m JOIN empresa e ON e.id = m.empresa_id
 WHERE m.activo AND e.archivada_en IS NOT NULL;
