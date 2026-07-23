# 🤖 Cómo activar la Inteligencia Artificial en tu bot

Esta guía es para el **dueño del negocio**. No necesitas saber programar.

---

## Primero: ¿la necesitas?

**Tu bot funciona perfecto SIN inteligencia artificial.** Vende, cobra, entrega archivos, cuida tu grupo, todo. Si no configuras nada de esto, no se rompe nada.

La IA sirve para **dos cosas distintas**, y se activan por separado:

| | Qué hace | ¿Cuesta plata? |
|---|---|---|
| 🗣️ **Atiende clientes** | Conversa con tu cliente en el chat privado. Solo si le vendiste un plan que lo incluye. | Sí, unos centavos por conversación |
| 📢 **Canal / grupo** | Publica sola en tu canal, o responde en tu grupo. | Sí, unos centavos por publicación |

Puedes activar una, las dos, o ninguna.

---

## Lo que vas a hacer (5 minutos)

1. Crear una cuenta en OpenRouter
2. Cargarle unos dólares
3. Sacar una "clave"
4. Pegarla en tu bot

**OpenRouter** es un servicio que te da acceso a muchas inteligencias artificiales distintas con una sola cuenta. Es de terceros, no es nuestro: tú le pagas directamente a ellos lo que consumas.

---

## Paso 1 — Crear la cuenta

1. Entra a **https://openrouter.ai**
2. Arriba a la derecha, toca **Sign In**
3. Entra con Google (es lo más rápido)

Listo, ya tienes cuenta.

---

## Paso 2 — Cargarle plata

Sin saldo, la IA no responde. **No hay plan mensual: pagas solo lo que uses.**

1. Toca tu foto (arriba a la derecha) → **Credits**
2. Toca **Add Credits**
3. Carga **10 dólares** para empezar. Es más que suficiente para probar.

> 💡 **¿Cuánto dura eso?** Con los modelos baratos, 10 dólares te dan miles de respuestas. Vas a ver el gasto real en tu propio panel del bot.

---

## Paso 3 — Sacar la clave

La "clave" (API key) es como una contraseña que le dice a OpenRouter: *"este bot es mío, cóbrame a mí"*.

1. Toca tu foto (arriba a la derecha) → **Keys**
2. Toca **Create Key**
3. Ponle cualquier nombre (ej: `mi bot`)
4. Toca **Create**
5. **Cópiala AHORA.** Se ve así:

```
sk-or-v1-a1b2c3d4e5f6...
```

> ⚠️ **OJO:** OpenRouter te muestra la clave **una sola vez**. Si cierras esa ventana sin copiarla, tienes que crear otra. No pasa nada malo, pero es lata.

---

## Paso 4 — Pegarla en tu bot

1. En tu bot, escribe `/admin`
2. Entra a **⚙️ Ajustes**
3. Entra a **🤖 Inteligencia artificial**
4. Elige cuál quieres activar:
   - **🔑 Clave — atiende clientes**
   - **🔑 Clave — canal/grupo**
5. **Pega la clave** y envía

Eso es todo. El bot te confirma que quedó guardada.

### ¿Qué pasa con tu clave?

- Se guarda **tapada**: aunque entres de nuevo, solo ves `sk-or-v1-a1b2...****`
- **El mensaje donde la pegaste se borra solo** del chat, para que no quede ahí a la vista
- Está **cifrada** en la base de datos

---

## Paso 5 — Elegir el modelo (opcional)

Un "modelo" es qué inteligencia usar. Unas son más baratas, otras más listas.

En el mismo menú: **🤖 Modelo — atiende clientes**.

Si no eliges nada, el bot usa uno bueno y barato por defecto. **Puedes saltarte este paso tranquilamente.**

Si quieres cambiarlo, escribe el nombre del modelo tal como aparece en OpenRouter. Por ejemplo:

```
anthropic/claude-3.5-haiku
```

Los nombres exactos están en **https://openrouter.ai/models**, con el precio de cada uno al lado.

---

## Cómo saber cuánto estás gastando

El bot lleva la cuenta sola. **No tienes que entrar a OpenRouter a revisar.**

Vas a recibir un **reporte semanal** con lo que consumiste.

---

## Si algo no funciona

| Lo que ves | Qué pasa | Cómo se arregla |
|---|---|---|
| El bot no responde con IA | No hay clave puesta | Repite el Paso 4 |
| "Sin saldo" o el bot deja de responder | Se te acabaron los créditos | Recarga en OpenRouter → Credits |
| "Clave inválida" | La pegaste mal o incompleta | Crea una nueva y pégala de nuevo |
| Funcionaba y dejó de andar | Casi siempre es saldo | Revisa tus créditos primero |

---

## Cosas importantes

**Tu bot nunca dice que es una inteligencia artificial** en la conversación normal de ventas. Pero **si un cliente le pregunta directamente si es un bot o una IA, responde la verdad.** No engañamos a nadie: eso además es lo que corresponde legalmente.

**Puedes tomar el control de cualquier conversación** cuando quieras. En `/admin` → **💬 Conversaciones con clientes**, entras y respondes tú en persona. El cliente no ve ningún cartel raro; simplemente ahora le contestas tú.

**Tus clientes están avisados** de que se guardan las conversaciones y de que alguien de tu equipo puede leerlas (lo pide la ley chilena 21.719). El texto de ese aviso lo escribes tú en **⚙️ Ajustes → 💬 Aviso de que un humano puede leer el chat**.

---

## Resumen corto

```
openrouter.ai → Sign In → Credits → Add Credits ($10)
                        → Keys → Create Key → COPIAR

Tu bot → /admin → ⚙️ Ajustes → 🤖 Inteligencia artificial
       → 🔑 Clave → PEGAR
```

Listo.
