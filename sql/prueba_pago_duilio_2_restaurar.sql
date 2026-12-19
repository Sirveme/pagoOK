-- ============================================================================
-- zWeb-23 — PROBAR EL PAGO (2 de 2): devuelve la empresa 5 a su estado
-- Fecha: 2026-12-19
--
-- Empresa 5, slug «duilio». Estado que tenía el 2026-12-19, leído en producción:
-- activa, sin fechas de prueba, sin ampliación y sin plan (no vence).
--
-- CÓMO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Idempotente: correrlo dos veces deja lo mismo. Sirve si pagaste o si no.
--
-- La orden pagada, el pago usado y la boleta NO se borran: son ventas reales.
-- Una orden que quedó esperando su pago se cancela, porque si ese pago llegara
-- después le pondría fecha de vencimiento a esta cuenta.
--
-- ¿El código depende de esto? No.
-- ============================================================================

BEGIN;

DO $$
BEGIN
    IF to_regclass('orden_pago') IS NULL THEN
        RAISE EXCEPTION 'Corre primero sql/planes_pagook_2026-12.sql';
    END IF;
END $$;

-- Primero la orden y después la empresa: el mismo orden que usa el código.
UPDATE orden_pago o
   SET estado = 'cancelada'
 WHERE o.empresa_id = 5 AND o.estado = 'esperando'
   AND EXISTS (SELECT 1 FROM empresa e WHERE e.id = 5 AND e.slug = 'duilio');

UPDATE empresa
   SET estado_cuenta   = 'activa',
       prueba_inicio   = NULL,
       prueba_fin      = NULL,
       prueba_ampliada = FALSE,
       plan_codigo     = NULL,
       plan_hasta      = NULL
 WHERE id = 5 AND slug = 'duilio';

COMMIT;

-- ============================================================================
-- VERIFICACIÓN (una sola tabla; TODAS las filas deben decir «ok»)
-- ============================================================================
SELECT 'empresa 5 es «duilio»' AS que,
       CASE WHEN count(*) = 1 THEN 'ok' ELSE 'REVISAR: no existe; no se cambió nada' END AS estado
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'cuenta activa',
       CASE WHEN bool_and(estado_cuenta = 'activa') THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'prueba_inicio y prueba_fin vacíos',
       CASE WHEN bool_and(prueba_inicio IS NULL AND prueba_fin IS NULL) THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'prueba_ampliada = no',
       CASE WHEN bool_and(NOT prueba_ampliada) THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'sin plan (plan_codigo y plan_hasta vacíos)',
       CASE WHEN bool_and(plan_codigo IS NULL AND plan_hasta IS NULL) THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'órdenes abiertas: 0',
       CASE WHEN count(*) = 0 THEN 'ok'
            ELSE 'REVISAR: ' || string_agg(codigo, ', ') || ' está por confirmar. Resuélvela en /admin/cobros y corre esto otra vez' END
  FROM orden_pago WHERE empresa_id = 5 AND estado IN ('esperando', 'por_confirmar');
