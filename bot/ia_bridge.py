"""
Puente entre los códigos de sesión (ABBY-XXXXXXXX / PA-XXXXXXXX / etc.) y la
capa de IA del bot.

DISEÑO GENÉRICO (importante): este puente NO asume ningún rubro. Solo recibe un
código, lo valida contra la BD del negocio, ubica el plan asociado y enruta el
mensaje a la IA usando el prompt que el dueño configuró para ese plan. Sirve
igual para servicio técnico, gastronomía, asesoría, o cualquier otro rubro,
porque toda la personalidad vive en `plan.ia_prompt`, editable desde /admin.

Reusa `_llamar_ia` y `construir_system_prompt_plan` de ia_asistente: no reinventa
la llamada a OpenRouter. Si no hay API key configurada, cae con gracia a un
modo demo, igual que el resto del bot.
"""
from .db import repo
from . import ia_asistente


# ---------- MAPEO DE MODELOS (nombre amigable -> ID real de OpenRouter) ----------
# El dueño puede escribir un alias corto en el panel (ej: "prueba", "gpt", "dolphin")
# en vez del ID largo y difícil de recordar de OpenRouter. Este diccionario traduce
# esos alias al identificador real que espera la API. Es opcional: si el dueño pega
# directamente un ID válido (algo con "/"), se usa tal cual sin traducir.
#
# Para agregar un alias nuevo, basta con sumar una línea aquí. Las claves se
# comparan en minúsculas y sin espacios sobrantes.
MAPA_MODELOS = {
    # "prueba" ahora apunta a un modelo de PAGO barato (no :free): los modelos
    # :free de OpenRouter tiran 429 Too Many Requests si la cuenta no tiene
    # crédito cargado, y ese era el primer tropiezo típico. gpt-4o-mini cuesta
    # centavos y responde siempre. Los alias :free siguen disponibles abajo para
    # quien SÍ tenga crédito y quiera usarlos a propósito.
    "prueba": "openai/gpt-4o-mini",
    "dolphin": "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
    "gpt": "openai/gpt-4o-mini",
    "gpt-4o-mini": "openai/gpt-4o-mini",
    "gpt-4o": "openai/gpt-4o",
    "llama": "meta-llama/llama-3.1-8b-instruct",
    "gemini": "google/gemini-flash-1.5",
    "claude": "anthropic/claude-3.5-haiku",
    "mistral": "mistralai/mistral-7b-instruct:free",
}

# ID por defecto si el negocio no configuró ningún modelo.
MODELO_POR_DEFECTO = "openai/gpt-4o-mini"


def resolver_modelo(nombre):
    """
    Traduce el nombre de modelo guardado en la BD al ID real de OpenRouter.

    Reglas (en orden):
      1. Si viene vacío/None -> usa el modelo por defecto.
      2. Si ya parece un ID de OpenRouter (contiene "/") -> se usa tal cual,
         para no romper a quien pega el identificador completo.
      3. Si es un alias conocido del MAPA_MODELOS -> se traduce.
      4. Si no matchea nada -> se usa tal cual (por si es un ID nuevo que aún no
         está en el mapa) y que OpenRouter valide.
    """
    if not nombre or not str(nombre).strip():
        return MODELO_POR_DEFECTO
    limpio = str(nombre).strip()
    if "/" in limpio:
        return limpio  # ya es un ID de OpenRouter
    alias = limpio.lower()
    if alias in MAPA_MODELOS:
        return MAPA_MODELOS[alias]
    return limpio  # se deja pasar; si es inválido, OpenRouter responderá el error


# Resultados posibles del puente, para que quien lo llame reaccione claro.
CODIGO_INVALIDO = "codigo_invalido"
SIN_PLAN = "sin_plan"
OK = "ok"


def _historial_de(context, codigo):
    """
    DEPRECADO: el historial ahora es persistente en la BD (repo.cargar_historial_chat
    / repo.guardar_mensaje_chat), no en user_data. Se mantiene la firma vacía por
    compatibilidad si algo externo la llamara, pero ya no se usa en el flujo.
    """
    return []


async def atender_por_codigo(s, codigo, mensaje, context,
                             nombre_negocio="la tienda", user_id=None):
    """
    Punto de entrada del puente.

    Parámetros:
      - s: session de BD del negocio (ya abierta por quien llama).
      - codigo: el texto del código de sesión que presenta el cliente.
      - mensaje: lo que escribió el cliente.
      - context: el context de python-telegram-bot.
      - nombre_negocio: nombre para personalizar el prompt.
      - user_id: el usuario REAL de Telegram que está chateando. En el primer
        canje, el código se re-liga a este usuario (antes quedaba atado a quien
        lo generó — típicamente el admin — y los historiales de clientes
        distintos se mezclaban bajo el mismo user_id).

    Devuelve una tupla (estado, respuesta):
      - (CODIGO_INVALIDO, mensaje_de_error) si el código no existe o está revocado.
      - (SIN_PLAN, respuesta) si el código es válido pero no tiene plan/IA asociada
        (igual responde, con un asesor genérico, para no dejar al cliente colgado).
      - (OK, respuesta) en el caso normal.

    El código se marca como usado en el primer mensaje, pero sigue funcionando
    después: así el dueño sabe que ya se activó sin cortar la conversación.
    """
    cod = repo.validar_codigo_sesion(s, codigo)
    if not cod:
        return (CODIGO_INVALIDO,
                "Ese código no es válido o ya no está activo. "
                "Revisa que lo hayas escrito bien.")

    # re-ligar al usuario real en el PRIMER uso (memoria e historial correctos)
    if user_id and not cod.usado and cod.user_id != user_id:
        repo.get_or_create_usuario(s, user_id)
        cod.user_id = user_id
        s.commit()

    # marcar como usado (solo la primera vez registra la fecha)
    repo.marcar_sesion_usada(s, codigo)

    # el dueño del chat: el usuario real si lo conocemos; si no, el del código
    uid = user_id or cod.user_id

    # ubicar el plan asociado para tomar su personalidad/prompt
    plan = repo.get_plan(s, cod.plan_id) if cod.plan_id else None

    # contexto real del cliente: hechos (compras + suscripciones) para que la IA
    # sea coherente con toda su historia, no solo con este chat.
    hechos = repo.resumen_hechos_cliente(s, uid)
    system_prompt = ia_asistente.construir_system_prompt_plan(
        plan, nombre_negocio, hechos_cliente=hechos)

    # historial persistente del cliente (memoria entre sesiones), desde la BD.
    historial = repo.cargar_historial_chat(s, uid)

    # modelo específico del plan si lo tiene; si no, el default del negocio
    modelo = getattr(plan, "ia_modelo", None) if plan else None

    respuesta = await ia_asistente._llamar_ia(
        system_prompt, historial, mensaje, s, modelo=modelo,
        user_id=uid, origen="bridge",
        bot_data=getattr(context, "bot_data", None) if context else None)

    # sin API key o error -> modo demo con gracia, igual que el resto del bot
    if respuesta is None:
        respuesta = _respuesta_demo_puente(mensaje, plan, nombre_negocio)

    # persistir el intercambio en la BD (memoria que sobrevive al reinicio)
    repo.guardar_mensaje_chat(s, uid, "user", mensaje,
                              codigo_sesion=cod.codigo, plan_id=cod.plan_id)
    repo.guardar_mensaje_chat(s, uid, "assistant", respuesta,
                              codigo_sesion=cod.codigo, plan_id=cod.plan_id)

    estado = OK if plan else SIN_PLAN
    return (estado, respuesta)


def _respuesta_demo_puente(mensaje, plan, nombre_negocio):
    """
    Respuesta de respaldo cuando no hay motor de IA conectado. Genérica y
    honesta: sirve para probar el flujo completo sin pagar API, en cualquier
    rubro. No finge ser humano si le preguntan directo.
    """
    m = (mensaje or "").lower()

    # honestidad ante pregunta directa (protección legal, Ley 21.719 Chile)
    if any(k in m for k in ["eres un bot", "eres bot", "eres una ia", "eres ia",
                            "eres real", "eres humano", "eres una persona",
                            "hablo con una persona", "hablo con un humano",
                            "eres una máquina", "eres un robot"]):
        return ("Soy el asistente virtual de este servicio. Cuéntame en qué "
                "necesitas ayuda y lo vemos.")

    tema = ""
    if plan and (plan.ia_prompt or "").strip():
        tema = " sobre este servicio"

    return (f"¡Hola! Estoy aquí para ayudarte{tema}. "
            "Cuéntame un poco más de lo que necesitas y seguimos. 😊")
