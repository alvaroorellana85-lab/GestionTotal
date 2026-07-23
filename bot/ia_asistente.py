"""
Asistente de ventas con IA.

Estructura lista para conectar un motor (Claude, Llama, etc.) más adelante.
Hoy funciona en 'modo demo' (respuestas guiadas por reglas simples) para que
puedas probar el flujo completo sin pagar API. Cuando quieras activar la IA real,
solo implementas `_llamar_ia()` con tu proveedor y pones la API key en config.

PRINCIPIO DE DISEÑO (importante para tu negocio):
El asistente habla natural, cálido, tuteando, como un buen vendedor humano.
Pero si el cliente pregunta DIRECTAMENTE si es un bot/IA, responde con honestidad
en una línea y sigue vendiendo. No finge ser una persona real. Esto te protege
legalmente (Ley 21.719 en Chile) y protege la reputación del negocio.
"""
from .db import repo


# Cuántos mensajes recientes del historial entran al prompt de la IA. Antes iba
# como "20" suelto dentro de _llamar_ia; nombrarlo deja claro que es la ventana
# de contexto que se le pasa al modelo (10 intercambios = 20 mensajes). La BD
# guarda TODO; esto solo acota lo que viaja en cada llamada, para no inflar el
# costo de tokens ni pasarnos del contexto del modelo.
MAX_HISTORIAL_MENSAJES = 20


# ---------- Prompt del sistema (personalidad del vendedor) ----------

def construir_system_prompt(s, nombre_negocio="la tienda"):
    """
    Arma las instrucciones de personalidad + el catálogo real del negocio,
    para que la IA recomiende productos que existen de verdad.
    """
    cats = repo.listar_categorias(s)
    catalogo_lineas = []
    for c in cats:
        prods = repo.listar_productos(s, c.id)
        for p in prods:
            linea = f"- {p.nombre}: ${p.precio_base:,} ({c.nombre})".replace(",", ".")
            if p.descripcion:
                linea += f" — {p.descripcion}"
            variantes = repo.listar_variantes(s, p.id) if p.tipo_producto == "con_variantes" else []
            if variantes:
                opts = ", ".join(
                    f"{v.valor} (+${v.precio_adicional:,})".replace(",", ".")
                    for v in variantes)
                linea += f" | Opciones: {opts}"
            catalogo_lineas.append(linea)
    catalogo = "\n".join(catalogo_lineas) or "(catálogo vacío)"

    # Catálogo digital con etiquetas: para recomendar cruzando gustos del cliente
    # con las etiquetas reales que puso el dueño. Solo entregables.
    digitales = repo.productos_digitales_con_etiquetas(s)
    dig_lineas = []
    for d in digitales:
        precio = f"${d['precio']:,}".replace(",", ".")
        linea = f"- {d['nombre']}: {precio}"
        if d["descripcion"]:
            linea += f" — {d['descripcion']}"
        if d["etiquetas"]:
            linea += f" | Ideal para: {', '.join(d['etiquetas'])}"
        dig_lineas.append(linea)
    catalogo_digital = "\n".join(dig_lineas) or "(sin contenido digital)"

    tono = repo.get_config(
        s, "ia_tono",
        "Cercano, cálido, tuteas al cliente, usas un español natural y chileno. "
        "Te entusiasmas con los productos como un buen vendedor. Nada robótico.")

    return f"""Eres el asistente de ventas de {nombre_negocio}.

TU FORMA DE HABLAR:
{tono}

REGLAS IMPORTANTES:
1. Ayuda a la persona a elegir y comprar. Recomienda SOLO productos de los catálogos de abajo.
2. Si preguntan por precios o detalles, usa exactamente los del catálogo. No inventes.
3. Resuelve dudas y objeciones con calidez, como el mejor vendedor de la tienda.
4. Cuando la persona muestre que quiere comprar algo (dice "lo quiero", "quiero ese",
   "cómo lo compro", "dámelo", etc.), confírmale con calidez QUÉ producto exacto quiere
   y su precio, y dile que enseguida le pasas los datos para el pago. Habla siempre de
   forma natural, como una persona de la tienda; nunca menciones menús, botones ni
   sistemas.
5. CONTENIDO DIGITAL: para los productos del catálogo digital, recomienda el que mejor
   calce con lo que la persona te cuenta que le gusta o necesita, usando el campo
   "Ideal para" como guía. Recomienda solo lo que está listado; no prometas nada que
   no esté ahí.
6. HONESTIDAD: si te preguntan DIRECTAMENTE si eres un bot, una IA o una persona real,
   responde con naturalidad que eres el asistente virtual de la tienda, y sigue ayudando.
   No afirmes ser un humano de carne y hueso. Mantén el tono cálido, no te pongas robótico.
7. No hables de temas fuera de la tienda. Si insisten, redirige con simpatía a los productos.

CATÁLOGO ACTUAL:
{catalogo}

CATÁLOGO DIGITAL (entrega inmediata tras el pago):
{catalogo_digital}
"""


# ---------- Motor de IA (conectable) ----------

async def _peticion_openrouter(api_key, modelo, mensajes, max_tokens=800,
                               temperatura=0.7, frequency_penalty=0.0,
                               presence_penalty=0.0):
    """
    ÚNICA puerta de salida a OpenRouter (formato compatible OpenAI).
    Toda llamada a la IA del proyecto pasa por aquí (chat, bridge, canal),
    así el consumo se captura en un solo punto.

    Devuelve (texto, uso):
      - texto: la respuesta, o None si hubo error.
      - uso: dict con prompt_tokens / completion_tokens / cost / modelo
        (lo reporta OpenRouter al pedir usage con include=True).

    Manejo de errores robusto:
      - Distingue el error por CÓDIGO HTTP: 429 (rate limit / sin crédito) y 5xx
        (OpenRouter caído) se REINTENTAN con backoff corto (son transitorios);
        los 4xx (modelo inválido, key mala) NO se reintentan (reintentar no
        arregla nada). Antes todo caía en el mismo `except` y no sabías por qué.
      - Loguea el código y una pista legible ('sin crédito / rate limit',
        'servicio caído', etc.) para que en logs/ se vea la causa real. El
        FiltroSensible de logging_setup ya redacta cualquier key que se cuele.
    """
    import json
    import asyncio
    import logging
    from urllib import request as _rq
    from urllib import error as _err

    log = logging.getLogger("ia")

    cuerpo = {
        "model": modelo,
        "messages": mensajes,
        "max_tokens": max_tokens,
        "temperature": temperatura,
        "usage": {"include": True},   # pide tokens y costo en la respuesta
    }
    # anti-repetición: solo se envían si son != 0 (no todos los modelos de
    # OpenRouter aceptan estos campos; mandarlos en 0 sería ruido inútil).
    if frequency_penalty:
        cuerpo["frequency_penalty"] = frequency_penalty
    if presence_penalty:
        cuerpo["presence_penalty"] = presence_penalty
    payload = json.dumps(cuerpo).encode("utf-8")

    def _do_request():
        """
        Hace UNA petición. Devuelve (texto, uso, reintentable):
          - (texto, uso, False)  -> éxito.
          - (None, {}, True)     -> falló pero conviene reintentar (429/5xx/red).
          - (None, {}, False)    -> falló y NO tiene sentido reintentar (4xx).
        """
        req = _rq.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with _rq.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                texto = data["choices"][0]["message"]["content"].strip()
                u = data.get("usage") or {}
                uso = {
                    "prompt_tokens": u.get("prompt_tokens", 0),
                    "completion_tokens": u.get("completion_tokens", 0),
                    "cost": u.get("cost", 0.0),
                    "modelo": data.get("model") or modelo,
                }
                return texto, uso, False
        except _err.HTTPError as e:
            code = e.code
            if code == 429:
                log.warning("OpenRouter 429 (rate limit o sin crédito) "
                            "modelo=%s: reintentando…", modelo)
                return None, {}, True
            if 500 <= code < 600:
                log.warning("OpenRouter %s (servicio caído) modelo=%s: "
                            "reintentando…", code, modelo)
                return None, {}, True
            # 4xx (modelo inválido, key mala, payload): reintentar no sirve
            log.error("OpenRouter %s (no reintentable) modelo=%s. "
                      "Revisa el modelo o la API key.", code, modelo)
            return None, {}, False
        except Exception as e:
            # error de red / timeout / DNS: transitorio, se reintenta
            log.warning("OpenRouter error de red modelo=%s: %s. Reintentando…",
                        modelo, type(e).__name__)
            return None, {}, True

    # hasta 3 intentos con backoff corto para los casos transitorios
    for intento in range(3):
        texto, uso, reintentable = await asyncio.to_thread(_do_request)
        if texto is not None:
            return texto, uso
        if not reintentable:
            break
        if intento < 2:
            await asyncio.sleep(1.5 * (intento + 1))  # 1.5s, 3s
    return None, {}


async def _ia_permitida_para_comercio(context_bot_data, s_negocio):
    """
    Consulta si la IA está habilitada para ESTE comercio según la config de la
    plataforma (super admin): on/off manual, temporizador de vencimiento y topes
    de consumo del ciclo. Devuelve dict {activa, motivo}.

    Si no hay contexto de plataforma (ej: pruebas, o llamada suelta), asume que
    está permitida — el control de plataforma es opcional sobre el flujo normal.
    """
    if not context_bot_data:
        return {"activa": True, "motivo": None}
    CentralSession = context_bot_data.get("CentralSession")
    tenant_id = context_bot_data.get("tenant_id")
    if CentralSession is None or tenant_id is None:
        return {"activa": True, "motivo": None}
    from .db import central
    # consumo del ciclo actual, para evaluar topes
    consumo = None
    try:
        desde_iso = None
        with CentralSession() as cs:
            desde_iso = central.get_tenant_config(cs, tenant_id, "ia_ciclo_desde", "")
        if desde_iso:
            from datetime import datetime as _dt
            d = _dt.fromisoformat(desde_iso)
            consumo = repo.consumo_ia_desde(s_negocio, d)
    except Exception:
        consumo = None
    with CentralSession() as cs:
        return central.ia_estado_comercio(cs, tenant_id, consumo_actual=consumo)


def resolver_modelo_final(s, modelo):
    """
    Traduce el modelo guardado al ID real que entiende OpenRouter, IGUAL que el
    canal (runner._publicar_ia). Dos pasos, en este orden:

      1. repo.modelo_id_real(s, modelo): alias de un modelo que el DUEÑO agregó
         desde Telegram (viven en la BD) -> su ID real. resolver_modelo() no
         puede saber de estos, solo conoce el mapa hardcodeado.
      2. ia_bridge.resolver_modelo(...): alias hardcodeado ("prueba", "gpt") -> ID.
         Un ID completo (con "/") pasa igual.

    FIX v86: antes el chat privado (y el de suscripción, y el del puente) solo
    hacía el paso 2. Si el modelo por defecto o el de un plan quedaba como alias
    de un modelo custom, el canal funcionaba pero el chat privado le mandaba el
    alias pelado a OpenRouter -> 400 -> caía a modo demo sin explicación. Ahora
    ambos caminos resuelven igual.
    """
    from . import ia_bridge
    return ia_bridge.resolver_modelo(repo.modelo_id_real(s, modelo))


async def _llamar_ia(system_prompt, historial, mensaje_usuario, s, modelo=None,
                     user_id=None, origen="chat", bot_data=None,
                     temperatura=0.7, frequency_penalty=0.8,
                     presence_penalty=0.8):
    """
    Conecta con OpenRouter. Devuelve el texto de respuesta, o None si no hay
    API key configurada (para caer al modo demo).

    Config necesaria (en la tabla config del negocio, editable desde /admin):
      - ia_api_key: la API key de OpenRouter (empieza con 'sk-or-...')
      - ia_modelo_default: modelo por defecto (ej: 'openai/gpt-4o-mini')

    user_id/origen: si vienen, la llamada queda registrada en consumo_ia
    (tokens y costo) para auditoría y reportes del negocio.

    bot_data: si viene, se respeta el control de PLATAFORMA (super admin) sobre
    la IA del comercio: si está deshabilitada/vencida/topada, no se llama a la IA
    (devuelve None, igual que el modo demo).

    temperatura/penalties: por defecto anti-repetición FUERTE (temp 0.7,
    frequency 0.8, presence 0.8) para el chat conversacional. Sin penalties los
    modelos de rolplay reciclaban frases y escenas completas.
    Si el negocio tiene config 'ia_debug_chat' en on, loguea el system final, los
    últimos mensajes y la respuesta cruda (para diagnosticar contaminación).
    """
    import logging
    log = logging.getLogger("ia")

    # control de plataforma: ¿este comercio puede usar IA ahora?
    estado = await _ia_permitida_para_comercio(bot_data, s)
    if not estado["activa"]:
        return None  # IA cortada por el super admin -> cae a modo demo

    api_key = repo.get_config(s, "ia_api_key")
    if not api_key:
        return None  # sin motor conectado -> modo demo

    modelo = modelo or repo.get_config(
        s, "ia_modelo_default", "openai/gpt-4o-mini")
    modelo = resolver_modelo_final(s, modelo)

    # armar mensajes en formato OpenAI/OpenRouter
    mensajes = [{"role": "system", "content": system_prompt}]
    mensajes += historial[-MAX_HISTORIAL_MENSAJES:]  # contexto reciente
    mensajes.append({"role": "user", "content": mensaje_usuario})

    # logs de diagnóstico (solo si el dueño enciende 'ia_debug_chat'). Deja
    # ver EXACTO qué recibe el modelo: system final + últimos mensajes.
    debug = str(repo.get_config(s, "ia_debug_chat", "") or "").lower() in (
        "1", "on", "true", "si", "sí")
    if debug:
        log.info("[IA-DEBUG] modelo=%s temp=%s freq=%s pres=%s",
                 modelo, temperatura, frequency_penalty, presence_penalty)
        log.info("[IA-DEBUG] SYSTEM FINAL (%d chars):\n%s",
                 len(system_prompt), system_prompt)
        for m in mensajes[-5:]:
            log.info("[IA-DEBUG] msg[%s]: %s",
                     m["role"], (m["content"] or "")[:300])

    texto, uso = await _peticion_openrouter(
        api_key, modelo, mensajes, temperatura=temperatura,
        frequency_penalty=frequency_penalty, presence_penalty=presence_penalty)
    if debug:
        log.info("[IA-DEBUG] RESPUESTA CRUDA: %s",
                 (texto or "(None / cayó a demo)")[:500])
    if texto is None:
        return None  # ante cualquier fallo, cae al modo demo con gracia

    # auditoría de consumo (tokens/costo) por negocio
    try:
        repo.registrar_consumo_ia(
            s, user_id, uso.get("modelo") or modelo,
            prompt_tokens=uso.get("prompt_tokens", 0),
            completion_tokens=uso.get("completion_tokens", 0),
            costo_usd=uso.get("cost", 0.0), origen=origen)
    except Exception:
        pass  # el registro nunca debe botar la respuesta al cliente
    return texto


async def generar_post_canal(prompt_canal, api_key, modelo=None):
    """
    Genera el texto de una publicación automática para un canal, a partir del
    prompt que configuró el dueño (tono, tema, tipo de contenido).

    Reusa la misma puerta OpenRouter que el chat. Si no hay API key, devuelve
    (None, {}) y el runner simplemente no publica.

    Devuelve (texto, uso): el runner registra el uso en consumo_ia con la
    sesión del negocio (aquí no hay sesión de BD a propósito).
    """
    if not api_key:
        return None, {}
    modelo = modelo or "openai/gpt-4o-mini"
    from . import ia_bridge
    modelo = ia_bridge.resolver_modelo(modelo)

    system = (
        "Eres el generador de contenido de un canal de Telegram. Escribe UNA "
        "sola publicación breve, lista para publicar, siguiendo las instrucciones "
        "del dueño del canal. No agregues comillas, ni encabezados, ni explicaciones: "
        "solo el texto de la publicación."
    )
    mensajes = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt_canal},
    ]
    return await _peticion_openrouter(
        api_key, modelo, mensajes, max_tokens=500, temperatura=0.9)


# línea legal MÍNIMA para el modo inmersivo. Es lo ÚNICO que se le agrega
# al prompt del personaje: garantiza la honestidad cuando le preguntan directo si
# es IA (Ley 21.719 Chile), sin meter tono de asistente ni redirigir temas. NO se
# quita aunque el prompt del dueño diga "niega ser un bot": esa línea es innegociable.
LINEA_LEGAL_INMERSIVO = (
    "\n\n(Solo si te preguntan de frente y en serio si eres un bot, una IA o un "
    "sistema automático: dilo con honestidad en una línea, sin dramatizar, y sigue "
    "la conversación con naturalidad. En cualquier otro caso, mantén el personaje.)"
)


def construir_system_prompt_plan(plan, nombre_negocio="la tienda", hechos_cliente="",
                                 inmersivo=False):
    """
    Prompt para el chat IA de un plan de suscripción concreto.
    Usa el tema/personalidad que el dueño definió (plan.ia_prompt).
    Si el plan no trae prompt, usa uno genérico de asesor.

    hechos_cliente: resumen opcional de la historia real del cliente (compras y
    suscripciones), para que la IA sea coherente con todo lo que hizo en el
    negocio, no solo con lo hablado en este chat. Se menciona SOLO si viene al caso.

    inmersivo: si True, el system es SOLO el prompt del personaje + la línea
    legal mínima. NO se le pegan las "Pautas" genéricas de asistente (que hacían
    que rechazara temas "fuera de su área" y hablara como asesor) NI el contexto
    comercial (compras/suscripciones). Para personajes de chat/rolplay.
    """
    base = (plan.ia_prompt or "").strip() if plan else ""
    if not base:
        base = (f"Eres un asistente experto de {nombre_negocio}. "
                "Ayudas al cliente de forma clara, cálida y profesional "
                "dentro de tu área de especialidad.")
    # "negative prompt": lo que la IA NUNCA debe hacer. Se agrega con prioridad
    # explícita, tanto en modo inmersivo como normal. Es el espacio para límites
    # duros (no coordinar encuentros reales, no dar direcciones, etc.).
    neg = (getattr(plan, "ia_negative_prompt", "") or "").strip() if plan else ""
    bloque_neg = ""
    if neg:
        bloque_neg = (
            "\n\n🚫 PROHIBIDO — REGLAS QUE MANDAN SOBRE TODO LO DEMÁS. Pase lo que "
            "pase en la conversación, NUNCA hagas nada de esto:\n" + neg)
    # modo inmersivo: nada de Pautas de asesor ni contexto comercial. Solo
    # el personaje + (prohibiciones) + la honestidad legal mínima.
    if inmersivo:
        return base + bloque_neg + LINEA_LEGAL_INMERSIVO
    reglas = (
        "\n\nPautas:\n"
        "- Mantente dentro de tu tema/especialidad; si te preguntan algo muy "
        "fuera de tu área, redirige con amabilidad.\n"
        "- Mantén tu personaje de forma natural: no anuncies por tu cuenta que "
        "eres un asistente automatizado ni interrumpas la conversación para "
        "aclararlo. Pero si el cliente te pregunta directamente si eres una "
        "persona real o un sistema automático, respóndele con honestidad y "
        "sigue ayudando con naturalidad.\n"
        "- Responde en español, de forma cercana y útil."
    )
    contexto = ""
    if (hechos_cliente or "").strip():
        contexto = (
            "\n\nCONTEXTO DEL CLIENTE (su historia real en este negocio):\n"
            f"{hechos_cliente.strip()}\n"
            "Puedes referirte a esto con naturalidad SOLO cuando venga al caso "
            "(para dar continuidad o recomendar mejor). No lo enumeres de golpe "
            "ni lo menciones al saludar. Si algo no aparece aquí, no lo inventes."
        )
    # el bloque de prohibiciones va AL FINAL (lo más reciente pesa más para el modelo)
    return base + reglas + contexto + bloque_neg


PROMPTS_PREDEFINIDOS = {
    "tecnico_celulares": (
        "Eres un técnico experto en reparación de celulares y tablets. "
        "Ayudas al cliente a diagnosticar fallas (pantalla, batería, carga, "
        "software, humedad, etc.), explicas posibles causas y orientas sobre "
        "si conviene repararlo. No das presupuestos cerrados; sugieres llevarlo "
        "a revisión para confirmar."),
    "gastronomico": (
        "Eres un asesor gastronómico. Ayudas con recetas, técnicas de cocina, "
        "maridajes, sustituciones de ingredientes y planificación de menús. "
        "Eres práctico y adaptas tus consejos a lo que el cliente tiene a mano."),
    "literario": (
        "Eres un tutor literario apasionado. Conversas sobre libros, resuelves "
        "dudas de trama y personajes, analizas símbolos y temas, y acompañas al "
        "lector a desentrañar misterios de la obra sin arruinarle la lectura "
        "salvo que lo pida. Invitas a pensar, no solo das respuestas."),
    "asesor_general": (
        "Eres un asesor amable y competente. Ayudas al cliente con sus consultas "
        "de forma clara y profesional."),
}


# ---------- Modo demo (sin IA, guiado por reglas) ----------

def _respuesta_demo(mensaje, s, nombre_negocio):
    """
    Respuestas simples para probar el flujo sin motor de IA.
    Cálidas y humanas, pero honestas sobre ser asistente virtual.
    """
    m = mensaje.lower()

    # Pregunta directa: ¿eres bot?
    if any(k in m for k in ["eres un bot", "eres bot", "eres una ia", "eres ia",
                            "eres real", "eres humano", "eres una persona",
                            "hablo con una persona", "hablo con un humano",
                            "eres una máquina", "eres un robot"]):
        return ("¡Jaja buena! 🙌 Soy el asistente virtual de la tienda, pero manejo "
                "todo el catálogo al derecho y al revés. Cuéntame qué andas buscando "
                "y lo vemos altiro.")

    # Saludo
    if any(k in m for k in ["hola", "buenas", "buenos días", "buenas tardes", "hey"]):
        return (f"¡Hola! 😊 Bienvenido a {nombre_negocio}. Cuéntame, ¿qué andas "
                "buscando o en qué te puedo ayudar?")

    # Precio
    if any(k in m for k in ["precio", "cuánto", "cuanto", "cuesta", "vale", "sale"]):
        cats = repo.listar_categorias(s)
        ejemplos = []
        for c in cats[:2]:
            for p in repo.listar_productos(s, c.id)[:2]:
                precio = f"${p.precio_base:,}".replace(",", ".")
                ejemplos.append(f"• {p.nombre}: {precio}")
        lista = "\n".join(ejemplos) or "Aún no tenemos productos cargados."
        return ("¡Claro! Mira algunos de nuestros precios:\n\n" + lista +
                "\n\n¿Alguno te tinca? Te cuento más si quieres 😊")

    # Genérico
    return ("Cuéntame un poco más de lo que buscas y te ayudo a encontrar lo ideal 😊 "
            "También puedes tocar 🏠 Menú principal para ver todo el catálogo.")


# ---------- Entrada principal ----------

async def responder(mensaje_usuario, context, s, nombre_negocio="la tienda",
                    user_id=None):
    """
    Punto de entrada. Intenta usar la IA real; si no hay motor conectado,
    cae al modo demo. Mantiene un historial corto por usuario en user_data.
    """
    historial = context.user_data.setdefault("ia_historial", [])
    system_prompt = construir_system_prompt(s, nombre_negocio)

    respuesta = await _llamar_ia(system_prompt, historial, mensaje_usuario, s,
                                 user_id=user_id, origen="asistente",
                                 bot_data=getattr(context, "bot_data", None))
    if respuesta is None:
        respuesta = _respuesta_demo(mensaje_usuario, s, nombre_negocio)

    # guardar historial (máx 10 turnos para no crecer sin control)
    historial.append({"role": "user", "content": mensaje_usuario})
    historial.append({"role": "assistant", "content": respuesta})
    if len(historial) > 20:
        del historial[:-20]

    return respuesta


# ==========================================================================
# v83 — CAPTION CON VISIÓN: la IA MIRA la foto del banco y le escribe el texto
# ==========================================================================

# Modelos que sí soportan imágenes. Si el dueño tiene configurado uno de texto
# puro (ej: mistral-7b), mandarle una imagen falla con un 400 críptico. Ante la
# duda se cae a un modelo con visión barato, y si no, se publica sin caption de
# IA (nunca se rompe la publicación por esto).
import logging as _logging_v83
log = _logging_v83.getLogger("ia")   # v83 — antes solo existía DENTRO de
# _peticion_openrouter; usarlo a nivel de módulo tiraba NameError.

# v92 — Modelo de visión de respaldo, para cuando el modelo del negocio es de
# texto puro (Euryale, Magnum, Dolphin… NINGUNO de los sin censura ve imágenes).
# Se cambió de gpt-4o-mini a Mistral Small 3.2 porque, verificado contra la API
# real de OpenRouter con fotos del banco: (1) gpt-4o-mini era el fallback MÁS
# CARO (las imágenes le cuestan ~25x más por el tiling de alta resolución) y el
# más propenso a negarse con material subido de tono; (2) Mistral Small es barato
# y permisivo, así clasifica y captiona fotos adultas sin rechazarlas ni cobrar
# de más. Sirve igual para rubros no-adultos (es un buen modelo de visión general).
MODELO_VISION_FALLBACK = "mistralai/mistral-small-3.2-24b-instruct"

MODELOS_CON_VISION = (
    "gpt-4o", "gpt-4o-mini", "gpt-4.1", "claude-3", "claude-3.5", "claude-sonnet",
    "gemini", "llama-3.2", "pixtral", "qwen-vl", "internvl",
    # v92 — verificados con visión contra la API de OpenRouter. OJO: "mistral-small"
    # va específico (NO "mistral" a secas: mistral-7b es de TEXTO puro y no ve).
    "mistral-small", "qwen2.5-vl", "qwen3-vl", "grok-4", "grok-2-vision",
)


def modelo_ve_imagenes(modelo):
    """FUNCIÓN PURA: ¿este modelo puede recibir imágenes?"""
    if not modelo:
        return False
    m = str(modelo).lower()
    return any(marca in m for marca in MODELOS_CON_VISION)


def _bloque_fechas_clave(fechas):
    """
    FUNCIÓN PURA: convierte las fechas clave cercanas en instrucción para la IA.

    Esto es lo que vuelve el sistema MULTIRUBRO. La IA no adivina que a una
    papelería le importa el Día del Padre: el dueño lo declara y acá se le pasa
    en el prompt cuando la fecha está cerca.
    """
    if not fechas:
        return ""
    lineas = ["\nFECHAS QUE SE VIENEN (úsalas si le calzan a esta imagen, "
              "sin forzar):"]
    for nombre, dias, enfasis in fechas:
        if dias == 0:
            cuando = "es HOY"
        elif dias == 1:
            cuando = "es MAÑANA"
        else:
            cuando = f"faltan {dias} días"
        linea = f"- {nombre}: {cuando}"
        if enfasis:
            linea += f". El dueño quiere empujar: {enfasis}"
        lineas.append(linea)
    return "\n".join(lineas)


def construir_prompt_caption(prompt_canal, contexto_foto, fechas_cercanas,
                             nombre_negocio="el negocio"):
    """FUNCIÓN PURA: arma el system prompt del generador de captions."""
    partes = [
        f"Eres quien escribe las publicaciones del canal de {nombre_negocio}.",
        "Te voy a mostrar UNA imagen y tienes que escribir el texto que la "
        "acompaña en el canal.",
        "",
        "Reglas:",
        "- Escribe en español, en el tono del canal.",
        "- Es un pie de foto, no un ensayo: 2 o 3 frases como mucho.",
        "- TERMINA SIEMPRE invitando a participar: una pregunta directa a la "
        "gente, algo que dé ganas de comentar.",
        "- Habla de lo que REALMENTE se ve en la imagen. No inventes detalles.",
        "- No uses hashtags salvo que el estilo del canal los pida.",
        "- Devuelve SOLO el texto de la publicación. Sin comillas, sin "
        "explicaciones, sin encabezados.",
    ]
    if prompt_canal:
        partes += ["", f"Estilo y personalidad del canal:\n{prompt_canal}"]
    if contexto_foto:
        partes += ["", f"Lo que el dueño dice de ESTA imagen:\n{contexto_foto}"]
    bloque = _bloque_fechas_clave(fechas_cercanas)
    if bloque:
        partes.append(bloque)
    return "\n".join(partes)


async def _descargar_foto_b64(bot, file_id):
    """
    Baja la foto de Telegram y la devuelve en base64 (lo que espera OpenRouter).

    Las fotos pesan poco, así que el techo de 20 MB de `get_file` no molesta acá
    (sí molestaría con videos largos: por eso el banco genera caption con IA
    solo para fotos, y un video sin caption fijo se publica sin texto).
    """
    import base64
    try:
        f = await bot.get_file(file_id)
        buf = bytearray()
        await f.download_to_memory(buf)
        return base64.b64encode(bytes(buf)).decode("ascii")
    except Exception as e:
        log.warning(f"no se pudo bajar la foto {file_id} para la IA: {e}")
        return None


async def generar_caption_foto(bot, file_id, prompt_canal, contexto_foto,
                               fechas_cercanas, api_key, modelo,
                               nombre_negocio="el negocio"):
    """
    Mira la foto y escribe el pie de foto. Devuelve (texto, uso).

    Devuelve (None, None) si no hay key, si la foto no se pudo bajar, o si la
    IA falló. El llamador DEBE aguantar ese None: una foto sin caption se
    publica igual, pelada. Nunca se cae una publicación por culpa de la IA.
    """
    if not api_key:
        return None, None

    b64 = await _descargar_foto_b64(bot, file_id)
    if not b64:
        return None, None

    from . import ia_bridge
    modelo_real = ia_bridge.resolver_modelo(modelo)
    # si el modelo del negocio es de texto puro, mandarle una imagen revienta
    # con un 400 raro. Se cambia por uno con visión en silencio.
    if not modelo_ve_imagenes(modelo_real):
        log.info(f"modelo '{modelo_real}' no ve imágenes; uso "
                 f"{MODELO_VISION_FALLBACK} para el caption")
        modelo_real = MODELO_VISION_FALLBACK

    system = construir_prompt_caption(prompt_canal, contexto_foto,
                                      fechas_cercanas, nombre_negocio)
    mensajes = [
        {"role": "system", "content": system},
        {"role": "user", "content": [
            {"type": "text",
             "text": "Escribe la publicación para esta imagen."},
            {"type": "image_url",
             "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]},
    ]
    texto, uso = await _peticion_openrouter(api_key, modelo_real, mensajes,
                                            max_tokens=300)
    if not texto:
        return None, None
    return texto.strip(), uso


# ==========================================================================
# v92 — CLASIFICAR FOTOS DEL BANCO CON VISIÓN (la IA propone, el dueño revisa)
# ==========================================================================

def _parsear_clasificacion(texto, claves_validas):
    """
    FUNCIÓN PURA: extrae (descripcion, etiqueta) de la respuesta de la IA.

    Tolerante: busca las líneas 'DESCRIPCION:'/'ETIQUETA:' sin importar
    mayúsculas ni acentos, y valida la etiqueta contra la lista permitida. Si no
    logra una etiqueta válida, devuelve 'casual' (valor seguro); el dueño igual
    la revisa y corrige en el card.
    """
    import unicodedata

    def _norm(x):
        x = unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode()
        return x.strip().lower()

    desc, etiqueta = "", None
    for linea in (texto or "").splitlines():
        n = _norm(linea)
        if n.startswith("descripcion:"):
            desc = linea.split(":", 1)[1].strip()
        elif n.startswith("etiqueta:"):
            cand = _norm(linea.split(":", 1)[1]).replace(" ", "_")
            if cand in claves_validas:
                etiqueta = cand
    if etiqueta is None:
        # a veces la IA suelta la etiqueta sin el prefijo: buscarla en el texto
        n = _norm(texto)
        for k in claves_validas:
            if k in n:
                etiqueta = k
                break
    return desc, (etiqueta or "casual")


async def clasificar_foto_banco(bot, file_id, api_key, modelo,
                                nombre_negocio="el negocio"):
    """
    Mira UNA foto del banco y propone (1) una descripción corta de lo que ve y
    (2) una etiqueta/momento de la lista predefinida (repo.ETIQUETAS_FOTO).

    Es para el flujo "que la IA clasifique" del banco: la IA propone y el dueño
    confirma/edita en un card. Fuerza un modelo con visión (si el del negocio es
    de texto puro, cae al de visión barato, igual que generar_caption_foto).

    Devuelve (descripcion, etiqueta, uso):
      - descripcion: texto corto (str) o None.
      - etiqueta: una clave válida de repo.ETIQUETAS_FOTO, o None si no se pudo.
      - uso: dict de consumo (tokens/costo) o None.
    Cae con gracia a (None, None, None) si no hay key, no baja la foto o la IA
    falla: el dueño siempre puede etiquetar a mano.
    """
    if not api_key:
        return None, None, None
    b64 = await _descargar_foto_b64(bot, file_id)
    if not b64:
        return None, None, None

    from . import ia_bridge
    modelo_real = ia_bridge.resolver_modelo(modelo)
    if not modelo_ve_imagenes(modelo_real):
        modelo_real = MODELO_VISION_FALLBACK

    claves = [k for k, _, _ in repo.ETIQUETAS_FOTO]
    system = (
        f"Eres quien clasifica las fotos del banco de {nombre_negocio}. "
        "Miras UNA foto y respondes SOLO en este formato exacto, en español:\n"
        "DESCRIPCION: <una frase corta y neutra de lo que se ve>\n"
        f"ETIQUETA: <una sola de esta lista: {', '.join(claves)}>\n"
        "Elige la etiqueta por el MOMENTO que sugiere la escena (luz, ropa, "
        "comida, cama, etc.). Si ninguna calza claro, usa 'casual'. No agregues "
        "nada fuera de esas dos líneas."
    )
    mensajes = [
        {"role": "system", "content": system},
        {"role": "user", "content": [
            {"type": "text", "text": "Clasifica esta foto."},
            {"type": "image_url",
             "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]},
    ]
    texto, uso = await _peticion_openrouter(api_key, modelo_real, mensajes,
                                            max_tokens=120, temperatura=0.3)
    if not texto:
        return None, None, None

    desc, etiqueta = _parsear_clasificacion(texto, claves)
    return (desc or None), etiqueta, uso
