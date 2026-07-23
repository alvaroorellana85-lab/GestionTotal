# 📚 GUÍA DE ADMINISTRACIÓN PARA TIENDEROS (no programadores)

¡Hola! Soy el administrador de tu tienda en Telegram. Esta guía te explica **TODO** sin jerga técnica.

---

## LO PRIMERO: ¿Dónde está tu panel?

Abre Telegram, ve a TU BOT (el que Alvaro te pasó), y escribe:

```
/admin
```

Verás esto:

```
🔧 ADMINISTRACIÓN DE TIENDA

[📁 Categorías]
[📦 Productos]
[📋 Pedidos]
[📊 Estadísticas]
[⚙️ Datos de pago / textos]
[❌ Cerrar]
```

**¡Eso es tu panel!** Aquí manejas TODO tu tienda. Veamos cada cosa.

---

## 📁 CATEGORÍAS (secciones de tu tienda)

**¿Qué son?** Grupos de productos. Ejemplos:
- 🔧 Reparaciones
- 📖 Libros
- 👨‍🏫 Sesiones

### Crear una categoría

1. Toca **[📁 Categorías]**
2. Toca **[➕ Crear nueva]**
3. Te pide:
   - **Nombre:** "Reparaciones" (o lo que sea)
   - **Emoji:** 🔧 (presiona y elige, o pega uno)
   - **Orden:** 1 (para mostrar primero) o 2, 3, etc.
4. ¡LISTO!

### Editar una categoría

1. **[📁 Categorías]**
2. Toca la que quieras cambiar
3. Elige qué cambiar:
   - **✏️ Renombrar:** cambia el nombre
   - **😀 Emoji:** cambia el ícono
   - **Descripción:** agrega una frase (ej: "Reparamos lo que sea")
   - **Orden:** cambiar posición en el menú
   - **🚫 Desactivar / ✅ Activar:** ocultarla sin borrar
   - **🗑️ Eliminar:** borrarla (solo si no tiene productos)

---

## 📦 PRODUCTOS (lo que vendes)

**¿Qué son?** Lo que está a la venta. Ejemplos:
- Cambio de pantalla: $50.000
- Libro A4: $25.000 + opciones de tamaño
- Sesión 1-a-1: $30.000 + opciones de duración

### Crear un producto

1. Toca **[📦 Productos]**
2. Elige una **Categoría** (ej: Reparaciones)
3. Toca **[➕ Nuevo producto]**
4. Te pide paso a paso:
   - **Nombre:** "Cambio de pantalla Samsung"
   - **Precio:** 50000 (en pesos, sin puntos ni comas)
   - **Descripción:** "Pantalla original, garantía 30 días"
   - **Tipo:** 
     - "Simple" = solo cantidad (ej: 1, 2, 3 unidades)
     - "Con variantes" = opciones adicionales (ej: tamaños, duraciones)
   - **Stock:** Cantidad disponible o "ilimitado"
5. ¡LISTO!

### Editar un producto

1. **[📦 Productos]** → elige categoría
2. Toca el producto
3. Elige qué cambiar:
   - **✏️ Nombre:** cambiar nombre
   - **💲 Precio:** cambiar precio
   - **📝 Descripción:** cambiar descripción
   - **📦 Stock:** cambiar cantidad (o "ilimitado")
   - **🔀 Tipo:** cambiar de "simple" a "con variantes" (o vice versa)
   - **🎛️ Variantes:** (si es "con variantes") editar opciones

### ¿Qué es "Con variantes"?

**Ejemplo:** Sesión de coaching

Precio base: $30.000 (para 15 minutos)

Variantes:
- 15 minutos → +$0 (es la base)
- 30 minutos → +$15.000 (suma)
- 1 hora → +$30.000 (suma)

Cuando alguien compra, elige la duración, y el precio se ajusta.

**Otro ejemplo:** Libro personalizado

Precio base: $25.000 (20 páginas)

Variantes:
- 20 páginas → +$0
- 40 páginas → +$10.000
- 60 páginas → +$20.000

### Crear una variante

1. Toca el producto (que sea "con variantes")
2. Toca **[🎛️ Variantes]**
3. Toca **[➕ Nueva variante]**
4. Te pide:
   - **Nombre:** "Duración" o "Páginas" (el tipo de opción)
   - **Valor:** "30 minutos" o "40 páginas" (el valor específico)
   - **Precio extra:** 15000 (suma al precio base, o 0 si es la base)
5. ¡LISTO!

---

## 📋 PEDIDOS (lo que vendiste)

**¿Qué ves?** Todos los pedidos de tus clientes.

### Estados de un pedido

1. **⏳ Pendiente de aprobación** → cliente envió comprobante, espera tu OK
2. **✅ Pago aprobado** → confirmaste que pagó, lo estás preparando
3. **📦 Entregado** → ya lo recibió

### Aprobar un pedido

1. Toca **[📋 Pedidos]**
2. Toca el pedido pendiente
3. Toca **[✅ Aprobar pago]** → el cliente recibe un aviso
4. Ahora toca **[📦 Marcar entregado]** cuando lo prepares
5. El cliente recibe otro aviso: "Tu pedido fue entregado"

### Rechazar un pedido

Si el comprobante no es válido:

1. **[📋 Pedidos]** → toca el pedido
2. **[❌ Rechazar]** → el cliente recibe: "Tu comprobante no pudo verificarse, reenvía"

---

## 📊 ESTADÍSTICAS

Ves:
- **👥 Usuarios:** cuánta gente compró
- **Pedidos:** cuántos tienes (por estado)
- **💰 Ingresos:** cuánto ganaste (pagos confirmados)
- **🏆 Más vendidos:** qué venden más

Úsalo para saber qué funciona y qué no.

---

## ⚙️ DATOS DE PAGO / TEXTOS

**Aquí pones lo que tus clientes ven:**

### Datos de transferencia (lo más importante)

Toca **[💳 Instrucciones de pago]** y escribe:

```
🏦 Transferencia a mi cuenta:

Banco: Scotiabank
Nombre: Juan Pérez
RUT: 12.345.678-9
Número de cuenta: 1234567890
Email: juan@correo.com

Aviso: confirmo pago dentro de 5 minutos
```

Tus clientes verán ESTO cuando quieran comprar. Así saben dónde depositar.

### Texto de bienvenida

Toca **[👋 Texto de bienvenida]** y escribe algo como:

```
¡Hola! Bienvenido a TIENDA JUAN 🎉

Aquí encontras lo mejor en reparaciones.
Cualquier duda, chatea con el asesor 💬

¿Qué necesitas?
```

Tus clientes ven esto cuando abren `/start`.

---

## 💬 HABLAR CON EL ASESOR (IA)

Tu bot tiene un **asistente de ventas** que habla como un humano (pero es IA).

Cuando un cliente toca **[💬 Hablar con asesor]**, puede:
- Hacer preguntas ("¿Cuánto cuesta?")
- Pedir recomendaciones ("Quiero un regalo para mi mamá")
- El asesor le propone productos de tu tienda
- Si quiere comprar, puede agregar al carrito directo

**No necesitas hacer nada** — funciona solo.

---

## 🛒 CÓMO COMPRAN TUS CLIENTES

**Flujo normal:**

1. `/start` → ve el menú (categorías)
2. Toca categoría → ve tus productos
3. Toca producto → elige cantidad (y variantes si hay)
4. Toca **[Agregar al carrito]**
5. Toca **[Ver carrito]** → ve total
6. Toca **[Ir a pagar]** → ve TUS datos de transferencia
7. Manda dinero
8. Toca **[Ya pagué]** → sube foto del comprobante
9. ¡Espera tu aprobación!

---

## ❓ PREGUNTAS FRECUENTES

**P: ¿Si cambio un precio, cambia en los pedidos ya hechos?**
R: No. Los pedidos viejos quedan con su precio. Solo los nuevos usan el nuevo precio.

**P: ¿Puedo borrar un producto?**
R: Si no tiene pedidos aún, sí. Si tiene, solo puedes "desactivarlo" (se oculta, pero no se borra).

**P: ¿Qué pasa si alguien quiere una cantidad que no tengo?**
R: No puede comprar — te muestra "agotado".

**P: ¿Puedo cambiar el emoji de una categoría?**
R: Sí, toca la categoría → **[😀 Emoji]** → pega un emoji nuevo.

**P: ¿Si apago el bot, qué pasa?**
R: Deja de responder. Vuelve a encenderlo y listo.

**P: ¿Dónde veo los datos de quien compró?**
R: **[📋 Pedidos]** → toca el pedido → ahí están nombre, email, teléfono.

---

## 🆘 ALGO NO FUNCIONA

**"No veo mis categorías"**
→ ¿Las creaste y están "activas"? (no "desactivadas")

**"Un cliente no puede comprar"**
→ ¿El producto tiene stock? (si pone 0, aparece agotado)

**"Cambié el precio pero sigue el viejo"**
→ Espera 5 segundos y abre `/admin` de nuevo

**"No me llega el aviso de nuevo pedido"**
→ ¿Tu user ID está bien registrado en `/admin`?

---

## 📞 MÁS AYUDA

Si algo no te queda claro:
- Pregúntale a **Alvaro** (el dueño del sistema)
- O escribe directamente a tu asesor (el bot responde)

¡**Vende mucho! 🚀**
