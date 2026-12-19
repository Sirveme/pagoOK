-- ============================================================================
-- zWeb-23 — Planes de PagoOK, órdenes de pago y comprobantes
-- Fecha: 2026-12-19
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Va ANTES del push. Idempotente: correrlo dos veces no cambia los precios que
-- hayas editado ni toca órdenes o reclamos ya registrados.
--
-- Se puede correr aunque el push espere: el código publicado ignora estas
-- columnas y tablas.
--
-- Qué hace:
--   1. plan_pagook: precios y días (se cambian aquí, sin desplegar).
--   2. empresa.plan_codigo / plan_hasta: plan vigente. plan_hasta vacío en una
--      cuenta "activa" = activada a mano, sin vencimiento (como hoy).
--   3. pago_detectado.reclamo_producto / reclamo_orden: quién usó el pago y para
--      qué orden. Un pago se reclama UNA sola vez, sea del Club, de alerta.pe,
--      de Facturalo o de PagoOK. Se rellena con los reclamos que ya existen.
--      pago_detectado.codigo_seguridad: los 3 dígitos del aviso de Yape.
--   4. orden_pago: cada compra, con el precio cobrado y su comprobante.
--
-- Índices para /admin/dispositivos/estado: ninguno. Sus 3 consultas tardan
-- 0,2 ms en total en la base; no hace falta.
--
-- ¿El código nuevo depende de esto? SÍ: sin este SQL fallan el panel, el
-- heartbeat y la captura de pagos.
--
-- PARA CAMBIAR UN PRECIO más adelante (no afecta a las órdenes ya creadas):
--   UPDATE plan_pagook SET precio = 6.00, actualizado_en = now() WHERE codigo = 'ok';
-- ============================================================================

BEGIN;

-- 1) Planes.
CREATE TABLE IF NOT EXISTS plan_pagook (
    codigo         VARCHAR(20)   PRIMARY KEY,
    nombre         VARCHAR(40)   NOT NULL,
    precio         NUMERIC(8, 2) NOT NULL CHECK (precio > 0),
    dias           INTEGER       NOT NULL CHECK (dias > 0),
    orden          INTEGER       NOT NULL DEFAULT 0,
    activo         BOOLEAN       NOT NULL DEFAULT TRUE,
    -- FALSE = el cliente puede decir «No, gracias» al comprobante (solo Flash).
    exige_comprobante BOOLEAN    NOT NULL DEFAULT TRUE,
    actualizado_en TIMESTAMPTZ   NOT NULL DEFAULT now()
);
INSERT INTO plan_pagook (codigo, nombre, precio, dias, orden, exige_comprobante) VALUES
    ('flash', 'Flash',  2.00,   7, 1, FALSE),
    ('ok',    'OK',     5.00,  30, 2, TRUE),
    ('sabio', 'Sabio', 50.00, 365, 3, TRUE)
ON CONFLICT (codigo) DO NOTHING;

-- 2) Plan vigente de la empresa.
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS plan_codigo VARCHAR(20);
ALTER TABLE empresa ADD COLUMN IF NOT EXISTS plan_hasta  TIMESTAMPTZ;

-- 3) Reclamo único del pago y código de seguridad de Yape.
ALTER TABLE pago_detectado ADD COLUMN IF NOT EXISTS reclamo_producto VARCHAR(150);
ALTER TABLE pago_detectado ADD COLUMN IF NOT EXISTS reclamo_orden    VARCHAR(150);
ALTER TABLE pago_detectado ADD COLUMN IF NOT EXISTS codigo_seguridad VARCHAR(3);

UPDATE pago_detectado p
   SET reclamo_producto = u.sistema_que_uso, reclamo_orden = u.referencia_externa
  FROM pago_uso u
 WHERE u.pago_id = p.id AND p.reclamo_producto IS NULL;
UPDATE pago_detectado p
   SET reclamo_producto = c.nombre
  FROM cuenta_api c
 WHERE c.id = p.reclamado_por AND p.reclamo_producto IS NULL;

-- 4) Órdenes de pago.
CREATE TABLE IF NOT EXISTS orden_pago (
    id                 SERIAL        PRIMARY KEY,
    codigo             VARCHAR(12)   NOT NULL UNIQUE,          -- PK-4821
    -- Si la empresa se elimina, la orden queda sin empresa ni datos personales
    -- (el comprobante emitido se conserva por ley).
    empresa_id         INTEGER       REFERENCES empresa(id) ON DELETE SET NULL,
    usuario_id         INTEGER       REFERENCES usuario(id) ON DELETE SET NULL,
    plan_codigo        VARCHAR(20)   NOT NULL,
    plan_nombre        VARCHAR(40)   NOT NULL,
    precio             NUMERIC(8, 2) NOT NULL CHECK (precio > 0),   -- el cobrado; no se recalcula
    dias               INTEGER       NOT NULL CHECK (dias > 0),
    estado             VARCHAR(15)   NOT NULL DEFAULT 'esperando'
                       CHECK (estado IN ('esperando', 'por_confirmar', 'pagada', 'vencida', 'rechazada', 'cancelada')),
    titular            VARCHAR(120),                           -- titular del Yape o Plin que paga
    codigo_seguridad   VARCHAR(3),
    intentos_codigo    INTEGER       NOT NULL DEFAULT 0,
    creada_en          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    busqueda_desde     TIMESTAMPTZ   NOT NULL DEFAULT now(),   -- inicio de los 10 minutos de búsqueda
    vence_en           TIMESTAMPTZ   NOT NULL,
    revision_pedida_en TIMESTAMPTZ,                            -- «Ya pagué, revisen mi pago»
    motivo             VARCHAR(300),                           -- por qué está por confirmar o rechazada
    pago_id            INTEGER       UNIQUE REFERENCES pago_detectado(id) ON DELETE SET NULL,
    pagada_en          TIMESTAMPTZ,
    validada_por       VARCHAR(20),                            -- codigo | nombre | admin
    plan_hasta         TIMESTAMPTZ,                            -- hasta cuándo quedó activo
    -- Comprobante
    cpe_tipo           VARCHAR(10)   NOT NULL CHECK (cpe_tipo IN ('boleta', 'factura', 'ninguno')),
    cpe_doc            VARCHAR(11),
    cpe_nombre         VARCHAR(200),
    cpe_direccion      VARCHAR(200),
    cpe_estado         VARCHAR(12)   NOT NULL DEFAULT 'no_aplica'
                       CHECK (cpe_estado IN ('no_aplica', 'pendiente', 'emitiendo', 'emitido')),
    cpe_intentos       INTEGER       NOT NULL DEFAULT 0,
    cpe_proximo_en     TIMESTAMPTZ,
    cpe_tomado_en      TIMESTAMPTZ,
    cpe_id             VARCHAR(64),                            -- id en Facturalo
    cpe_numero         VARCHAR(30),                            -- B001-00000123
    cpe_error          VARCHAR(300),
    cpe_emitido_en     TIMESTAMPTZ,
    cpe_sunat          VARCHAR(40),                            -- respuesta de SUNAT
    cpe_revisado_en    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_orden_pago_empresa ON orden_pago (empresa_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_orden_pago_estado  ON orden_pago (estado, cpe_estado);

COMMIT;

-- ============================================================================
-- VERIFICACIÓN (una sola tabla; TODAS las filas deben decir «ok»)
-- ============================================================================
SELECT c.tabla || '.' || c.columna AS que,
       CASE WHEN i.column_name IS NULL THEN 'FALTA'
            WHEN i.data_type <> c.tipo THEN 'TIPO DISTINTO: ' || i.data_type
            ELSE 'ok' END AS estado
  FROM (VALUES ('empresa', 'plan_codigo', 'character varying'),
               ('empresa', 'plan_hasta', 'timestamp with time zone'),
               ('pago_detectado', 'reclamo_producto', 'character varying'),
               ('pago_detectado', 'reclamo_orden', 'character varying'),
               ('pago_detectado', 'codigo_seguridad', 'character varying'),
               ('plan_pagook', 'precio', 'numeric'),
               ('plan_pagook', 'dias', 'integer'),
               ('plan_pagook', 'exige_comprobante', 'boolean')
       ) AS c(tabla, columna, tipo)
  LEFT JOIN information_schema.columns i
         ON i.table_schema = current_schema() AND i.table_name = c.tabla AND i.column_name = c.columna
UNION ALL
SELECT 'orden_pago: 35 columnas',
       CASE WHEN count(*) = 35 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'orden_pago'
UNION ALL
SELECT 'orden_pago: código y pago no se repiten (2 UNIQUE)',
       CASE WHEN count(*) = 2 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM pg_constraint WHERE contype = 'u' AND conrelid = 'orden_pago'::regclass
UNION ALL
SELECT 'planes activos: ' || coalesce(string_agg(nombre || ' S/ ' || precio || ' · ' || dias || ' días', ', ' ORDER BY orden), '—'),
       CASE WHEN count(*) >= 3 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM plan_pagook WHERE activo
UNION ALL
SELECT 'pagos ya usados sin marca de reclamo: 0',
       CASE WHEN count(*) = 0 THEN 'ok' ELSE 'REVISAR: ' || count(*) END
  FROM pago_detectado p
 WHERE p.reclamo_producto IS NULL
   AND (p.reclamado_por IS NOT NULL OR EXISTS (SELECT 1 FROM pago_uso u WHERE u.pago_id = p.id))
UNION ALL
SELECT 'empresas con vencimiento de plan puesto por este SQL: 0',
       CASE WHEN count(*) = 0 THEN 'ok' ELSE 'ya hay planes pagados: ' || count(*) || ' (normal si lo corres otra vez)' END
  FROM empresa WHERE plan_hasta IS NOT NULL;
