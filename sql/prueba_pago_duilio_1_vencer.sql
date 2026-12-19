-- ============================================================================
-- zWeb-23 — PROBAR EL PAGO (1 de 2): deja la empresa 5 en "prueba vencida"
-- Fecha: 2026-12-19
--
-- Empresa 5, slug «duilio» (RESTUCCIA ESLAVA DUILIO CESAR / SOFTWARE A MEDIDA).
-- Es propia de Duilio: no es de un cliente ni de un tester, y no tiene
-- celulares, llaves API ni webhooks activos. Ninguna otra empresa se toca.
--
-- CUÁNDO: después de sql/planes_pagook_2026-12.sql y del push.
-- CÓMO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Para devolverla a su estado: sql/prueba_pago_duilio_2_restaurar.sql
--
-- Idempotente: correrlo dos veces deja lo mismo. Si la empresa ya tiene un plan
-- pagado NO lo pisa; lo avisa la verificación. Para repetir la prueba, corre
-- primero el 2 y después este.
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

-- Solo desde su estado normal (activa, sin plan). Prueba que terminó ayer.
UPDATE empresa
   SET estado_cuenta   = 'vencida',
       prueba_inicio   = now() - interval '8 days',
       prueba_fin      = now() - interval '1 day',
       prueba_ampliada = FALSE
 WHERE id = 5 AND slug = 'duilio'
   AND estado_cuenta = 'activa'
   AND plan_hasta IS NULL;

COMMIT;

-- ============================================================================
-- VERIFICACIÓN (una sola tabla; TODAS las filas deben decir «ok»)
-- ============================================================================
SELECT 'empresa 5 es «duilio»' AS que,
       CASE WHEN count(*) = 1 THEN 'ok' ELSE 'REVISAR: no existe; no se cambió nada' END AS estado
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'cuenta vencida',
       coalesce(max(CASE WHEN estado_cuenta = 'vencida' THEN 'ok'
                         WHEN plan_hasta IS NOT NULL THEN 'REVISAR: ya tiene un plan pagado. Corre primero el 2 (restaurar)'
                         ELSE 'REVISAR: está ' || estado_cuenta END), 'REVISAR')
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'prueba_inicio y prueba_fin ya pasaron',
       CASE WHEN bool_and(prueba_inicio < prueba_fin AND prueba_fin < now()) THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'prueba_ampliada = no',
       CASE WHEN bool_and(NOT prueba_ampliada) THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio'
UNION ALL
SELECT 'sin plan (plan_codigo y plan_hasta vacíos)',
       CASE WHEN bool_and(plan_codigo IS NULL AND plan_hasta IS NULL) THEN 'ok' ELSE 'REVISAR' END
  FROM empresa WHERE id = 5 AND slug = 'duilio';
