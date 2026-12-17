-- ============================================================================
-- zWeb-21 — Pasar a «Cortesía» las cuentas de testers que hoy están en prueba
-- Fecha: 2026-12-15
--
-- Lista (leída de producción el 15-dic, solo lectura). Son las ÚNICAS cuentas
-- en 'prueba'; todas las demás ya están 'activa' y no vencen:
--   id 13  duilia-e855ba             Duilia               vence 16-dic 15:37 (Lima)
--   id 14  giusepperestuccia-8e13ed  Giuseppe Restuccia   vence 16-dic 21:37 (Lima)
--   id 15  violetaalcantara-20bbef   Violeta Alcantara    vence 29-dic 12:47 (Lima)
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
--   ORDEN: 1) sql/avisos_desconexion_2026-12.sql (agrega 'cortesia' al CHECK)
--          2) push y deploy
--          3) ESTE archivo.
--   Correrlo DESPUÉS del deploy evita que la app actual reciba un estado
--   'cortesia' que no conoce: con el código nuevo, la app ve "activa" sin
--   contador ni aviso.
--   Si el deploy se atrasa más allá del 16-dic 15:00, corre antes el PLAN B
--   (al final, comentado): extiende la prueba y funciona con el código actual.
--
-- Idempotente: solo toca las 3 empresas (por id Y slug) si siguen en 'prueba'.
-- ¿El código depende de esto? No: es un cambio de datos.
-- ============================================================================

BEGIN;

UPDATE empresa
   SET estado_cuenta = 'cortesia', prueba_fin = NULL
 WHERE (id, slug) IN ((13, 'duilia-e855ba'),
                      (14, 'giusepperestuccia-8e13ed'),
                      (15, 'violetaalcantara-20bbef'))
   AND estado_cuenta IN ('prueba', 'vencida');

COMMIT;

-- VERIFICACIÓN (3 filas con estado_cuenta = cortesia y prueba_fin vacío):
SELECT id, slug, nombre_comercial, estado_cuenta, prueba_fin
  FROM empresa
 WHERE id IN (13, 14, 15)
 ORDER BY id;

-- VERIFICACIÓN 2 (no queda ninguna cuenta en 'prueba' ni 'vencida' salvo nuevas):
SELECT id, slug, estado_cuenta, prueba_fin FROM empresa
 WHERE estado_cuenta IN ('prueba', 'vencida') ORDER BY id;


-- ============================================================================
-- PLAN B (solo si el deploy no llega a tiempo). Funciona con el código actual:
-- extiende la prueba hasta el 31-mar-2027 23:59 (Lima). La app seguirá
-- mostrando «Prueba gratis – Te quedan N días», pero nadie vence.
-- ============================================================================
-- BEGIN;
-- UPDATE empresa
--    SET prueba_fin = TIMESTAMPTZ '2027-03-31 23:59:00-05', estado_cuenta = 'prueba'
--  WHERE (id, slug) IN ((13, 'duilia-e855ba'),
--                       (14, 'giusepperestuccia-8e13ed'),
--                       (15, 'violetaalcantara-20bbef'))
--    AND estado_cuenta IN ('prueba', 'vencida');
-- COMMIT;
-- SELECT id, slug, estado_cuenta, prueba_fin FROM empresa WHERE id IN (13, 14, 15) ORDER BY id;
