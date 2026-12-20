-- ============================================================================
-- Panel simple, cobro por contrato y promociones
-- Fecha: 2026-12-20
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Va ANTES del push. Idempotente: correrlo dos veces no cambia nada más, y no
-- deshace lo que cambies después en /admin/cuentas o en el panel.
--
-- Se puede correr aunque el push espere: el código publicado ignora estas
-- columnas y tablas.
--
-- Qué hace:
--   1. empresa.cobro_contrato: proyectos a medida que se cobran por su propio
--      proyecto. No ven Pagar ni «Mi plan» y nunca vencen por plan. Se cambia
--      en /admin/cuentas. Aquí se activa en MITA.
--   2. empresa.vuelve_sin_vencimiento: lo pone el sistema cuando una cuenta SIN
--      vencimiento compra días. Al acabarse, vuelve a «sin vencimiento».
--   3. empresa.panel_avanzado: muestra Clave API, Correo del banco y «Marcar
--      usado». Se activa en MITA y PERU SISTEMAS.
--   4. promocion: el aviso de la tarjeta «Mi plan» (/admin/promociones).
--
-- ¿El código nuevo depende de esto? SÍ: sin este SQL fallan el panel, el
-- heartbeat y la captura de pagos.
-- ============================================================================

BEGIN;

-- MITA y PERU SISTEMAS se activan solo la PRIMERA vez (cuando la columna no
-- existe): así, correrlo de nuevo no deshace un cambio hecho en el panel.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'empresa'
                      AND column_name = 'cobro_contrato') THEN
        ALTER TABLE empresa ADD COLUMN cobro_contrato BOOLEAN NOT NULL DEFAULT FALSE;
        UPDATE empresa SET cobro_contrato = TRUE WHERE slug = 'mita' AND id_fiscal = '20616219686';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'empresa'
                      AND column_name = 'panel_avanzado') THEN
        ALTER TABLE empresa ADD COLUMN panel_avanzado BOOLEAN NOT NULL DEFAULT FALSE;
        UPDATE empresa SET panel_avanzado = TRUE
         WHERE (slug = 'mita' AND id_fiscal = '20616219686') OR slug = 'perusistemas';
    END IF;
END $$;

ALTER TABLE empresa ADD COLUMN IF NOT EXISTS vuelve_sin_vencimiento BOOLEAN NOT NULL DEFAULT FALSE;

-- Promociones de la tarjeta «Mi plan». La imagen va en la base: Railway borra
-- los archivos subidos en cada despliegue.
CREATE TABLE IF NOT EXISTS promocion (
    id          SERIAL       PRIMARY KEY,
    texto       VARCHAR(160),
    imagen      BYTEA,
    imagen_tipo VARCHAR(20),
    inicio      DATE         NOT NULL,                       -- días de Lima, ambos incluidos
    fin         DATE         NOT NULL,
    activa      BOOLEAN      NOT NULL DEFAULT TRUE,
    creada_en   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_promocion_fechas CHECK (fin >= inicio),
    CONSTRAINT ck_promocion_contenido CHECK (texto IS NOT NULL OR imagen IS NOT NULL),
    CONSTRAINT ck_promocion_imagen CHECK (imagen IS NULL OR (octet_length(imagen) <= 153600 AND imagen_tipo IS NOT NULL))
);

COMMIT;

-- ============================================================================
-- VERIFICACIÓN (una sola tabla; TODAS las filas deben decir «ok»)
-- ============================================================================
SELECT c.tabla || '.' || c.columna AS que,
       CASE WHEN i.column_name IS NULL THEN 'FALTA'
            WHEN i.data_type <> c.tipo THEN 'TIPO DISTINTO: ' || i.data_type
            ELSE 'ok' END AS estado
  FROM (VALUES ('empresa', 'cobro_contrato', 'boolean'),
               ('empresa', 'panel_avanzado', 'boolean'),
               ('empresa', 'vuelve_sin_vencimiento', 'boolean'),
               ('promocion', 'texto', 'character varying'),
               ('promocion', 'imagen', 'bytea'),
               ('promocion', 'imagen_tipo', 'character varying'),
               ('promocion', 'inicio', 'date'),
               ('promocion', 'fin', 'date'),
               ('promocion', 'activa', 'boolean'),
               ('promocion', 'creada_en', 'timestamp with time zone')
       ) AS c(tabla, columna, tipo)
  LEFT JOIN information_schema.columns i
         ON i.table_schema = current_schema() AND i.table_name = c.tabla AND i.column_name = c.columna
UNION ALL
SELECT 'promocion: 3 reglas (fechas, contenido, imagen de 150 KB)',
       CASE WHEN count(*) = 3 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM pg_constraint WHERE contype = 'c' AND conrelid = 'promocion'::regclass AND conname LIKE 'ck_promocion%'
UNION ALL
SELECT 'cobro por contrato: ' || coalesce(string_agg(slug, ', ' ORDER BY slug), '—'),
       CASE WHEN bool_or(slug = 'mita') THEN 'ok' ELSE 'REVISAR: falta mita (normal si la quitaste en /admin/cuentas)' END
  FROM empresa WHERE cobro_contrato
UNION ALL
SELECT 'panel avanzado: ' || coalesce(string_agg(slug, ', ' ORDER BY slug), '—'),
       CASE WHEN count(*) FILTER (WHERE slug IN ('mita', 'perusistemas')) = 2 THEN 'ok'
            ELSE 'REVISAR: faltan mita o perusistemas (normal si lo apagaste)' END
  FROM empresa WHERE panel_avanzado;
