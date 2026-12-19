# Contrato de «Pregúntale a PagoOK» (para zStore-24)

1. [`POST /api/v1/app/interpretar`](#1-post-apiv1appinterpretar): pregunta que las reglas no entendieron.
2. [`POST /api/v1/app/preguntas`](#2-post-apiv1apppreguntas): lote de preguntas anonimizadas que sí resolvieron las reglas.
3. [`GET /api/v1/app/vocabulario`](#3-get-apiv1appvocabulario): palabras y billeteras por país.

# 1. `POST /api/v1/app/interpretar`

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
  "alias": ["mi esposo", "mis hijos"],
  "idioma": "es-PE",
  "guardar_pregunta": true }
```

| Campo | Tipo | Obligatorio | Regla |
| --- | --- | --- | --- |
| `texto` | string | Sí | Con los nombres ya reemplazados por `[NOMBRE]`. De 1 a 300 caracteres. Vacío o más largo: `{"entendido": false}` |
| `ahora` | string ISO 8601 | Sí | Con zona horaria. Sin zona se toma como hora de Lima |
| `alias` | lista de strings | No | Solo etiquetas, **nunca nombres reales**. Máximo 30, de hasta 40 caracteres; las que sobran o se pasan se ignoran |
| `idioma` | string | No | `es` o `es-PE`. Por defecto, `es` |
| `guardar_pregunta` | boolean | No | El interruptor "Ayudar a mejorar PagoOK". **Por defecto `false`**: si no llega, la pregunta no se guarda |

Con `guardar_pregunta: true` el servidor guarda la pregunta anonimizada al interpretarla,
entendida o no. **No la envíes también en el lote.**

No envíes pagos, montos ni nombres fuera de lo que el usuario dijo.

## Respuesta 200

Hay dos formas posibles. Si no se entendió, llega **solo** este campo:

```json
{ "entendido": false }
```

Si se entendió, llegan **siempre los 9 campos**:

```json
{ "entendido": true,
  "intencion": "total",
  "desde": "2026-12-17T06:00:00-05:00",
  "hasta": "2026-12-17T16:05:00-05:00",
  "billetera": "todas",
  "persona": null,
  "monto": null,
  "limite": null,
  "aclarar": null }
```

| Campo | Valores |
| --- | --- |
| `intencion` | `total`, `hubo_pagos`, `ultimo`, `quienes_monto`, `listar`, `ranking` |
| `desde`, `hasta` | Nunca null. ISO 8601, siempre `-05:00`, sin milisegundos. `desde` ≤ `hasta` ≤ `ahora`; ambos extremos incluidos |
| `billetera` | `yape`, `plin` (incluye bancos), `todas` |
| `persona` | null, `[NOMBRE]` (la app pone el nombre que ocultó), una de las etiquetas enviadas (escrita igual) o un fragmento literal de `texto`. La app la busca en el celular |
| `monto` | null o número mayor que 0, con hasta 2 decimales. Nunca null en `quienes_monto`; siempre null en `ranking` |
| `limite` | Entero de 1 a 100 en `ranking` (1 si la pregunta no dice cuántos); null en las demás intenciones |
| `aclarar` | null o una pregunta para el usuario, de hasta 200 caracteres |

**Con `aclarar`:** muestra esa pregunta en lugar de responder. Los demás campos
traen la lectura más probable. El servidor no recuerda la pregunta anterior: para
continuar, envía una pregunta nueva y completa (por ejemplo, la original más la respuesta).

**`ranking`** («¿quién es mi mejor cliente del mes?», «top 5 de clientes»): suma los pagos
recibidos de cada persona entre `desde` y `hasta`, con los filtros `billetera` y `persona` si
vienen, ordena de mayor a menor total y muestra los primeros `limite`. «Mis mejores clientes»,
sin número, también llega con `limite` 1. No hay ranking por cantidad de pagos, de menor a
mayor ni del pago más grande: esas preguntas llegan como no entendidas.

```json
{ "entendido": true, "intencion": "ranking",
  "desde": "2026-12-01T00:00:00-05:00", "hasta": "2026-12-17T16:05:00-05:00",
  "billetera": "todas", "persona": null, "monto": null, "limite": 5, "aclarar": null }
```

Una versión de la app que no conozca una `intencion` debe tratarla como no entendida.

**Períodos por defecto:** sin período, de las 00:00 de hoy a `ahora`; en `ultimo`,
los últimos 30 días; en `ranking`, del día 1 del mes en curso a `ahora`; "desde que abrí", desde las 06:00.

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

# 2. `POST /api/v1/app/preguntas`

Envía en lote las preguntas que resolvieron las reglas, o que nadie resolvió porque no
había internet. Solo si "Ayudar a mejorar PagoOK" está activo; al apagarlo, borra la cola.

```
POST https://pagook.pro/api/v1/app/preguntas
Content-Type: application/json
X-Device-Token: <token del dispositivo>
```
```json
{ "idioma": "es-PE",
  "preguntas": [
    { "id": "0b8f6c1e-3f0a-4c55-9d0e-6a1b2c3d4e5f",
      "texto": "cuánto me pagó [NOMBRE] hoy",
      "intencion": "total",
      "entendido": true,
      "fecha": "2026-12-17" } ] }
```

| Campo | Obligatorio | Regla |
| --- | --- | --- |
| `preguntas` | Sí | De 0 a 100 por envío |
| `id` | Sí | UUID v4 **aleatorio** creado al encolar. Reenviar el mismo no duplica. No lo conserves después del envío ni lo derives del celular |
| `texto` | Sí | Con `[NOMBRE]`. Vacío o de más de 300 caracteres: se ignora |
| `intencion` | No | Las 6 de `interpretar`. Cualquier otro valor se guarda vacío |
| `entendido` | No | Por defecto `true` |
| `fecha` | No | `AAAA-MM-DD`, día de Lima, sin hora. Si falta, es futura o tiene más de 30 días, se usa la de hoy |
| `idioma` | No | Igual que en `interpretar` |

No envíes país ni versión de la app: el servidor los toma de la cuenta y del último estado del equipo.

Respuesta 200: `{ "recibidas": 1, "guardadas": 1 }`. Con 200, borra todo el lote de la cola,
aunque `guardadas` sea menor (repetidas o vacías).

| Código | Qué hace la app |
| --- | --- |
| 401 | Igual que en los demás endpoints del dispositivo |
| 422 | Lote mal formado o de más de 100: corregir, no reintentar igual |
| 429 | Más de 500 preguntas en el día: reintentar al día siguiente |
| 5xx o sin red | Conservar la cola y reintentar más tarde |

# 3. `GET /api/v1/app/vocabulario`

`GET https://pagook.pro/api/v1/app/vocabulario?pais=PE`. Público, sin token. Sin `pais`, Perú.
Países: `PE` (completo), `BO`, `CO`, `MX`, `AR`, `CL`, `EC` (preparados). Otro: 404 con
`{"detail": {"codigo": "pais_no_disponible", "mensaje": "..."}}`.

```json
{ "version": "2026-12-18", "pais": "PE", "nombre": "Perú", "completo": true,
  "moneda": { "codigo": "PEN", "simbolo": "S/", "nombres": ["sol", "soles"] },
  "billeteras": [ { "clave": "yape", "nombre": "Yape", "variantes": ["yape", "yapes", "..."] } ],
  "dinero": ["plata", "dinero", "..."],
  "montos": { "luca": 1, "china": 0.5 },
  "frases": { "total": ["cuánto hice", "..."], "hubo_pagos": [], "ultimo": [], "quienes_monto": [], "listar": [], "ranking": [] },
  "correcciones": { "mellapearon": "me yapearon" },
  "preguntas_rapidas": [
    { "texto": "Top 5 de clientes del mes",
      "consulta": { "intencion": "ranking", "periodo": "mes", "billetera": "todas",
                    "persona": null, "monto": null, "limite": 5 } } ] }
```

- Siempre llegan las mismas claves. Con `completo: false`, `montos`, `frases` y `correcciones` llegan vacíos.
- `preguntas_rapidas`: botones sugeridos, en orden y en todos los países. `texto` es lo que dice el botón; al tocarlo, la app ejecuta `consulta` directamente, sin llamar a `interpretar` ni gastar el tope de 30. Son los campos de `interpretar` sin `aclarar` y con `periodo` en lugar de `desde` y `hasta`. Si no conoces la `intencion` o el `periodo`, no muestres el botón.
- `periodo`, en hora de Lima: `hoy` (desde las 00:00), `semana` (desde el lunes), `mes` (desde el día 1) y `ultimos_30_dias` terminan ahora; `ayer` es el día completo, de 00:00:00 a 23:59:59.
- `frases.quienes_monto` vale solo si la pregunta trae un monto exacto; sin monto, es `listar`.
- `correcciones`: lo que escribe mal el reconocimiento de voz y lo que se quiso decir.
- Guárdalo en el celular, pídelo como máximo una vez al día y reemplázalo si cambia `version`. Trae una copia dentro de la app para cuando no haya internet.
- Las `clave` de otros países todavía no sirven como filtro en `interpretar`, que solo acepta `yape`, `plin` y `todas`.

# Antes de publicar la app

- Actualizar la Seguridad de los datos en Play Console: [play-console.md](play-console.md), "Cambio de zWeb-22".
- Leer `consentimiento_version` de `GET /api/v1/privacidad/version`. Hoy responde `2026-12-v4`: la v5 está publicada, pero no pide aceptar de nuevo (campo `publicada`).
- Preferir el reconocimiento de voz en el celular. Si no está disponible, el servicio
  de voz de Android puede enviar el audio a su proveedor; la política ya lo explica.
