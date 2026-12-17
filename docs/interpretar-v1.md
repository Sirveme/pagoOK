# Contrato: `POST /api/v1/app/interpretar` (para zStore-24)

Convierte en una consulta ordenada una pregunta que las reglas de la app no
entendieron. El servidor no responde la pregunta: la app busca en sus propios datos.

## Pedido

```
POST https://pagook.pro/api/v1/app/interpretar
Content-Type: application/json
X-Device-Token: <token del dispositivo>
```
```json
{ "texto": "¿cuánto me cayó desde que abrí?",
  "ahora": "2026-12-17T16:05:00-05:00",
  "alias": ["mi esposo", "mis hijos"] }
```

| Campo | Tipo | Obligatorio | Regla |
| --- | --- | --- | --- |
| `texto` | string | Sí | De 1 a 300 caracteres. Vacío o más largo: `{"entendido": false}` |
| `ahora` | string ISO 8601 | Sí | Con zona horaria. Sin zona se toma como hora de Lima |
| `alias` | lista de strings | No | Solo etiquetas, **nunca nombres reales**. Máximo 30, de hasta 40 caracteres; las que sobran o se pasan se ignoran |

No envíes pagos, montos ni nombres fuera de lo que el usuario dijo.

## Respuesta 200

Hay dos formas posibles. Si no se entendió, llega **solo** este campo:

```json
{ "entendido": false }
```

Si se entendió, llegan **siempre los 8 campos**:

```json
{ "entendido": true,
  "intencion": "total",
  "desde": "2026-12-17T06:00:00-05:00",
  "hasta": "2026-12-17T16:05:00-05:00",
  "billetera": "todas",
  "persona": null,
  "monto": null,
  "aclarar": null }
```

| Campo | Valores |
| --- | --- |
| `intencion` | `total`, `hubo_pagos`, `ultimo`, `quienes_monto`, `listar` |
| `desde`, `hasta` | Nunca null. ISO 8601, siempre `-05:00`, sin milisegundos. `desde` ≤ `hasta` ≤ `ahora`; ambos extremos incluidos |
| `billetera` | `yape`, `plin` (incluye bancos), `todas` |
| `persona` | null, una de las etiquetas enviadas (escrita igual) o un fragmento literal de `texto`. La app la busca en el celular |
| `monto` | null o número mayor que 0, con hasta 2 decimales. Nunca null en `quienes_monto` |
| `aclarar` | null o una pregunta para el usuario, de hasta 200 caracteres |

**Con `aclarar`:** muestra esa pregunta en lugar de responder. Los demás campos
traen la lectura más probable. El servidor no recuerda la pregunta anterior: para
continuar, envía una pregunta nueva y completa (por ejemplo, la original más la respuesta).

**Períodos por defecto:** sin período, de las 00:00 de hoy a `ahora`; en `ultimo`,
los últimos 30 días; "desde que abrí", desde las 06:00.

## Cuándo llega `{"entendido": false}`

La pregunta no es sobre pagos recibidos o no cabe en estos campos; el modelo tardó
más de 4 s o falló; el celular llegó a 30 consultas en el día (hora de Lima); o el
servicio no está configurado. La app no puede distinguir la causa: usa su mensaje
de siempre ("No entendí, prueba con…").

## Otros códigos

| Código | Causa | Qué hace la app |
| --- | --- | --- |
| 401 | Falta `X-Device-Token`, o es inválido o está desactivado | Igual que en los demás endpoints del dispositivo |
| 422 | Falta `texto` o `ahora`, o tienen un tipo incorrecto | Error de la app: corregir el pedido |
| 5xx o sin red | Falla del servidor | Tratar como no entendido |

Usa un tiempo de espera de **6 s** (4 s del modelo más la red) y **no reintentes**:
cada intento cuenta para el tope de 30.

## Antes de publicar la app

- Actualizar la Seguridad de los datos en Play Console: [play-console.md](play-console.md), "Cambio de zWeb-22".
- Leer `consentimiento_version` de `GET /api/v1/privacidad/version`. Hoy es `2026-11-v3`; pasará a `2026-12-v4` el día que la 1.9.9 salga en Play.
- Preferir el reconocimiento de voz en el celular. Si no está disponible, el servicio
  de voz de Android puede enviar el audio a su proveedor; la política ya lo explica.
