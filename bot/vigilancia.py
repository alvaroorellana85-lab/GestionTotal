"""
Vigilancia automática de canales y grupos (moderación).

EL PROBLEMA QUE RESUELVE
------------------------
Cuando activas los comentarios de un canal de difusión, Telegram crea/enlaza un
grupo de discusión. Ese grupo, por muy privado que lo dejes, es semi-abierto por
diseño: cualquiera que llegue al canal puede colarse a comentar. Resultado:
spam, y publicidad de OTROS canales dentro del tuyo.

Este módulo pone al bot a vigilar en tiempo real:
  - borra enlaces y publicidad de otros canales apenas se publican,
  - borra reenvíos de otros canales (por donde llega casi todo el spam),
  - filtra palabras prohibidas que define el dueño,
  - frena el flood (muchos mensajes en pocos segundos),
  - y en los grupos marcados como CERRADOS, expulsa de inmediato a quien se una.

Sanción por defecto (lo que pidió Alvaro): borrar + advertir, y expulsar al
reincidir. Configurable por canal.

TRES PROTECCIONES QUE VAN SIEMPRE PUESTAS (para no dispararse en el pie)
-----------------------------------------------------------------------
1. Nunca toca a los ADMINISTRADORES del grupo (ni al dueño del negocio).
2. Nunca borra los POSTS DEL PROPIO CANAL. En un grupo de comentarios, cada post
   del canal aparece como un mensaje reenviado automáticamente; un filtro
   ingenuo de "reenvíos" o de "enlaces" se borraría los posts de uno mismo. Se
   detectan por `is_automatic_forward` / `sender_chat` y se dejan pasar.
3. Nunca se toca a sí mismo.

REQUISITOS EN TELEGRAM (sin esto, el bot no puede hacer nada):
  - El bot debe ser ADMIN del grupo/canal, con permiso para BORRAR MENSAJES y
    BLOQUEAR USUARIOS.
  - El PRIVACY MODE del bot debe estar APAGADO en @BotFather (si no, Telegram no
    le entrega los mensajes de la gente y no puede filtrar nada).
El panel de /admin le recuerda ambas cosas al dueño.
"""
import time
import asyncio
import logging

from telegram import Update, ChatPermissions
from telegram.ext import (ContextTypes, MessageHandler, filters,
                          ApplicationHandlerStop)

from .db import repo

log = logging.getLogger("vigilancia")

# Ventana de historial de mensajes por usuario que guardamos en memoria para el
# anti-flood. Vive en bot_data (propio de CADA bot, así no se cruzan negocios).
_MAX_MARCAS = 20


async def _avisar_efimero(context, chat_id, texto, segundos=20):
    """
    Manda un aviso al grupo y lo BORRA solo a los N segundos (v48).

    Es efímero por diseño: si el aviso se quedara, el grupo terminaría lleno de
    mensajes del bot, que es justo lo que se quiere evitar. Con segundos=0 el
    aviso queda fijo (el dueño puede elegirlo desde el panel).

    Nunca revienta el flujo: si Telegram no deja mandar o borrar, se loguea y ya.
    """
    if not texto:
        return
    try:
        aviso = await context.bot.send_message(chat_id=chat_id, text=texto)
    except Exception as e:
        log.warning("no se pudo enviar el aviso en %s: %s", chat_id, e)
        return

    if not segundos or segundos <= 0:
        return   # el dueño quiere que el aviso se quede

    async def _borrar_luego():
        try:
            await asyncio.sleep(segundos)
            await context.bot.delete_message(chat_id=chat_id,
                                             message_id=aviso.message_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("no se pudo autoborrar el aviso en %s: %s", chat_id, e)

    # tarea suelta: no bloquea la moderación del resto de los mensajes
    asyncio.create_task(_borrar_luego())


def _marcas_flood(context, canal_id, user_id):
    """Timestamps recientes de un usuario en un canal (para el anti-flood)."""
    store = context.bot_data.setdefault("vig_flood", {})
    return store.setdefault((canal_id, user_id), [])


def _podar_flood(context, ahora, max_entradas=2000, ventana_seg=3600):
    """
    Poda la memoria del anti-flood para que no crezca sin límite en grupos
    grandes: si hay demasiadas entradas, se botan las de usuarios sin actividad
    en la última hora. Barato y suficiente (fix v44).
    """
    store = context.bot_data.get("vig_flood")
    if not store or len(store) <= max_entradas:
        return
    viejas = [k for k, marcas in store.items()
              if not marcas or (ahora - marcas[-1]) > ventana_seg]
    for k in viejas:
        store.pop(k, None)


# ID de la cuenta de servicio de Telegram (@Channel_Bot). Telegram atribuye a
# ESTE id los mensajes enviados "en nombre de un canal" y las firmas anónimas.
# NO es una persona: es el sistema. Si el bot lo confunde con el dueño o con un
# admin, deja pasar cosas que debería moderar.
TELEGRAM_CHANNEL_BOT_ID = 136817688


async def _es_intocable(update, context, user_id):
    """
    True si NO se debe moderar a este usuario: es admin REAL del grupo, es el
    dueño del negocio, o es el propio bot. Ante un error de red al consultar, se
    responde True: mejor dejar pasar un mensaje que echar a un admin por error.

    FIX v53 — EL BUG QUE EXPLICA "NO ME BORRA NADA":
    En un grupo enlazado a un canal, `get_chat_member` devuelve status
    'administrator' para MUCHA gente que no es admin de verdad: los suscriptores
    que comentan quedan asociados al canal, y Telegram los reporta con los
    permisos heredados de éste. El bot preguntaba "¿es admin?", Telegram
    contestaba "sí", y el bot no borraba NADA. Todo el grupo era intocable.

    Ahora no basta con el status: se exige que sea un admin REAL, es decir, que
    tenga permisos propios de moderación (borrar mensajes o restringir usuarios)
    o sea el creador. Un suscriptor que comenta no los tiene; un admin de verdad,
    sí. Y se descarta explícitamente a @Channel_Bot, que no es una persona.
    """
    if user_id is None:
        return True
    if user_id == context.bot.id:
        return True
    if user_id == context.bot_data.get("admin_id"):
        return True   # el dueño del negocio nunca se modera

    # @Channel_Bot: los mensajes "como el canal" ya los filtra _es_post_del_canal
    # (que distingue el canal propio del ajeno). Acá NO se le da pase libre, o
    # cualquiera hablando en nombre de otro canal sería intocable.
    if user_id == TELEGRAM_CHANNEL_BOT_ID:
        return False

    try:
        miembro = await context.bot.get_chat_member(
            chat_id=update.effective_chat.id, user_id=user_id)
    except Exception:
        return True   # si no se puede verificar, no se sanciona

    return _es_admin_real(miembro)


def _es_admin_real(miembro):
    """
    FUNCIÓN PURA: ¿este miembro es admin DE VERDAD, o solo lo parece?

    El creador siempre lo es. Un 'administrator' solo cuenta si tiene permisos
    propios de moderación (borrar mensajes o restringir usuarios). Los
    suscriptores que comentan desde el canal aparecen como 'administrator' pero
    SIN esos permisos: para ellos, esta función devuelve False, y por eso ahora
    sí se moderan.
    """
    if miembro is None:
        return False
    status = getattr(miembro, "status", None)
    if status == "creator":
        return True
    if status != "administrator":
        return False
    return bool(getattr(miembro, "can_delete_messages", False)
                or getattr(miembro, "can_restrict_members", False))


def _es_post_del_canal(msg, chat_id_propio=None):
    """
    True si el mensaje es un post del PROPIO canal reenviado automáticamente al
    grupo de comentarios, o un mensaje del admin anónimo (enviado "como el
    grupo/canal propio"). Estos NUNCA se moderan: son contenido del dueño.

    OJO (hoyo cerrado en v44): antes CUALQUIER sender_chat pasaba libre, y el
    spam típico de publicidad llega justamente como mensaje enviado "en nombre
    de OTRO canal". Ahora solo se respeta el sender_chat cuando es el mismo chat
    (admin anónimo) — los mensajes en nombre de canales AJENOS se moderan como
    cualquier otro.
    """
    if msg is None:
        return False
    if getattr(msg, "is_automatic_forward", False):
        return True
    sc = getattr(msg, "sender_chat", None)
    if sc is not None:
        # admin anónimo del propio grupo: sender_chat == el chat donde se publicó
        propio = chat_id_propio if chat_id_propio is not None else (
            msg.chat.id if getattr(msg, "chat", None) else None)
        if propio is not None and sc.id == propio:
            return True
        return False  # habla "como" OTRO canal: se modera normal (spam típico)
    return False


def _es_reenvio(msg):
    """True si el mensaje viene reenviado desde otro lado (típico del spam)."""
    if msg is None:
        return False
    return bool(
        getattr(msg, "forward_origin", None)
        or getattr(msg, "forward_from", None)
        or getattr(msg, "forward_from_chat", None))


async def _sancionar(update, context, canal, vig, motivo, msg):
    """
    Aplica la sanción configurada para ese canal y deja el registro.

    accion:
      - "borrar"    -> solo borra
      - "advertir"  -> borra, advierte, y expulsa al pasarse de strikes (default)
      - "silenciar" -> borra y silencia
      - "expulsar"  -> borra y expulsa de inmediato
    """
    chat_id = update.effective_chat.id
    user = update.effective_user
    user_id = user.id if user else None
    nombre = (user.full_name if user else None) or str(user_id)
    extracto = (msg.text or msg.caption or "") if msg else ""

    # 1) borrar el mensaje infractor (común a todas las acciones)
    try:
        await msg.delete()
    except Exception as e:
        log.warning("no se pudo borrar el mensaje en %s: %s", chat_id, e)

    accion = (vig.accion or "advertir").strip().lower()
    Session = context.bot_data["Session"]

    # 2) solo borrar
    if accion == "borrar":
        with Session() as s:
            repo.registrar_moderacion(
                s, canal.id, "borrado", user_id=user_id, nombre_usuario=nombre,
                motivo=motivo, extracto=extracto)
        return

    # 3) expulsar de inmediato
    if accion == "expulsar":
        await _expulsar(context, chat_id, user_id)
        with Session() as s:
            repo.registrar_moderacion(
                s, canal.id, "expulsado", user_id=user_id, nombre_usuario=nombre,
                motivo=motivo, extracto=extracto)
        return

    # 4) silenciar (mute) sin expulsar
    if accion == "silenciar":
        await _silenciar(context, chat_id, user_id)
        with Session() as s:
            repo.registrar_moderacion(
                s, canal.id, "silenciado", user_id=user_id, nombre_usuario=nombre,
                motivo=motivo, extracto=extracto)
        return

    # 5) advertir (por defecto): strike, y expulsar si se pasó del límite
    with Session() as s:
        strikes = repo.registrar_advertencia(s, canal.id, user_id)
        tope = vig.max_advertencias or 2
        if strikes > tope:
            await _expulsar(context, chat_id, user_id)
            repo.registrar_moderacion(
                s, canal.id, "expulsado", user_id=user_id, nombre_usuario=nombre,
                motivo=motivo, extracto=extracto)
            repo.limpiar_advertencias(s, canal.id, user_id)
            return
        repo.registrar_moderacion(
            s, canal.id, "advertido", user_id=user_id, nombre_usuario=nombre,
            motivo=motivo, extracto=extracto)

    # avisar en el grupo (mensaje corto, se entiende sin tecnicismos)
    motivos_txt = {
        repo.MOTIVO_ENLACE: "no se permiten enlaces ni publicidad",
        repo.MOTIVO_REENVIO: "no se permiten reenvíos de otros canales",
        repo.MOTIVO_PALABRA: "el mensaje tenía contenido no permitido",
        repo.MOTIVO_FLOOD: "estás enviando mensajes demasiado rápido",
    }
    detalle = motivos_txt.get(motivo, "el mensaje no está permitido")
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(f"⚠️ {nombre}: {detalle}.\n"
                  f"Aviso {strikes} de {tope}. Al siguiente, se te retira del grupo."))
    except Exception:
        pass


async def _expulsar(context, chat_id, user_id):
    """Expulsa a un usuario del grupo/canal. Silencioso ante fallos."""
    if user_id is None:
        return False
    try:
        await context.bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
        return True
    except Exception as e:
        log.warning("no se pudo expulsar a %s de %s: %s", user_id, chat_id, e)
        return False


async def _silenciar(context, chat_id, user_id):
    """Silencia (mute) a un usuario: no puede volver a escribir."""
    if user_id is None:
        return False
    try:
        await context.bot.restrict_chat_member(
            chat_id=chat_id, user_id=user_id,
            permissions=ChatPermissions(can_send_messages=False))
        return True
    except Exception as e:
        log.warning("no se pudo silenciar a %s en %s: %s", user_id, chat_id, e)
        return False


async def moderar_mensaje(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Handler principal: mira CADA mensaje de un grupo vigilado y decide.

    Corre en un `group` aparte para no pisar los demás handlers del bot: si el
    mensaje está limpio, no hace nada y el resto del bot sigue funcionando igual.
    """
    msg = update.effective_message
    chat = update.effective_chat
    if msg is None or chat is None:
        return
    if chat.type not in ("group", "supergroup"):
        return   # los canales puros no reciben mensajes de gente

    # PROTECCIÓN 2: los posts del PROPIO canal jamás se moderan
    if _es_post_del_canal(msg, chat_id_propio=chat.id):
        return

    Session = context.bot_data.get("Session")
    if Session is None:
        return
    with Session() as s:
        canal = repo.get_canal_por_chat_id(s, str(chat.id))
        if not canal or not canal.activo:
            return   # no es un grupo que administremos
        vig = repo.get_vigilancia(s, canal.id)
        if not vig.activa:
            return   # vigilancia apagada para este grupo
        # copiamos lo que necesitamos: la sesión se cierra al salir del with
        cfg = type("V", (), {
            "activa": vig.activa,
            "accion": vig.accion,
            "max_advertencias": vig.max_advertencias,
            "bloquear_enlaces": vig.bloquear_enlaces,
            "bloquear_reenvios": vig.bloquear_reenvios,
            "palabras_prohibidas": vig.palabras_prohibidas,
            "antiflood_mensajes": vig.antiflood_mensajes,
            "antiflood_segundos": vig.antiflood_segundos,
            "solo_comentarios": bool(getattr(vig, "solo_comentarios", False)),
            "aviso_solo_comentarios": repo.texto_aviso_solo_comentarios(vig),
            "aviso_segundos": (vig.aviso_segundos
                               if vig.aviso_segundos is not None else 20),
        })()
        canal_id = canal.id

    texto = msg.text or msg.caption or ""

    # CASO ESPECIAL (hoyo cerrado en v44): mensaje enviado "en nombre de OTRO
    # canal" (sender_chat ajeno). Es el formato favorito de la publicidad de
    # otros canales. No hay un usuario real que advertir: si infringe, se borra
    # y se banea al CANAL ajeno (ban_chat_sender_chat) para que no vuelva.
    sc = getattr(msg, "sender_chat", None)
    if sc is not None and sc.id != chat.id:
        motivo = repo.analizar_mensaje(texto, cfg, es_reenvio=_es_reenvio(msg))
        if motivo is None and (cfg.bloquear_enlaces or cfg.bloquear_reenvios):
            # hablar "como canal" ajeno dentro de un grupo vigilado ya es
            # publicidad en la práctica; si el dueño bloquea enlaces/reenvíos,
            # se trata como reenvío de otro canal.
            motivo = repo.MOTIVO_REENVIO
        if motivo is None:
            return
        try:
            await msg.delete()
        except Exception as e:
            log.warning("no se pudo borrar el post de canal ajeno en %s: %s",
                        chat.id, e)
        try:
            await context.bot.ban_chat_sender_chat(
                chat_id=chat.id, sender_chat_id=sc.id)
        except Exception as e:
            log.warning("no se pudo banear al canal ajeno %s en %s: %s",
                        sc.id, chat.id, e)
        with Session() as s:
            repo.registrar_moderacion(
                s, canal_id, "expulsado", user_id=None,
                nombre_usuario=(sc.title or str(sc.id)),
                motivo=motivo, extracto=texto)
        return True   # actuó: el mensaje ya no existe

    user = update.effective_user
    user_id = user.id if user else None

    # PROTECCIÓN 1: admins y dueño nunca se moderan
    if await _es_intocable(update, context, user_id):
        return

    # ---- SOLO COMENTARIOS (v48) ----
    # El grupo enlazado sirve para comentar los posts del canal, NO como sala de
    # chat. Un comentario legítimo llega como respuesta al post reenviado
    # automáticamente; un "hola" suelto no responde a nada. Se borra el suelto y
    # se avisa (aviso editable, y efímero para no ensuciar el hilo).
    if cfg.solo_comentarios:
        respuesta_a = getattr(msg, "reply_to_message", None)
        es_comentario = repo.es_comentario_de_post(
            es_respuesta=respuesta_a is not None,
            responde_a_post_del_canal=bool(
                respuesta_a is not None
                and getattr(respuesta_a, "is_automatic_forward", False)))
        if not es_comentario:
            try:
                await msg.delete()
            except Exception as e:
                log.warning("no se pudo borrar el chat suelto en %s: %s",
                            chat.id, e)
            await _avisar_efimero(context, chat.id,
                                  cfg.aviso_solo_comentarios,
                                  cfg.aviso_segundos)
            with Session() as s:
                repo.registrar_moderacion(
                    s, canal_id, "borrado", user_id=user_id,
                    nombre_usuario=(user.full_name if user else None),
                    motivo=repo.MOTIVO_CHAT_SUELTO, extracto=texto)
            return True   # ya se resolvió: no se evalúan las demás reglas

    # 1) reglas de contenido (función pura, la misma que prueba el smoke test)
    motivo = repo.analizar_mensaje(texto, cfg, es_reenvio=_es_reenvio(msg))

    # 2) anti-flood (depende del tiempo, va aparte)
    if motivo is None and cfg.antiflood_mensajes:
        ahora = time.time()
        marcas = _marcas_flood(context, canal_id, user_id)
        marcas.append(ahora)
        del marcas[:-_MAX_MARCAS]   # no crecer sin control
        _podar_flood(context, ahora)  # poda global: la memoria no crece infinita
        if repo.flood_detectado(marcas, ahora, cfg.antiflood_mensajes,
                                cfg.antiflood_segundos or 10):
            motivo = repo.MOTIVO_FLOOD
            marcas.clear()   # ya se sancionó, se reinicia el conteo

    if motivo is None:
        return   # mensaje limpio: no se hace nada

    # recuperamos el canal real para sancionar con la config fresca
    with Session() as s:
        canal = repo.get_canal(s, canal_id)
        vig = repo.get_vigilancia(s, canal_id)
        await _sancionar(update, context, canal, vig, motivo, msg)
    return True   # actuó: el mensaje infractor fue borrado


async def moderar_ingreso(update, context, canal_id, user_id, nombre):
    """
    Se llama cuando alguien SE UNE a un grupo/canal vigilado.

    Dos cosas, en este orden:

    1) Si el grupo está marcado como CERRADO ("acá no entra nadie"), lo expulsa
       de inmediato y se acabó.

    2) v76 — Si el grupo es de SOLO COMENTARIOS y está activado `avisar_al_entrar`,
       se le manda el aviso apenas entra, sin esperar a que meta la pata.
       Reportado por Álvaro (grupo de comentarios de PapelArte): antes el aviso
       solo aparecía DESPUÉS de que el recién llegado escribía algo suelto y se
       lo borraban — o sea, se enteraba de la regla recién cuando ya la había
       roto. Mejor decírselo al entrar.

       Va al GRUPO, no por privado: el que entra al grupo de comentarios de un
       canal puede no haberle hablado NUNCA al bot, y Telegram no deja que un
       bot le escriba primero a alguien que no lo inició. En el grupo siempre
       funciona.

       Es efímero (se autoborra), si no el grupo se llena de mensajes del bot,
       que es justo lo que este grupo quiere evitar.

    La llama el runner desde su handler de chat_member (que ya existía para las
    métricas de miembros), para no duplicar handlers.
    """
    Session = context.bot_data.get("Session")
    if Session is None:
        return False
    with Session() as s:
        vig = repo.get_vigilancia(s, canal_id)
        if not vig.activa:
            return False
        cerrado = bool(vig.cerrado)
        avisar = (bool(getattr(vig, "avisar_al_entrar", False))
                  and bool(vig.solo_comentarios))
        texto_aviso = repo.texto_aviso_solo_comentarios(vig)
        segs = vig.aviso_segundos
    chat_id = update.effective_chat.id if update.effective_chat else None

    # PROTECCIÓN 1: si el que entra es admin o el dueño, no se toca
    if await _es_intocable(update, context, user_id):
        return False

    if not cerrado:
        # grupo abierto: solo el aviso de bienvenida, si está activado
        if avisar and chat_id is not None:
            await _avisar_efimero(context, chat_id, texto_aviso, segs)
            return True
        return False

    ok = await _expulsar(context, chat_id, user_id)
    if ok:
        with Session() as s:
            repo.registrar_moderacion(
                s, canal_id, "expulsado", user_id=user_id, nombre_usuario=nombre,
                motivo=repo.MOTIVO_CERRADO,
                extracto="se unió a un grupo cerrado")
        log.info("vigilancia: expulsado %s del canal cerrado %s", user_id, canal_id)
    return ok


def interpretar_diagnostico(d):
    """
    FUNCIÓN PURA: recibe los hechos crudos del diagnóstico y devuelve la lista de
    problemas encontrados, en orden de importancia, con la solución concreta.

    Separada a propósito de la parte que habla con Telegram, para poder probar
    de verdad la lógica de interpretación en el smoke test.

    `d` es un dict con estos hechos (cada uno puede ser None = "no se pudo saber"):
      chat_encontrado, es_admin, puede_banear, puede_borrar, vig_activa,
      vig_cerrado, canal_activo, chat_id_guardado, chat_id_real, tipo_chat

    Devuelve una lista de dicts: {"nivel": "error"|"aviso"|"ok", "texto": ...}
    """
    problemas = []

    # 1) ¿el bot siquiera ve el chat?
    if d.get("chat_encontrado") is False:
        problemas.append({
            "nivel": "error",
            "texto": ("El bot NO encuentra este grupo. O el ID guardado está "
                      "mal, o el bot no es miembro. Sácalo y vincúlalo de nuevo.")})
        return problemas   # sin esto, lo demás no se puede saber

    # 2) el ID cambió (la trampa clásica al vincular grupo↔canal)
    guardado = str(d.get("chat_id_guardado") or "")
    real = str(d.get("chat_id_real") or "")
    if guardado and real and guardado != real:
        problemas.append({
            "nivel": "error",
            "texto": (f"El ID guardado ({guardado}) NO es el real ({real}). "
                      "Pasa cuando el grupo se convierte en supergrupo al "
                      "enlazarlo al canal. Vincúlalo de nuevo con el ID real.")})

    # 3) admin y permisos: sin esto no puede hacer NADA
    if d.get("es_admin") is False:
        problemas.append({
            "nivel": "error",
            "texto": ("El bot NO es administrador del grupo. Sin esto, Telegram "
                      "ni siquiera le avisa quién entra. Hazlo admin.")})
    else:
        if d.get("puede_banear") is False:
            problemas.append({
                "nivel": "error",
                "texto": ("El bot es admin pero NO puede bloquear usuarios. Sin "
                          "ese permiso no puede expulsar a nadie. Actívaselo.")})
        if d.get("puede_borrar") is False:
            problemas.append({
                "nivel": "error",
                "texto": ("El bot es admin pero NO puede borrar mensajes. Sin "
                          "eso no puede borrar spam. Actívaselo.")})

    # 4) interruptores del panel
    if d.get("canal_activo") is False:
        problemas.append({
            "nivel": "error",
            "texto": ("Este grupo está DESACTIVADO (⚪) en el panel. Mientras "
                      "esté así, el bot NO modera NADA acá, aunque todo lo demás "
                      "esté perfecto. Actívalo con '🟢 Activar'.")})
    if d.get("vig_activa") is False:
        problemas.append({
            "nivel": "error",
            "texto": ("La vigilancia está APAGADA. Enciéndela con "
                      "'🟢 Encender vigilancia'.")})

    # ¿hay ALGUNA regla encendida? Con la vigilancia activa pero sin reglas, el
    # bot mira todo y no borra nada — y desde el panel parece que sí funciona.
    if d.get("vig_activa") is not False:
        reglas = (d.get("vig_solo_comentarios"), d.get("vig_enlaces"),
                  d.get("vig_cerrado"))
        if not any(bool(r) for r in reglas):
            problemas.append({
                "nivel": "error",
                "texto": ("La vigilancia está encendida pero NO hay ninguna "
                          "regla activa: el bot mira los mensajes y no borra "
                          "nada. Enciende al menos una (💬 Solo comentarios, "
                          "🔗 Enlaces, 🔒 Grupo cerrado).")})
        elif d.get("vig_solo_comentarios") is False:
            problemas.append({
                "nivel": "aviso",
                "texto": ("💬 'Solo comentarios' está en NO: se puede chatear "
                          "libremente en el grupo. Enciéndelo si quieres que "
                          "solo se permitan comentarios a tus publicaciones.")})

    # 'Grupo cerrado en NO' solo se avisa si NO hay 'Solo comentarios'. Con Solo
    # comentarios encendido, tener el grupo abierto es lo CORRECTO (si lo cerraras,
    # tus suscriptores no podrían ni comentar), así que avisarlo solo confunde.
    if (d.get("vig_activa") is not False and d.get("vig_cerrado") is False
            and not d.get("vig_solo_comentarios")):
        problemas.append({
            "nivel": "aviso",
            "texto": ("'Grupo cerrado' está en NO: el bot deja entrar a la gente "
                      "(y solo vigila lo que escriben). Si quieres que expulse a "
                      "todo el que entre, ponlo en SÍ.")})

    # 5) EL CASO MÁS CONFUSO: estás vigilando el CANAL, no el GRUPO.
    #
    # Le pasó a Alvaro: el panel mostraba todos los permisos en ✅ pero no se
    # borraba nada, porque el chat_id dado de alta era el del canal de difusión
    # (PA), no el del grupo de comentarios (PAC). En un canal no hay mensajes de
    # usuarios que moderar: los comentarios viven en el GRUPO. Por eso esto es un
    # ERROR y va PRIMERO, no un aviso al final: es la causa raíz, y mientras no
    # se corrija, todo lo demás da igual.
    if d.get("tipo_chat") == "channel":
        problemas.insert(0, {
            "nivel": "error",
            "texto": ("Este chat es el CANAL, no el grupo de comentarios. En un "
                      "canal no hay mensajes de usuarios que borrar: los "
                      "comentarios ocurren en el GRUPO enlazado. Por eso, aunque "
                      "todo salga en ✅, el bot no borra nada.\n\n"
                      "SOLUCIÓN: escribe /id DENTRO del grupo de comentarios, "
                      "copia el chat_id que te responda, y dalo de alta en "
                      "📢 Administrar canal/grupo → ➕ Agregar. La vigilancia va "
                      "configurada en ESE grupo, no acá.")})

    if not problemas:
        problemas.append({
            "nivel": "ok",
            "texto": "Todo en orden: el bot puede vigilar y expulsar en este grupo."})
    return problemas


async def diagnosticar(context, canal):
    """
    Revisa contra Telegram si el bot REALMENTE puede vigilar este grupo, y
    devuelve los hechos crudos. La interpretación la hace `interpretar_diagnostico`.

    Es la respuesta a "no me funciona": en vez de adivinar, el bot se
    autoexamina y dice exactamente qué le falta.
    """
    d = {
        "chat_encontrado": None, "es_admin": None,
        "puede_banear": None, "puede_borrar": None,
        "chat_id_guardado": canal.chat_id, "chat_id_real": None,
        "tipo_chat": None, "canal_activo": bool(canal.activo),
        "vig_activa": None, "vig_cerrado": None,
    }

    with context.bot_data["Session"]() as s:
        v = repo.get_vigilancia(s, canal.id)
        d["vig_activa"] = bool(v.activa)
        d["vig_cerrado"] = bool(v.cerrado)
        d["vig_solo_comentarios"] = bool(getattr(v, "solo_comentarios", False))
        d["vig_enlaces"] = bool(v.bloquear_enlaces)

    # ¿el bot ve el chat?
    try:
        chat = await context.bot.get_chat(canal.chat_id)
        d["chat_encontrado"] = True
        d["chat_id_real"] = str(chat.id)
        d["tipo_chat"] = chat.type
    except Exception as e:
        log.warning("diagnóstico: no se pudo leer el chat %s: %s",
                    canal.chat_id, e)
        d["chat_encontrado"] = False
        return d

    # ¿es admin y con qué permisos?
    try:
        yo = await context.bot.get_chat_member(
            chat_id=canal.chat_id, user_id=context.bot.id)
        d["es_admin"] = yo.status in ("administrator", "creator")
        if d["es_admin"]:
            # el creador puede todo; un admin normal declara permiso por permiso
            if yo.status == "creator":
                d["puede_banear"] = True
                d["puede_borrar"] = True
            else:
                d["puede_banear"] = bool(getattr(yo, "can_restrict_members", False))
                d["puede_borrar"] = bool(getattr(yo, "can_delete_messages", False))
    except Exception as e:
        log.warning("diagnóstico: no se pudo leer el estado del bot: %s", e)

    return d


GROUP_VIGILANCIA = -2   # group propio y anterior a todo (edad va en -1)


async def _moderar_y_cortar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Corre la moderación; si borró el mensaje, frena el resto del bot."""
    if await moderar_mensaje(update, context):
        raise ApplicationHandlerStop


def register(app):
    """
    Engancha el vigilante.

    v55 — BUG CRÍTICO CORREGIDO: antes iba en group=1... el MISMO group donde
    tienda.py registra `router_botones` (texto) y `recibir_comprobante` (fotos/
    docs/video/audio). En python-telegram-bot, DENTRO de un mismo group solo
    corre EL PRIMER handler que matchea. Como los de la tienda se registraban
    antes y no filtran por tipo de chat, CUALQUIER texto o media en un grupo
    era capturado por ellos y `moderar_mensaje` NUNCA llegaba a ejecutarse.
    Resultado: la vigilancia no borraba nada, aunque el motor probado directo
    funcionaba perfecto.

    Ahora va en un group PROPIO (-2, antes que todo):
      - Mensaje limpio -> devuelve None y la propagación sigue normal (el
        asistente, el router de botones, etc. funcionan igual que siempre).
      - Mensaje borrado -> corta con ApplicationHandlerStop: nadie más procesa
        un mensaje que ya no existe (el asistente no le responde a un borrado).
    Solo actúa sobre grupos/supergrupos: los chats privados no se tocan.
    """
    app.add_handler(
        MessageHandler(filters.ChatType.GROUPS & ~filters.StatusUpdate.ALL,
                       _moderar_y_cortar),
        group=GROUP_VIGILANCIA)

