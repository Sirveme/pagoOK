-- ============================================================================
-- zWeb-19 — ¿La cuenta acepta que PagoOK le escriba? (empresa.acepta_contacto)
-- Fecha: 2026-12-03
--
-- CÓMO CORRERLO: Railway → PGAdmin, pega TODO el archivo (trae su BEGIN/COMMIT).
-- Solo AGREGA una columna con valor por defecto TRUE: escribirles a los testers
-- sobre el propio servicio es parte de la prueba. Si un tester pide no ser
-- contactado, se pone en FALSE desde /admin/testers-uso («No contactar»).
-- Idempotente: se puede correr dos veces sin efecto.
--
-- ¿El código depende de esto? Solo el botón «No contactar» / «Permitir contacto».
-- /admin/testers-uso lee la columna si existe; si no, trata a todas las cuentas
-- como «acepta contacto» y el botón responde «falta correr el SQL». El modelo del
-- ORM no la mapea, así que ninguna otra pantalla la necesita.
-- ============================================================================

BEGIN;

ALTER TABLE empresa ADD COLUMN IF NOT EXISTS acepta_contacto BOOLEAN NOT NULL DEFAULT TRUE;

COMMIT;

-- VERIFICACIÓN 1 (debe devolver 1 fila: acepta_contacto | boolean | NO | true):
SELECT column_name, data_type, is_nullable, column_default
  FROM information_schema.columns
 WHERE table_name = 'empresa' AND column_name = 'acepta_contacto';

-- VERIFICACIÓN 2 (todas las empresas existentes quedan en TRUE):
SELECT acepta_contacto, count(*) FROM empresa GROUP BY acepta_contacto;
