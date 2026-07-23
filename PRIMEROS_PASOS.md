# 🚀 CÓMO EMPEZAR (5 minutos)

Esta guía es para TI, Alvaro. Cuando quieras agregar un NEGOCIO nuevo a tu sistema.

---

## Antes de nada: necesitas 2 cosas

**1️⃣ Un TOKEN del bot** (lo que te da BotFather)
**2️⃣ El user ID del dueño de la tienda** (de @userinfobot, o déjalo en blanco)

---

## PASO 1: Crear el bot en Telegram (⏱️ 2 minutos)

1. Abre Telegram y busca **@BotFather**
2. Escribe `/start`
3. Escribe `/newbot`
4. Te pregunta el nombre del bot. Escribe algo como:
   - "Tienda de Juan"
   - "Reparaciones Ana"
   - "Coaching Carlos"
   (puede tener espacios, no importa)
5. Luego pregunta el **username** (sin espacios). Algo como:
   - `tienda_juan_bot`
   - `reparaciones_ana_bot`
   - `coaching_carlos_bot`
6. ¡LISTO! BotFather te da un MENSAJE CON EL TOKEN. Se ve así:

```
Here is your bot token:
123456789:ABCdefGHIjklmnopqrstuvwxyzABC-defGH
```

**⚠️ COPIA ESE TOKEN (todo lo que empieza en 123456789).**

---

## PASO 2: Agregar el negocio a tu sistema (⏱️ 1 minuto)

En Telegram, abre tu **bot maestro** (el tuyo, de super admin).

Escribe `/superadmin`

Toca el botón **"➕ Agregar nuevo negocio"**

**Paso a paso que te pedirá:**

**1. "¿Nombre de la tienda?"**
   - Escribe: `Tienda de Juan` (o el nombre que pusiste en BotFather)

**2. "Copia el TOKEN..."**
   - Pega TODO el token que BotFather te dio
   - Por ejemplo: `123456789:ABCdefGHIjklmnopqrstuvwxyzABC-defGH`

**3. "(OPCIONAL) Tu user ID de Telegram"**
   - **Si quieres que Juan pueda usar /admin en su bot:**
     - Dile a Juan que abra @userinfobot y te copie el número de "Your user ID"
     - Pégalo acá
   - **Si prefieres omitirlo por ahora:**
     - Solo escribe `0` o `cancelar`

¡**LISTO!** Su bot ya está activo. Puede encontrarlo en Telegram buscando el username que creaste.

---

## PASO 3: Dile a Juan que pruebe su bot

Abre Telegram, busca el username que creaste (ej: `@tienda_juan_bot`).

Escribe `/start` → debería saludar.

Escribe `/admin` → debería abrir el panel de administración.

Si ves el menú de admin, **funciona perfecto**. Juan ya puede:
- Crear categorías
- Agregar productos
- Ver pedidos
- Configurar datos de pago

---

## ¿Qué pasa después?

**Tu panel** (`/superadmin`):
- Ver cuántos negocios tienes activos
- Desactivar a quien no pague
- Poner fecha de vencimiento

**El panel de Juan** (`/admin` en su bot):
- Crear su catálogo (categorías, productos, precios)
- Configurar sus datos de transferencia
- Ver y aprobar pedidos

**Los clientes de Juan** (`/start`):
- Ver catálogo
- Comprar
- Hablar con el asistente de ventas

---

## Si algo no funciona

**"No encuentro el bot en Telegram"**
→ El username del bot debe ser ÚNICO. Si otro ya lo usa, crea uno con números (ej: `tienda_juan_bot123`)

**"/superadmin no responde"**
→ ¿Escribiste a TU bot maestro? (no al del cliente)
→ ¿Tu user ID está correcto en el .env?

**"Agregué el negocio pero no arranca"**
→ Copia el token EXACTAMENTE como BotFather lo dio (sin espacios al inicio/fin)
→ Espera 15 segundos (el sistema recarga cada 15s)
→ Busca el bot por su username en Telegram

**"¿Cómo quito un negocio?"**
→ `/superadmin` → "Ver negocios" → toca el negocio → "Desactivar"
→ Su bot para de responder al instante

---

## Checklist rápido

- [ ] Creé el bot en @BotFather
- [ ] Copié el token completo
- [ ] Lo pegué en `/superadmin` → "Agregar negocio"
- [ ] Puse el nombre de la tienda
- [ ] (Opcional) Puse el user ID del dueño
- [ ] El bot aparece en Telegram
- [ ] Escribí `/start` y responde
- [ ] Escribí `/admin` y abre el panel

Si todo verde: ¡LISTO! Tu tienda ya vende.
