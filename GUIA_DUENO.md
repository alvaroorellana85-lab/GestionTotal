# Guía de tu tienda en Telegram

Esta guía es para ti, el dueño del negocio. No necesitas saber nada de
programación. Si algo no se entiende, es culpa de la guía, no tuya: avísanos.

---

## Lo primero: los tres botones que importan

Tu bot tiene tres puertas distintas:

| Escribes… | Y entras a… |
|---|---|
| `/start` | La tienda, tal como la ve tu cliente |
| `/admin` | Tu panel de control (solo tú) |
| `/id` | Te dice tu número de usuario (sirve para resolver problemas) |

Si escribes `/admin` y te dice "no tienes acceso", significa que tu número de
usuario no está registrado como dueño. Escribe `/id`, copia el número que te da
y pásaselo a quien te instaló el bot.

---

## Paso 1 — Carga tus productos

Tienes dos formas. Elige según cuántos productos tengas.

### Si tienes pocos productos (menos de 20)

`/admin` → **🛍️ Mi catálogo** → **📦 Mis productos** → crear uno por uno. Directo y sin vueltas.

### Si tienes muchos (o quieres cambiar precios en masa)

`/admin` → **📥 Importar productos (Excel)**

1. Toca **📄 Descargar plantilla**. El bot te manda un archivo de Excel.
2. Ábrelo en Excel (o Google Sheets) y llénalo con tus productos.
3. Vuelve al bot y **sube el archivo** al chat.
4. El bot te muestra qué encontró y te pide confirmar antes de guardar nada.

**Las columnas de la plantilla:**

| Columna | ¿Obligatoria? | Qué poner |
|---|---|---|
| `nombre` | Sí | El nombre del producto |
| `categoria` | Sí | Dónde va. Usa `>` para anidar: `Agendas > 2026 > A5` |
| `precio` | Sí | Solo números: `15990`. Sin el signo `$` (aunque si lo pones, igual funciona) |
| `descripcion` | No | Lo que el cliente lee al abrir el producto |
| `stock` | No | Déjalo vacío = ilimitado. `0` = agotado |
| `oculto` | No | Escribe `si` para que el cliente no lo vea |

**Cosas que conviene saber:**

- **Las categorías se crean solas.** Si escribes `Agendas > 2026` y esa categoría
  no existe, el bot la arma. No tienes que crearlas antes.
- **Puedes subir la misma planilla dos veces.** Los productos que ya existen
  (mismo nombre, misma categoría) se **actualizan** en vez de duplicarse. Por eso
  esta es la forma más rápida de cambiar precios: editas tu Excel, lo subes, listo.
- **Precio 0 = producto oculto.** Es a propósito, para dejar cosas preparadas sin
  publicarlas.
- **Si una fila está mala, el bot la salta y te dice cuál.** Tres errores de tipeo
  no te van a bloquear 500 productos buenos.

---

## Paso 2 — Configura cómo te pagan

`/admin` → **⚙️ Ajustes** → **💳 Cómo te pagan**

Ahí pones tus datos de transferencia (banco, cuenta, RUT, correo). Eso es lo que
ve el cliente cuando va a pagar.

**Cómo funciona una venta hoy:**

1. El cliente arma su pedido y toca "Pagar".
2. El bot le muestra tus datos de pago.
3. El cliente transfiere y **sube la foto del comprobante** al chat.
4. **A ti te llega una notificación** con el comprobante y dos botones: ✅ y ❌.
5. Tocas ✅ → el pedido queda pagado y (si es digital) se le entrega solo.

Ojo con esto: **la aprobación es manual**. Tú revisas cada comprobante. Es más
trabajo, pero también significa que nadie te estafa con un comprobante falso.

---

## Paso 3 — Suscripciones (si vendes acceso, no productos)

`/admin` → **⭐ Suscripciones**

Sirve si vendes acceso por tiempo: un curso, una comunidad, asesorías.

Creas un plan (nombre, precio, cuánto dura), el cliente lo compra, y el bot:
- Le activa el acceso al aprobar el pago
- Le avisa solo cuando está por vencer
- Le deja renovar con un toque

---

## Cobrar por entrar a un grupo (membresía)

Este es el modelo de "paga $10.000 al mes y estás en mi grupo". El bot cobra,
deja entrar solo al que pagó, y lo saca cuando se le vence.

### Cómo se arma

1. Da de alta el grupo en **📢 Administrar canal/grupo**.
2. Ve a **⭐ Suscripciones** → crea un plan (ej: "VIP mensual", $10.000, 30 días).
3. Entra al plan → **🚪 Dar acceso a un grupo** → elige tu grupo.

### Dos cosas que TIENES que hacer en Telegram

Sin esto no funciona, y es lo que se le olvida a todo el mundo:

1. **El bot tiene que ser administrador del grupo**, con permiso de *invitar
   usuarios* y de *bloquear usuarios*.
2. **En los ajustes del grupo, activa "Aprobar nuevos miembros"** (solicitudes
   de ingreso).

Si no activas la aprobación de miembros, Telegram deja entrar a cualquiera que
tenga el enlace y el bot ni se entera.

### Qué hace el bot solo, sin que hagas nada

- El cliente compra el plan y transfiere.
- Tú apruebas el comprobante (✅).
- **El bot le manda el enlace del grupo.** Él toca "Solicitar unirse".
- **El bot aprueba su solicitud** porque verificó que pagó.
- Cuando faltan minutos para vencer, **le avisa y le ofrece renovar**.
- Al vencer, **lo saca del grupo** y le manda un mensaje diciéndole que puede
  volver cuando renueve.
- Si renueva, **le reabre la puerta al instante**.

### Detalles que importan

- **El enlace es a prueba de reenvíos.** Si tu cliente lo comparte con un amigo,
  el amigo puede tocarlo, pero cuando pida entrar el bot va a ver que no tiene
  suscripción y lo va a rechazar (ofreciéndole el plan, de paso — eso te vende).
- **Renovar temprano no te castiga.** Si renueva antes de que se le venza, los
  días nuevos se suman a los que le quedaban, y **no se le expulsa** aunque la
  suscripción vieja figure como vencida.
- **Al que sale no se le banea, se le saca.** Puede volver a entrar cualquier
  día que quiera pagar de nuevo.
- **Si cancelas una suscripción**, esa persona también sale del grupo.
- **Puedes tener varios planes para el mismo grupo** (mensual, trimestral,
  anual). Cualquiera de ellos da acceso.
- **Un plan da acceso a UN grupo.** Si vendes acceso a dos grupos, son dos
  planes.

### Si algo no funciona

Lo más probable, en este orden:

1. El bot no es admin del grupo → arréglalo en los ajustes del grupo.
2. El bot es admin pero **sin permiso de invitar usuarios** → el bot no puede
   generar el enlace. Te va a avisar por privado cuando le pase.
3. El grupo **no tiene activada la aprobación de miembros** → la gente entra
   sola sin pasar por el bot.

---

## Productos físicos (que hay que despachar)

Si vendes cosas que se mandan por correo — agendas, stickers impresos, lo que
sea — el bot le pide la dirección al cliente y te la muestra en el pedido.

### Cómo marcar un producto como físico

**Uno por uno:** `/admin` → **🛍️ Mi catálogo** → **📦 Mis productos** → el producto → toca
**🚚 Físico: NO** para cambiarlo a SÍ.

**En masa (recomendado):** en la planilla de Excel, columna **`envio`**.
Escribe `si` en los productos que hay que despachar, y déjala vacía en los
digitales. Súbela y quedan todos marcados de una.

### Qué pasa cuando alguien compra

1. El cliente arma su carrito y toca **Pagar**.
2. Si hay **al menos un producto físico**, el bot le pide la dirección
   **antes de mostrarle tus datos de pago**. Es a propósito: el cliente tiene
   derecho a saber a dónde le llega la cosa antes de transferir.
3. El bot valida la dirección (si escribe "asd", se la rechaza y se la vuelve a
   pedir).
4. Recién ahí le muestra la cuenta y le pide el comprobante.

### Dónde ves la dirección

`/admin` → **📋 Pedidos pendientes**

Los pedidos que hay que despachar salen con un **🚚** al lado. Al abrirlos:

```
📍 ENVIAR A: Av. Siempre Viva 742, depto 3, Padre Hurtado
```

### Detalles

- **Basta un producto físico en el carrito.** Si compra una agenda (física) y un
  curso en PDF (digital), igual le pide la dirección.
- **Los productos digitales no piden nada.** El flujo de siempre.
- **Cada pedido lleva su propia dirección.** Si el mismo cliente vuelve a
  comprar, se la pide de nuevo (puede haberse mudado, o querer que lo manden a
  otra parte).

### Lo que el bot NO hace con los envíos

Sé claro con esto:

- **No calcula el costo del despacho.** Si cobras envío, súmalo al precio o
  crea un producto "Despacho" aparte.
- **No genera etiquetas ni números de seguimiento.**
- **No se integra con Chilexpress, Starken ni nadie.**

El bot te entrega la dirección ordenada y lista. El despacho lo coordinas tú,
como siempre.

---

## Las cosas que la gente pregunta

### "¿Cómo pongo mi tienda en mi canal de Telegram?"

`/admin` → **📢 Administrar canal/grupo** → das de alta el canal.

Después, en **🔘 Botones bajo mis posts**, eliges qué botones aparecen abajo de
cada publicación. El cliente toca el botón y se le abre la tienda en privado, ya
posicionado donde corresponde.

### "Mi grupo de comentarios se llenó de gente conversando / spam"

`/admin` → **👥 Mi comunidad** → **📢 Mi canal / grupo** → tu grupo → **🛡️ Cuidar el grupo**

Ahí enciendes:
- **💬 Solo comentarios** → borra los mensajes que no son respuesta a un post
  tuyo. El grupo deja de ser sala de chat y vuelve a ser lo que debía ser.
- **🔗 Enlaces** → borra los links (spam de otros canales).
- **📨 Reenvíos** → borra los reenvíos de otros lados.

**Importante:** el bot tiene que ser **administrador del grupo** con permiso de
*borrar mensajes* y *bloquear usuarios*. Si no, no puede hacer nada.

Si sientes que la vigilancia no está borrando nada, usa el botón **🔍 Diagnóstico**
dentro de ese mismo panel. Te dice exactamente qué está mal.

### "¿Qué es el 'asistente'?"

Es la conversación automática que responde a tus clientes cuando escriben en el
privado. Puedes encenderlo o apagarlo, y darle instrucciones sobre cómo debe
hablar (tu tono, tu estilo).

Si en algún momento quieres **contestar tú personalmente**, ve a
**💬 Conversaciones activas** y toma la conversación. El asistente se calla y
escribes tú. Cuando la sueltas, vuelve a responder solo.

### "Un cliente dice que compró y no le llegó nada"

`/admin` → **📋 Pedidos pendientes**. Busca su pedido y mira el estado.

- ¿Está en "pendiente de pago"? → Nunca subió el comprobante, o tú no lo aprobaste.
- ¿Está en "pagado"? → Ya se le entregó. Que revise el chat con el bot.

### "Quiero hacer una promoción"

- **🎟️ Cupones de descuento** → creas un código, el cliente lo escribe al pagar.
- **📣 Difusión a mis clientes** → mandas un mensaje a todos los que te compraron.

### "¿Cómo veo cuánto vendí?"

`/admin` → **📊 Estadísticas**. Y si quieres el detalle fino:
**📤 Exportar Excel** te baja todos los pedidos y clientes en una planilla.

---

## Errores comunes (y cómo salir de ellos)

**"Subí el Excel y me dice que faltan columnas"**
Tu planilla no tiene alguna de las tres obligatorias (`nombre`, `categoria`,
`precio`), o están escritas distinto. Descarga la plantilla de nuevo y copia tus
datos ahí adentro, sin renombrar los títulos.

**"Importé y no veo los productos en la tienda"**
Lo más probable: quedaron con **precio 0** (eso los oculta) o marcados como
`oculto = si`. Revisa tu Excel. También puede ser que el stock esté en `0`
(agotado): déjalo vacío para que sea ilimitado.

**"El bot no responde en el grupo"**
Es lo normal y es a propósito: el bot **no** actúa como vendedor dentro de los
grupos, solo vigila. Si de verdad quieres que atienda ahí, enciende
**🤖 Responder en el grupo** en el panel de ese grupo.

**"Cambié algo y no se ve"**
Telegram guarda en caché los menús. Cierra y vuelve a abrir la app.

---

## Lo que este bot NO hace (todavía)

Preferimos decírtelo de frente:

- **No cobra automáticamente.** Tú apruebas cada comprobante a mano. El cobro
  automático (Mercado Pago / Flow) está en camino. Ojo: esto aplica también a
  las membresías de grupo — el bot gestiona el acceso solo, pero el *cobro* lo
  confirmas tú.
- **No maneja el despacho en sí.** Te pide y te muestra la dirección del
  cliente (ver la sección de productos físicos), pero no cotiza el envío, no
  genera etiquetas ni hace seguimiento. Eso lo coordinas tú.
- **No es una tienda web.** Vive dentro de Telegram. Ese es el punto: tus clientes
  ya están ahí y no tienen que descargar nada ni crear cuentas.

---

## Sobre tus datos y los de tus clientes

El bot guarda las conversaciones de tus clientes para poder atenderlos mejor
(recordar qué compraron, qué preguntaron). Tus clientes son avisados de esto la
primera vez que escriben, como corresponde según la Ley 21.719.

Si un cliente te pide que borres su historial, puedes hacerlo desde el panel.

Tus datos de pago y tus claves están guardados cifrados. Nadie más los ve.

---

## Cómo está ordenado tu panel

Escribes `/admin` y ves esto:

**Lo de todos los días (arriba):**
- **📋 Pedidos por revisar (N)** — si el número está en rojo, hay plata esperando que la revises.
- **💬 Conversaciones con clientes**
- **📊 ¿Cómo va el negocio?**

**Los cajones (entras cuando necesitas):**
- **🛍️ Mi catálogo** — productos, categorías, planes, membresías, cupones, cargar por Excel.
- **👥 Mi comunidad** — tu canal, tu grupo, cuidarlo del spam, y mandarle un mensaje a todos.
- **⚙️ Ajustes** — cómo te pagan, texto de bienvenida, botones del cliente, verificación de edad, IA.

### Los botones te dicen en qué están

No tienes que adivinar. Un botón de prender/apagar siempre te muestra su estado actual:

- `🔗 Bloquear enlaces y publicidad (ahora: ENCENDIDO)`
- `🔴 Apagar — dejar de cuidar el grupo (ahora: FUNCIONANDO)`

Lo que dice el **verbo** es lo que va a pasar si lo tocas. Lo que dice el **paréntesis** es cómo está ahora.

---

## Verificación de edad (18+)

Está en `/admin` → **⚙️ Ajustes** → **🔞 Pedir confirmación de edad**.

Viene **encendida** por defecto. Con ella:

- A cada cliente se le pide **una sola vez** que confirme ser mayor de 18 antes de usar el bot.
- Si vendes **membresías de grupo**, tampoco se le deja entrar al grupo hasta que confirme. Si ya pagó y solo le faltaba eso, apenas confirma **el bot le abre la puerta solo** — no tiene que volver a pedir entrar.

Si vendes contenido para adultos, **déjala encendida**.

---

## 💧 Marca de agua: saber quién te filtró

Si vendes fotos, esto es lo más importante que tiene tu bot.

**El problema:** el 🔒 candado bloquea que reenvíen y guarden tus archivos, pero **no puede impedir una captura de pantalla**. Ningún bot puede — eso depende del teléfono del cliente, no de Telegram.

**La solución:** si no puedes impedir la filtración, hazla **rastreable**. A cada comprador le llega **su propia copia**, con un código chiquito estampado encima. Cuando tu material aparezca circulando, ese código te dice **exactamente quién lo compró**.

### Cómo se activa

`/admin` → **🛍️ Mi catálogo** → **📦 Mis productos** → tu producto → **💧 Marca de agua**

### Cómo cazas al que filtró

1. Encuentras tu foto circulando por ahí
2. Miras el codigito estampado (algo como `#2YQ3JZC`)
3. `/admin` → **🛍️ Mi catálogo** → **🕵️ ¿Quién me filtró esto?**
4. Escribes el código
5. El bot te dice **quién es**: nombre, usuario y qué le vendiste

### Lo que tienes que saber

- **Solo funciona en imágenes.** Los videos se entregan sin marca por ahora (estamparlos requiere reprocesar el video entero: minutos de CPU por archivo, que con el bot corriendo en tu PC lo dejarían colgado). A los videos déjales el 🔒 candado.
- **No impide que filtren.** Identifica a quien lo hizo. En la práctica, saber que la copia lleva tu firma frena a la mayoría antes de que filtre.

---

## 💝 Propinas

Un producto donde **el cliente decide cuánto pagar**.

`/admin` → **🛍️ Mi catálogo** → **📦 Mis productos** → tu producto → **💝 Convertir en propina**

Cuando lo toquen, el bot les pregunta cuánto quieren dar (mínimo $500) y ese monto se va al carrito. No tiene precio fijo ni stock: una propina no se agota.

---

## 📊 ¿Cómo va el negocio?

`/admin` → **📊 ¿Cómo va el negocio?**

Lo primero que ves es si estás **creciendo o cayendo**:

- 💰 Cuánto vendiste esta semana, y **📈 +X%** o **📉 -X%** contra la semana pasada
- ⭐ Cuántos suscriptores nuevos entraron
- 👋 Cuántos se fueron
- 🏆 Qué fue lo que más se vendió

---

## 🔒 Protección de contenido: qué protege y qué NO (LEER)

Cuando activas **🔓 Proteger TODO** (o **Subidas nuevas: protegidas** en Ajustes),
el bot entrega los archivos con la protección de Telegram (`protect_content`).

**Lo que SÍ bloquea:**
- Reenviar el archivo a otro chat o canal
- Guardarlo / descargarlo
- La captura de pantalla **en la app oficial de Android**

**Lo que NO puede bloquear** (no es una limitación del bot: Telegram no lo permite):
- La **captura de pantalla en iPhone**
- Telegram **Web** y **Escritorio** (además el archivo queda en la caché del disco)
- **Clientes no oficiales** (Nicegram, mods, etc.), que ignoran la protección
- **La cámara de otro celular** apuntando a la pantalla

**Conclusión honesta:** la protección **sube el costo** de filtrar; no lo hace
imposible. No prometas a nadie que su material "no se puede filtrar", porque no
es cierto y te va a explotar en la cara.

### Lo que SÍ identifica al que filtra: la 💧 marca de agua

La marca de agua estampa el **código del comprador** sobre cada copia. No impide
el pantallazo, pero el pantallazo **sale con el código encima**. Es lo único que
sobrevive a la cámara de otro celular.

- **Protección** = frena al oportunista (el que reenvía de un toque)
- **Marca de agua** = identifica al decidido (el que igual filtra)

Se usan **juntas**. Si vendes material sensible, enciende las dos.

---

## 🎬 Muestra gratis (adelanto) y el gancho

Puedes subir un **adelanto gratis** por producto: los primeros 35s de un video de
5 minutos, unas fotos de muestra, las primeras páginas de un PDF.

- El **bot no corta el video por ti**: sube el corte ya hecho.
- El adelanto lo ve cualquiera **sin pagar**. El contenido completo sigue saliendo
  solo cuando apruebas el pago.
- Puedes programar un **gancho**: a los N segundos, el bot manda un mensaje con el
  botón de compra. El texto y los segundos los eliges tú, producto por producto.

**Importante sobre el tiempo:** el reloj arranca cuando el bot **envía** el
adelanto, no cuando el cliente lo **reproduce**. Telegram no le avisa al bot "el
usuario va por el segundo 34" — ese dato no existe. En la práctica se ve igual
(el cliente abre el video apenas le llega), pero si lo deja sin abrir, el gancho
igual le llega a los N segundos.
