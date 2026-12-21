# Vista del panel para la app Android: `/panel/app`

Para la próxima versión de la app PagoOK. El servidor ya queda listo con este cambio; en la app solo hay que cambiar las direcciones de la sección 2 y cumplir las reglas de la sección 5.

## 1. Por qué existe

El cobro de los planes se promueve solo fuera de la app. El panel web (`/panel`) muestra el botón Pagar, la tarjeta «Mi plan» y promociones; la app no puede abrir esa página. `/panel/app` es el mismo panel, con la misma sesión, sin nada de eso.

## 2. Qué dirección abre la app

| En la app | Hoy abre | Debe abrir |
|---|---|---|
| «Ver mis pagos» | `https://pagook.pro/panel` | `https://pagook.pro/panel/app` |
| Configuración → equipo | `https://pagook.pro/panel/equipo` | `https://pagook.pro/panel/app/equipo` |
| Configuración → eliminar mis datos | `https://pagook.pro/panel/eliminar` | `https://pagook.pro/panel/app/eliminar` |

Antes de publicar, busca en todo el proyecto Android `/panel`, `/pagar` y `/ingresos`. No debe quedar ningún enlace del panel que no empiece con `/panel/app`.

## 3. Páginas

| Dirección | Contenido | Quién entra |
|---|---|---|
| `/panel/app` | Cobrado hoy, estado del celular, últimos pagos, Ayuda por WhatsApp | Todos, según su rol |
| `/panel/app/mas` | Más opciones | Todos, según su rol |
| `/panel/app/buscar` | ¿Llegó este pago? | Todos |
| `/panel/app/ingresos` | Ingresos | Dueño, cajero, contador |
| `/panel/app/egresos` | Egresos | Dueño, contador |
| `/panel/app/dispositivos` | Mis celulares | Dueño |
| `/panel/app/equipo` | Mi equipo | Dueño |
| `/panel/app/avisos` | Avisos por WhatsApp si un celular deja de escuchar | Dueño |
| `/panel/app/eliminar` | Descargar o eliminar mis datos | Dueño |
| `/panel/app/elegir-empresa` | Elegir empresa, si la persona tiene más de una | Todos |

Quien no tiene permiso para una página vuelve a `/panel/app`.

**Menú:** Inicio · Ayuda · Más opciones.

**Inicio por niveles de importancia** (el mismo del panel web, sin la tarjeta del plan). Cada tarjeta lleva su etiqueta y un enlace «¿Para qué sirve?»:

- **Urgente:** solo una a la vez, y es la única con botón amarillo. Por orden: sin celular vinculado (se ocultan Cobrado hoy, Últimos pagos y la pregunta de WhatsApp hasta vincular) o celular en rojo.
- **Importante:** Cobrado hoy y Últimos pagos.
- **Para tu información:** el celular que funciona bien y la pregunta de los avisos por WhatsApp.

**Lo que nunca aparece, en ningún estado de la cuenta:** el botón Pagar, «Mi plan», días restantes, precios, promociones, Mis comprobantes ni enlaces a `/pagar`. Tampoco el modo avanzado (Clave API y Correo del banco), que se usa desde la web.

**Cuenta vencida o suspendida:** un solo aviso, sin hablar de pagos: «El panel está en **solo lectura**. Tus pagos se siguen guardando. Escríbenos por Ayuda para revisar tu cuenta.»

## 4. Ayuda por WhatsApp

Está en el menú («Ayuda») y al final del Inicio («Ayuda por WhatsApp»). Abre `wa.me` con el número de soporte de PagoOK (variable `PAGOOK_AYUDA_WHATSAPP`) y uno de estos mensajes ya escritos:

> Hola, soy [nombre del usuario], escribo de [nombre del negocio] (cuenta [id]) y necesito ayuda con PagoOK.
>
> Hola, escribo de [nombre del negocio] (cuenta [id]) y necesito ayuda con PagoOK. *(sin nombre de usuario)*
>
> Hola, escribo de [nombre del negocio] y necesito ayuda con PagoOK. *(sin usuario ni cuenta)*

El nombre del negocio nunca va seguido de un punto, para que una razón social como «E.I.R.L.» no quede «E.I.R.L..».

Para las pantallas propias de la app, el número y el mensaje llegan en `GET /api/v1/app/registro/config`: campos `ayuda_whatsapp` y `ayuda_whatsapp_mensaje` (ver [acceso-app-2026-11.md](acceso-app-2026-11.md)).

- El texto del botón y el del mensaje nunca mencionan pagos de planes, precios ni renovación.
- Dentro de `/panel/app`, el servidor arma el enlace. La app no tiene que construirlo.
- Si la app muestra el panel dentro de un WebView, debe enviar los enlaces de `wa.me` a Android (`Intent.ACTION_VIEW`) para que se abra WhatsApp.

## 5. Reglas para la app

1. **Notificaciones push:** nunca llevan enlace ni precio, y no invitan a pagar ni a renovar.
2. **Pantallas propias de la app:** sin precios, sin botón de pago y sin enlaces a `/panel`, `/pagar` o a las páginas de planes.
3. **Datos de la cuenta:** el bloque `cuenta` que ya recibe la app (`estado`, `dias_restantes` y, a veces, `texto`) es solo informativo. Se puede mostrar el estado, pero sin un botón ni un enlace para pagar.

## 6. Ingreso

- Sin sesión, cada página lleva a `/panel/login?siguiente=/panel/app/...` y, al ingresar, regresa a la página pedida. La app no tiene que hacer nada.
- Al cerrar sesión, el siguiente ingreso también vuelve a `/panel/app`.
- La sesión es la misma cookie del panel web. Abrir `/panel/app` no cambia lo que se ve en `/panel` desde un navegador.
- Si se usa un WebView: activar JavaScript y cookies, y agregar un `DownloadListener`. Sin él no funcionan «Descargar para Excel» ni «Descargar mis datos».

## 7. Páginas públicas que abre la app

`/privacidad`, `/terminos` y `/eliminar-cuenta` no enlazan a la portada (que muestra precios). El botón de `/eliminar-cuenta` lleva a `/panel/app/eliminar`.

## 8. Versiones anteriores de la app

`/panel`, `/panel/equipo` y `/panel/eliminar` siguen funcionando, pero muestran el panel web. Por eso, quien tenga una versión anterior seguirá viendo Pagar desde «Ver mis pagos» hasta que actualice.

## 9. Comprobación antes de publicar

1. «Ver mis pagos», equipo y eliminar abren direcciones que empiezan con `/panel/app`.
2. Con una cuenta en prueba, una con plan y una vencida: recorrer todas las páginas de la sección 3 y confirmar que no hay precios, «Mi plan» ni Pagar.
3. «Ayuda por WhatsApp» abre WhatsApp con el nombre correcto de la empresa.
4. Cerrar sesión, volver a ingresar y confirmar que se llega a `/panel/app`.
5. Con una persona que tiene dos empresas: elegir una y confirmar que se llega a `/panel/app`.
6. Revisar el texto de todas las push: sin enlaces ni precios.
7. Copiar en Play Console las instrucciones para el revisor de [play-console.md](play-console.md): ya indican `https://pagook.pro/panel/app`.
