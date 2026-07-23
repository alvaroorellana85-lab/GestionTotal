"""
Middleware de verificación de mayoría de edad.

Un TypeHandler en group -1 ve TODOS los updates ANTES que cualquier otro
handler (eso es un "middleware" en python-telegram-bot). Si el negocio tiene
activada la verificación (config 'verificacion_edad', ON por defecto) y el
usuario todavía no confirmó ser mayor de 18, se le muestra el aviso con un
botón de confirmación y se corta la propagación con ApplicationHandlerStop:
ningún handler de tienda/admin llega a ejecutarse.

El flag persiste en la tabla usuarios (edad_verificada + fecha), así que se
pregunta UNA sola vez por negocio y sobrevive a reinicios del bot.

Notas de diseño:
  - Solo aplica en chats privados (en canales/grupos publica el bot, no hay
    un "usuario navegando").
  - El admin del negocio no pasa por el gate (está configurando su tienda).
  - El aviso es editable por negocio (config 'texto_verificacion_edad').
  - El dueño puede apagarlo desde /admin → ⚙️ → 🔞 Verificación de edad,
    para rubros donde no aplique.
"""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, TypeHandler, CallbackQueryHandler, ApplicationHandlerStop,
)
from .db import repo

CB_CONFIRMAR = "edad_ok"

AVISO_DEFAULT = (
    "🔞 Antes de continuar: este servicio es solo para mayores de 18 años.\n\n"
    "Confirma que eres mayor de edad para entrar.")


def _activa(s, context_bot_data=None):
    """
    ¿El gate está encendido para este negocio? ON por defecto.

    Delega en repo.gate_edad_activo para que el middleware (chats privados) y el
    control de ingreso a los grupos (runner._on_join_request) nunca puedan
    discrepar entre sí sobre si la puerta está abierta o cerrada.

    v73 — además respeta el permiso de plataforma feat_verificacion_edad: si el
    super admin no le dio el permiso a este negocio, el gate no aplica aunque
    el dueño lo tenga prendido en su propio panel.
    """
    if not repo.gate_edad_activo(s):
        return False
    if context_bot_data:
        CentralSession = context_bot_data.get("CentralSession")
        tenant_id = context_bot_data.get("tenant_id")
        if CentralSession is not None and tenant_id is not None:
            from .db import central
            try:
                with CentralSession() as cs:
                    if not central.feature_habilitada(
                            cs, tenant_id, "feat_verificacion_edad"):
                        return False
            except Exception:
                pass
    return True


async def middleware_edad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Corre antes de todo. Deja pasar o muestra el gate y corta."""
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None:
        return
    if chat.type != "private":
        return  # canales/grupos: el gate individual no aplica
    if user.id == context.bot_data.get("admin_id"):
        return  # el dueño configura su tienda sin gate

    # el botón de confirmación tiene que poder llegar a su handler
    q = update.callback_query
    if q is not None and q.data == CB_CONFIRMAR:
        return

    with context.bot_data["Session"]() as s:
        if not _activa(s, context.bot_data):
            return
        if repo.edad_verificada(s, user.id):
            return
        aviso = repo.get_config(s, "texto_verificacion_edad", AVISO_DEFAULT)

    kb = InlineKeyboardMarkup([[InlineKeyboardButton(
        "✅ Confirmo que soy mayor de 18", callback_data=CB_CONFIRMAR)]])
    try:
        if update.message is not None:
            await update.message.reply_text(aviso, reply_markup=kb)
        elif q is not None:
            await q.answer()
            await q.message.reply_text(aviso, reply_markup=kb)
    except Exception:
        pass
    # cortar: nada más procesa este update
    raise ApplicationHandlerStop


async def confirmar_edad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El usuario tocó el botón: persistir el flag y dejarlo entrar."""
    q = update.callback_query
    user = update.effective_user
    with context.bot_data["Session"]() as s:
        repo.marcar_edad_verificada(s, user.id, user.username, user.full_name)
    await q.answer("¡Listo! Bienvenido.")
    try:
        await q.edit_message_text(
            "✅ Verificación lista. Escribe /start para entrar. ¡Bienvenido!")
    except Exception:
        pass
    # v59 — ¿tenía alguna solicitud de ingreso a un grupo esperando por esto?
    # Si pagó y solo le faltaba confirmar la edad, ahora se le abre la puerta
    # sola: no tiene que volver a pedir entrar.
    await _aprobar_solicitudes_en_espera(context, user.id)


async def _aprobar_solicitudes_en_espera(context, user_id):
    """
    Aprueba las solicitudes de ingreso que quedaron pendientes por falta de
    confirmación de edad. Solo aprueba si el cliente TIENE la suscripción
    activa a ese grupo: confirmar la edad no regala el acceso, solo levanta
    la última barrera al que ya pagó.
    """
    with context.bot_data["Session"]() as s:
        pendientes = repo.solicitudes_pendientes_de(s, user_id)
    for sol_id, chat_id, canal_id in pendientes:
        with context.bot_data["Session"]() as s:
            tiene_sub = bool(
                canal_id is not None
                and repo.suscripcion_activa_para_canal(s, user_id, canal_id))
        if not tiene_sub:
            # no pagó (o se le venció mientras esperaba): la solicitud se
            # descarta, no se aprueba nada.
            with context.bot_data["Session"]() as s:
                repo.marcar_solicitud_resuelta(s, sol_id)
            continue
        try:
            await context.bot.approve_chat_join_request(
                chat_id=int(chat_id), user_id=user_id)
            with context.bot_data["Session"]() as s:
                repo.marcar_solicitud_resuelta(s, sol_id)
            await context.bot.send_message(
                chat_id=user_id,
                text="🚪 Listo, ya tienes acceso al grupo. ¡Que lo disfrutes!")
        except Exception:
            # la solicitud pudo expirar o el bot perdió permisos: NO se marca
            # resuelta, para poder reintentar. Falla cerrado, no abierto.
            pass


def register(app):
    """
    Engancha el middleware. Llamar ANTES de registrar los demás handlers para
    que el botón de confirmación (group 0) gane su lugar en el orden.
    """
    app.add_handler(TypeHandler(Update, middleware_edad), group=-1)
    app.add_handler(CallbackQueryHandler(
        confirmar_edad, pattern=f"^{CB_CONFIRMAR}$"))
