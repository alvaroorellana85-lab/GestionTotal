"""
Handlers del flujo de compra del usuario.
Carrito vive en context.user_data["carrito"]; el pedido se persiste
recién cuando el usuario sube el comprobante.
"""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, CallbackQueryHandler, MessageHandler,
    filters,
)
from ..db import repo, models
from .. import ia_asistente

import asyncio
import logging
log = logging.getLogger(__name__)
from .. import ia_bridge
from telegram import ReplyKeyboardRemove
from ..keyboards import (
    fmt_clp, kb_persistente, kb_enlaces_inline, kb_nivel,
    kb_variantes, kb_cantidad, kb_post_agregar, kb_carrito,
)
from .. import moneda


# --- v78: motivos preestablecidos de rechazo (pedidos y suscripciones) ---
# Mismos botones en los 3 lugares donde se puede rechazar un comprobante
# (notif de pedido, notif de suscripción, panel de admin.py), para que sea
# predecible independiente de por dónde entre el dueño.

def _kb_aprobar_rechazar_pedido(pedido_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Aprobar pago", callback_data=f"pedaprob:{pedido_id}"),
        InlineKeyboardButton("❌ Rechazar", callback_data=f"pedrech:{pedido_id}"),
    ]])


def _kb_aprobar_rechazar_sub(sub_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Aprobar", callback_data=f"subaprob:{sub_id}"),
        InlineKeyboardButton("❌ Rechazar", callback_data=f"subrech:{sub_id}"),
    ]])


def _kb_motivos_rechazo(prefijo, entidad_id):
    """
    prefijo: 'pedrechm' o 'subrechm'. Arma el menú de motivos + "otro" +
    cancelar. callback_data queda como '{prefijo}:{entidad_id}:{clave}'.
    """
    filas = [[InlineKeyboardButton(f"• {texto}",
                                   callback_data=f"{prefijo}:{entidad_id}:{clave}")]
             for clave, texto in repo.MOTIVOS_RECHAZO_PAGO]
    filas.append([InlineKeyboardButton("✍️ Otro motivo (escribir)",
                                       callback_data=f"{prefijo}:{entidad_id}:otro")])
    cancel_prefijo = "pedcancelrech" if prefijo == "pedrechm" else "subcancelrech"
    filas.append([InlineKeyboardButton("◀️ Cancelar",
                                       callback_data=f"{cancel_prefijo}:{entidad_id}")])
    return InlineKeyboardMarkup(filas)


def _caption_base(caption):
    """Quita cualquier sufijo de submenú ya agregado (separado por \\n\\n)."""
    return (caption or "").split("\n\n")[0]


def _pais(context):
    """
    v74 — País del negocio (define moneda, símbolo, formato y si hay centavos).
    Cacheado en bot_data: en una pantalla de catálogo se pintan decenas de
    precios y no vamos a pegarle a la BD en cada uno. El caché lo invalida el
    panel del dueño cuando cambia el país.
    """
    cache = context.bot_data.get("pais")
    if cache:
        return cache
    try:
        with context.bot_data["Session"]() as s:
            p = repo.pais_negocio(s)
    except Exception:
        p = moneda.PAIS_DEFAULT
    context.bot_data["pais"] = p
    return p


def _kb_persistente(context):
    """
    Arma la barra con los botones que el dueño creó en /admin.
    Si no hay ninguno, devuelve ReplyKeyboardRemove para dejar la barra vacía.
    """
    with context.bot_data["Session"]() as s:
        botones = repo.listar_botones(s, solo_activos=True)
    kb = kb_persistente(botones)
    return kb if kb is not None else ReplyKeyboardRemove()

# La sesión de BD y el nombre del negocio viven en app.bot_data,
# propios de CADA bot (aislamiento real entre negocios).


def _es_admin_ctx(update, context):
    """True solo si quien gatilla el update es el admin del negocio.
    Protege los botones de aprobar/rechazar: el callback_data se puede forjar
    con clientes de Telegram modificados, así que NUNCA se confía en que el
    botón 'solo lo ve el admin'."""
    admin_id = context.bot_data.get("admin_id")
    return bool(admin_id and update.effective_user
                and update.effective_user.id == admin_id)


async def _editar_md_seguro(q, texto, reply_markup=None):
    """
    edit_message_text con Markdown; si el contenido que pegó el dueño rompe
    el parseo (un '_' o '*' suelto, ej: 'cuenta_rut'), reintenta SIN formato
    para no dejar al cliente sin respuesta al tocar el botón.
    """
    try:
        await q.edit_message_text(texto, parse_mode="Markdown",
                                  reply_markup=reply_markup)
    except Exception:
        await q.edit_message_text(texto, reply_markup=reply_markup)


async def _responder_md_seguro(msg, texto, reply_markup=None):
    """
    v62 — el gemelo de _editar_md_seguro, pero para mandar un mensaje NUEVO.
    Misma red de seguridad: los datos bancarios que pega el dueño suelen traer
    guiones bajos ('cuenta_rut', 'banco_estado') y eso revienta el Markdown. Si
    falla el parseo, se reenvía sin formato antes que dejar al cliente sin la
    cuenta a la que tiene que transferir.
    """
    try:
        await msg.reply_text(texto, parse_mode="Markdown",
                             reply_markup=reply_markup)
    except Exception:
        await msg.reply_text(texto, reply_markup=reply_markup)


# ---------- helpers de carrito ----------

def _carrito(context):
    return context.user_data.setdefault("carrito", [])


def _total_carrito(carrito):
    return sum(i["subtotal"] for i in carrito)


def _depurar_carrito(context):
    """
    Quita del carrito los productos que ya no están disponibles (el dueño los
    ocultó/eliminó, o se agotaron). Devuelve la lista de nombres quitados, para
    poder avisarle al cliente. Deja el carrito solo con lo comprable.
    """
    carrito = _carrito(context)
    if not carrito:
        return []
    quitados = []
    vigentes = []
    with context.bot_data["Session"]() as s:
        for it in carrito:
            pid = it.get("producto_id") or it.get("id")
            if pid and repo.producto_disponible(s, pid):
                vigentes.append(it)
            else:
                quitados.append(it.get("nombre", "un producto"))
    context.user_data["carrito"] = vigentes
    return quitados


def _texto_carrito(carrito, pais=moneda.PAIS_DEFAULT):
    if not carrito:
        return "🛒 Tu carrito está vacío."
    lineas = ["🛒 Tu carrito:", ""]
    for it in carrito:
        var = ""
        if it.get("variantes_seleccionadas"):
            vals = ", ".join(str(v) for v in it["variantes_seleccionadas"].values())
            var = f" ({vals})"
        lineas.append(f"• {it['nombre']}{var} x{it['cantidad']}  —  {fmt_clp(it['subtotal'], pais)}")
    lineas.append("")
    lineas.append(f"Total: {fmt_clp(_total_carrito(carrito), pais)}")
    return "\n".join(lineas)


# ---------- /start y menú ----------

def _puede_atender(update, context):
    """
    ¿El bot debe responder en ESTE chat? (v45)

    En privado, siempre sí. En un grupo, solo si el dueño encendió
    «🤖 Responder en el grupo» en 🛡️ Vigilancia de ese canal. Por defecto está
    en NO: en el grupo de comentarios de un canal el bot solo vigila la puerta
    y no se mete a vender ni a contestar comandos entre los comentarios.

    Solo BLOQUEA en grupos/supergrupos/canales. Ante cualquier otra cosa (chat
    privado, o un update sin chat identificable) deja pasar: el gate está para
    callar al bot en los grupos, no para romper el flujo normal.
    """
    chat = getattr(update, "effective_chat", None)
    tipo = getattr(chat, "type", None) if chat is not None else None
    if tipo not in ("group", "supergroup", "channel"):
        return True   # privado o desconocido -> atiende normal, como siempre
    with context.bot_data["Session"]() as s:
        return repo.bot_puede_responder(s, chat.id, tipo)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _puede_atender(update, context):
        return   # en grupos vigilados sin "responder": silencio total
    user = update.effective_user
    with context.bot_data["Session"]() as s:
        repo.get_or_create_usuario(s, user.id, user.username, user.full_name)
        bienvenida = repo.get_config(
            s, "texto_bienvenida",
            "¡Hola! 👋 Bienvenido. Elige una categoría para empezar:")
    await update.message.reply_text(
        bienvenida, reply_markup=_kb_persistente(context))

    # DEEP LINK (v49): si el cliente llegó tocando un botón bajo un post del
    # canal, viene con /start <payload> y hay que llevarlo DIRECTO a lo que el
    # botón prometía (el carrito, sus pedidos, los planes, una categoría…).
    # Si no, se le muestra el menú normal como siempre.
    payload = (context.args[0].strip()
               if getattr(context, "args", None) else "")
    if payload:
        if await _abrir_desde_deeplink(update, context, payload):
            return

    # enlaces clickeables (web, WhatsApp, Telegram) como teclado inline aparte
    with context.bot_data["Session"]() as s:
        botones = repo.listar_botones(s, solo_activos=True)
    kb_links = kb_enlaces_inline(botones)
    if kb_links is not None:
        await update.message.reply_text("🔗 Enlaces:", reply_markup=kb_links)
    await _mostrar_nivel(update, context, parent_id=None)


async def _abrir_desde_deeplink(update, context, payload):
    """
    Lleva al cliente a la sección que prometía el botón del canal (v49).
    Devuelve True si atendió el payload, False si no lo reconoce (y entonces
    /start sigue su curso normal, mostrando el menú).
    """
    if payload.startswith("cat_"):
        resto = payload[4:]
        if resto.isdigit():
            await _mostrar_nivel(update, context, parent_id=int(resto))
            return True
        return False
    if payload == "carrito":
        await ver_carrito(update, context)
        return True
    if payload == "pedido":
        await cmd_estado(update, context)
        return True
    if payload == "planes":
        await mostrar_suscripciones(update, context)
        return True
    if payload == "asesor":
        await abrir_asesor(update, context)
        return True
    if payload == "menu":
        await _mostrar_nivel(update, context, parent_id=None)
        return True
    return False


async def mostrar_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra el nivel raíz (primer nivel del árbol)."""
    # salir de cualquier modo chat al volver al menú, para no dejar al cliente pegado
    context.user_data.pop("modo_chat_ia", None)
    context.user_data.pop("modo_chat_ia_codigo", None)
    context.user_data.pop("modo_asesor", None)
    context.user_data.pop("esperando_cupon", None)
    await _mostrar_nivel(update, context, parent_id=None)


async def _mostrar_nivel(update, context, parent_id):
    """Muestra subcategorías + productos de un nivel del árbol."""
    with context.bot_data["Session"]() as s:
        subs = repo.listar_subcategorias(s, parent_id)
        prods = repo.listar_productos(s, parent_id) if parent_id else []
        if parent_id:
            cat = repo.get_categoria(s, parent_id)
            ruta = repo.ruta_categoria(s, parent_id)
            abuelo = cat.parent_id if cat else None
            titulo = " › ".join(c.nombre for c in ruta)
            if cat and cat.descripcion:
                titulo += f"\n{cat.descripcion}"
        else:
            titulo = "📋 Menú principal"
            abuelo = None
    kb = kb_nivel(subs, prods, parent_id=abuelo if parent_id else None,
                  pais=_pais(context))
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(titulo, reply_markup=kb)
    else:
        await update.message.reply_text(titulo, reply_markup=kb)


# ---------- navegar a una categoría (bajar un nivel) ----------

async def cb_categoria(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cat_id = int(q.data.split(":")[1])
    await _mostrar_nivel(update, context, parent_id=cat_id)


# ---------- producto -> variantes o cantidad ----------

async def _gancho_teaser(bot, chat_id, texto, prod_id, segundos):
    """
    v65 — el gancho que cae N segundos DESPUÉS de mandado el adelanto.

    v79 — ESTO NUNCA FUNCIONÓ. Se agendaba con `context.job_queue.run_once(...)`,
    pero JobQueue **no está instalado**: el proyecto trae `python-telegram-bot`
    pelado, sin el extra `[job-queue]`, así que `context.job_queue` es None. El
    código lo consultaba con `if seg and jq:` — con jq en None, la condición daba
    False y el gancho NO SE AGENDABA NUNCA. Sin error, sin log, sin nada. El bot
    te decía "⏱️ Listo: el gancho sale a los 35s" y no salía jamás.
    (Misma familia que el `allowed_updates` de la v76: falla muda.)

    Ahora se agenda con asyncio, que es lo que ya usa todo el resto del proyecto
    para lo diferido (ver los loops de runner.py). Cero dependencias nuevas.

    LÍMITE HONESTO: el reloj arranca cuando el bot ENVÍA, no cuando el cliente
    REPRODUCE. Telegram no le avisa al bot "el usuario va por el segundo 34" —
    ese evento no existe en la API. Si el cliente deja el video sin abrir, el
    gancho igual le llega.
    """
    try:
        await asyncio.sleep(segundos)
        await bot.send_message(
            chat_id, texto,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔓 Quiero el completo",
                                      callback_data=f"prod:{prod_id}")]]))
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning(f"gancho teaser no enviado a {chat_id}: {e}")


async def _mandar_teaser(context, chat_id, t):
    """
    Manda el adelanto gratis y programa el gancho.

    FIX v66 — EL ADELANTO SALÍA SIN PROTECCIÓN. En la v65 esta función no pasaba
    `protect_content`: el teaser se podía descargar y reenviar libremente, aunque
    el dueño tuviera TODO protegido. Un agujero mío, y de los feos: el adelanto
    es justamente el archivo que más circula (lo ve cualquiera sin pagar), o sea
    el que más rápido se filtra.
    Ahora hereda la protección del producto.
    """
    envio = {"video": context.bot.send_video,
             "foto": context.bot.send_photo,
             "audio": context.bot.send_audio,
             "documento": context.bot.send_document}.get(
                 t["tipo"], context.bot.send_video)
    campo = {"video": "video", "foto": "photo",
             "audio": "audio", "documento": "document"}.get(t["tipo"], "video")
    kwargs = {"caption": f"🎬 Adelanto de {t['nombre']}",
              "protect_content": bool(t.get("proteger"))}
    try:
        await envio(chat_id, **{campo: t["file_id"]}, **kwargs)
    except Exception as e:
        log.warning(f"no se pudo mandar el adelanto: {e}")
        return

    seg = t.get("segundos") or 0
    if seg:
        # v79 — antes: `jq = getattr(context, "job_queue", None); if seg and jq:`
        # y jq SIEMPRE era None (JobQueue no está instalado) -> nunca se agendaba.
        # Ahora sale de verdad, con asyncio, como el resto del proyecto.
        asyncio.create_task(_gancho_teaser(
            context.bot, chat_id, t["texto"], t["prod_id"], seg))


async def _mostrar_ficha(q, context, texto, kb, hubo_teaser):
    """
    v68 — dónde poner la ficha del producto.

    EL BUG: el adelanto SÍ salía primero, pero la ficha se pintaba con
    edit_message_text, que reescribe el mensaje del LISTADO — un mensaje que ya
    estaba MÁS ARRIBA en el chat. Resultado visual: descripción y botones arriba,
    adelanto abajo. Justo al revés de lo que uno quiere: primero que lo VEA,
    después que decida.

    Ahora, si hubo adelanto, se BORRA el mensaje del listado y la ficha se manda
    como mensaje NUEVO, o sea DESPUÉS del adelanto. Sin adelanto, se edita como
    siempre (no tiene sentido borrar y reenviar por nada).
    """
    if not hubo_teaser:
        return await q.edit_message_text(texto, reply_markup=kb)
    try:
        await q.message.delete()
    except Exception:
        # si no se puede borrar (mensaje viejo, permisos), no se pierde la ficha:
        # igual se manda abajo. Peor es dejar al cliente sin botones.
        pass
    await context.bot.send_message(q.message.chat_id, texto, reply_markup=kb)


async def cb_producto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    prod_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        p = repo.get_producto(s, prod_id)
        if not p:
            return await q.edit_message_text("Producto no encontrado.")
        # v88 — registrar que este cliente MIRÓ este producto (para la vista del
        # dueño "qué miró cada uno"). No se cuenta al propio dueño, y el registro
        # nunca puede romper la apertura del producto.
        if not _es_admin_ctx(update, context):
            try:
                repo.registrar_vista_producto(s, update.effective_user.id, p)
            except Exception:
                pass
        # producto tipo enlace: abrir URL, no va al carrito
        if p.tipo_producto == "enlace" and p.url:
            desc = f"{p.nombre}\n{p.descripcion or ''}".strip()
            return await q.edit_message_text(
                desc + "\n\nToca para abrir:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔗 Abrir", url=p.url)],
                    [InlineKeyboardButton("🏠 Menú principal", callback_data="menu")],
                ]))
        # PROPINA (v60): monto libre. No se pregunta cantidad: se pregunta cuánto.
        if getattr(p, "es_propina", False):
            context.user_data["esperando_propina"] = p.id
            desc_prop = (p.descripcion or "").strip()
            _pp = _pais(context)
            _min = moneda.minimo_propina(_pp)
            return await q.edit_message_text(
                f"💝 {p.nombre}\n\n"
                + (desc_prop + "\n\n" if desc_prop else "")
                + "¿Cuánto quieres dar?\n\n"
                + f"Escribe el monto en números (ej: {moneda.ejemplo_input(_pp)}). "
                  f"Mínimo {fmt_clp(_min, _pp)}.")

        # producto digital gratuito: se entrega al toque, sin pago ni comprobante
        if p.tipo_producto == "digital" and p.es_gratis and repo.producto_entregable(p, s):
            datos = repo.datos_entrega(p, s)
            nombre = p.nombre
            desc_gratis = (p.descripcion or "").strip()
            user_id = update.effective_user.id
            # v65 — antes acá NO se mostraba la descripción: el cliente recibía el
            # archivo pelado. Por eso parecía que "la descripción no se ve".
            await q.edit_message_text(
                f"🎁 {nombre}\n\n"
                + (desc_gratis + "\n\n" if desc_gratis else "")
                + "Aquí tienes, ¡es gratis!")
            from .admin import _entregar_uno
            await _entregar_uno(context.bot, user_id, nombre, datos)
            return

        # v65 — MUESTRA GRATIS (teaser): el adelanto que se ve SIN pagar.
        # Idea de la amiga de Álvaro: sube los 35s de un video de 5 min, y a los
        # 34s el bot pregunta si lo quiere completo.
        teaser_id = getattr(p, "teaser_file_id", None)
        if teaser_id:
            context.user_data["teaser_pendiente"] = {
                "prod_id": p.id,
                "file_id": teaser_id,
                "tipo": getattr(p, "teaser_tipo", None) or "video",
                "segundos": getattr(p, "teaser_segundos", 0) or 0,
                "texto": repo.texto_teaser(p),
                "nombre": p.nombre,
                # v66 — el adelanto hereda la protección del producto. Antes salía
                # SIEMPRE desprotegido: se podía bajar y reenviar aunque el dueño
                # tuviera todo candadeado.
                "proteger": bool(p.proteger_descarga),
            }

        variantes = repo.listar_variantes(s, prod_id) if p.tipo_producto == "con_variantes" else []
        # snapshot en user_data
        context.user_data["prod_actual"] = {
            "id": p.id, "nombre": p.nombre, "precio_base": p.precio_base,
            "tipo": p.tipo_producto, "cantidad_fija": p.cantidad_fija,
            "categoria_id": p.categoria_id,   # v67: para el botón "← Seguir viendo"
        }

    # v65 — el adelanto sale ANTES de la ficha: primero que lo vea, después que
    # decida. El gancho queda programado solo.
    _t65 = context.user_data.pop("teaser_pendiente", None)
    _hubo = False
    if _t65:
        await _mandar_teaser(context, update.effective_user.id, _t65)
        _hubo = True

    desc = f"{p.nombre}\n{p.descripcion or ''}"
    if p.precio_base:
        desc += f"\n\nPrecio base: {fmt_clp(p.precio_base, _pais(context))}"
    # v67 — botón de VOLVER a la categoría, para no obligarlo a dar toda la
    # vuelta por el menú principal cada vez que mira un producto.
    _volver = InlineKeyboardButton(
        "← Volver",
        callback_data=(f"cat:{p.categoria_id}" if p.categoria_id else "menu"))

    if p.tipo_producto == "con_variantes" and variantes:
        context.user_data["variante_sel"] = None
        _kbv = kb_variantes(variantes, pais=_pais(context))
        _filas = list(_kbv.inline_keyboard) + [[_volver]]
        await _mostrar_ficha(q, context, desc + "\n\nElige una opción:",
                             InlineKeyboardMarkup(_filas), _hubo)
    elif p.cantidad_fija:
        # v67 — EL BUG: acá se hacía `await _agregar_al_carrito(...)` DIRECTO.
        # Con solo ABRIR el producto ya te lo metía al carro, sin que tocaras
        # nada. Después tenías que ir a vaciarlo. `cantidad_fija` significa "no
        # le preguntes CUÁNTOS" (siempre 1), NO "compra por él".
        context.user_data["variante_sel"] = None
        await _mostrar_ficha(
            q, context, desc + "\n\n¿Lo quieres?",
            InlineKeyboardMarkup([
                # v81 — ⚡ COMPRAR AHORA arriba de todo. En venta de contenido el
                # cliente se ENFRÍA: cada pantalla de más entre el "lo quiero" y
                # el pago es plata que se va. Este botón salta el carrito entero
                # y lo deja directo en los datos de pago.
                [InlineKeyboardButton("⚡ Comprar ahora",
                                      callback_data="comprar:1")],
                [InlineKeyboardButton("🛒 Agregar al carrito",
                                      callback_data="qty:1")],
                [InlineKeyboardButton("🛒 Ver carrito", callback_data="carrito")],
                [_volver],
            ]), _hubo)
    else:
        context.user_data["variante_sel"] = None
        _kbc = kb_cantidad()
        _filas = list(_kbc.inline_keyboard) + [[_volver]]
        await _mostrar_ficha(q, context, desc + "\n\n¿Cuántos deseas?",
                             InlineKeyboardMarkup(_filas), _hubo)


async def cb_variante(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    var_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        v = repo.get_variante(s, var_id)
        if not v:
            return await q.answer("Opción no válida", show_alert=True)
        context.user_data["variante_sel"] = {
            "id": v.id, "nombre": v.nombre, "valor": v.valor,
            "precio_adicional": v.precio_adicional,
        }
    pa = context.user_data["prod_actual"]
    precio = pa["precio_base"] + v.precio_adicional
    linea_precio = f"\nPrecio: {fmt_clp(precio, _pais(context))}" if precio else ""
    await q.edit_message_text(
        f"{pa['nombre']} — {v.valor}{linea_precio}\n\n¿Cuántos deseas?",
        reply_markup=kb_cantidad())


# ---------- cantidad ----------

async def cb_cantidad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    val = q.data.split(":")[1]
    if val == "custom":
        context.user_data["esperando_cantidad"] = True
        return await q.edit_message_text("Escribe la cantidad (1-999):")
    await _agregar_al_carrito(update, context, int(val), via_callback=True)


async def recibir_cantidad_texto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("esperando_cantidad"):
        return
    txt = update.message.text.strip()
    if not txt.isdigit() or not (1 <= int(txt) <= 999):
        return await update.message.reply_text("Ingresa un número entre 1 y 999.")
    context.user_data["esperando_cantidad"] = False
    await _agregar_al_carrito(update, context, int(txt), via_callback=False)


async def _recibir_propina(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v60 — PROPINAS. El cliente eligió un producto de «monto libre» y ahora
    escribe cuánto quiere dar.

    OJO (misma trampa que la dirección de envío en v58): esto NO se registra
    como un MessageHandler propio. `router_botones` ya se come TODO el texto
    libre en group=1, y en python-telegram-bot solo corre el PRIMER handler que
    matchea dentro de un mismo group. Un handler nuevo ahí no se ejecutaría
    nunca. Por eso se llama DESDE router_botones, antes que nada.

    Devuelve True si atendió el mensaje (era una propina).
    """
    prod_id = context.user_data.get("esperando_propina")
    if not prod_id:
        return False

    txt = (update.message.text or "").strip()
    pais = _pais(context)
    minimo = moneda.minimo_propina(pais)
    # v74 — antes esto era `int(''.join(filter(str.isdigit, txt)))`: juntaba
    # todos los dígitos sueltos. En una moneda con centavos eso es un desastre
    # ("9.99" -> 999 -> $9.99 por pura suerte, pero "1.234,56" -> 123456).
    # Ahora se parsea con las reglas del país (punto/coma según corresponda).
    monto = moneda.parse(txt, pais)
    if monto is None or monto < minimo:
        await update.message.reply_text(
            f"Escribe un monto en números, de al menos {fmt_clp(minimo, pais)}.\n"
            f"Ejemplo: {moneda.ejemplo_input(pais)}")
        return True   # atendido: seguimos esperando el monto bueno

    with context.bot_data["Session"]() as s:
        p = repo.get_producto(s, prod_id)
        if not p:
            context.user_data.pop("esperando_propina", None)
            await update.message.reply_text("Ese ítem ya no está disponible.")
            return True
        nombre = p.nombre

    context.user_data.pop("esperando_propina", None)
    context.user_data["prod_actual"] = {
        "id": prod_id, "nombre": nombre, "precio_base": monto,
        "tipo": "simple", "cantidad_fija": True,
    }
    context.user_data["variante_sel"] = None
    await _agregar_al_carrito(update, context, 1, via_callback=False)
    return True


async def _agregar_al_carrito(update, context, cantidad, via_callback):
    pa = context.user_data.get("prod_actual")
    if not pa:
        msg = "Sesión expirada, vuelve al menú."
        if via_callback:
            return await update.callback_query.edit_message_text(msg)
        return await update.message.reply_text(msg)

    var = context.user_data.get("variante_sel")
    precio_unit = pa["precio_base"] + (var["precio_adicional"] if var else 0)
    item = {
        "producto_id": pa["id"],
        "nombre": pa["nombre"],
        "cantidad": cantidad,
        "variantes_seleccionadas": {var["nombre"]: var["valor"]} if var else {},
        "precio_unitario": precio_unit,
        "subtotal": precio_unit * cantidad,
    }
    _carrito(context).append(item)
    texto = f"✅ Agregado: {item['nombre']} x{cantidad} — {fmt_clp(item['subtotal'], _pais(context))}"
    _kb = kb_post_agregar(pa.get("categoria_id"))   # v67
    if via_callback:
        await update.callback_query.edit_message_text(texto, reply_markup=_kb)
    else:
        await update.message.reply_text(texto, reply_markup=_kb)


async def cb_comprar_ahora(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v81 — ⚡ Comprar ahora: del producto al pago, sin pasar por el carrito.

    cb: comprar:<cantidad>

    Pedido de la clienta (venta de contenido para adultos): la vuelta
    producto → agregar → ver carrito → pagar es DEMASIADO larga. El cliente se
    enfría y se va. Acá se salta todo: toca y ya está viendo dónde transferir.

    ⚠️ Lo delicado: el carrito puede NO estar vacío. Si el cliente ya tenía 3
    cosas adentro y toca "comprar ahora" en una cuarta, NO se le puede cobrar
    todo junto sin avisarle — eso sería cobrarle de más a traición. Entonces:
    el carro que tenía se GUARDA aparte, el checkout corre con ESTE producto
    solo, y si cancela se le devuelve intacto lo que tenía.
    """
    q = update.callback_query
    cantidad = int(q.data.split(":")[1])

    pa = context.user_data.get("prod_actual")
    if not pa:
        await q.answer()
        return await q.edit_message_text("Sesión expirada, vuelve al menú.",
                                         reply_markup=kb_carrito(vacio=True))

    var = context.user_data.get("variante_sel")
    precio_unit = pa["precio_base"] + (var["precio_adicional"] if var else 0)
    item = {
        "producto_id": pa["id"],
        "nombre": pa["nombre"],
        "cantidad": cantidad,
        "variantes_seleccionadas": {var["nombre"]: var["valor"]} if var else {},
        "precio_unitario": precio_unit,
        "subtotal": precio_unit * cantidad,
    }

    # guardar el carro previo (si tenía algo) y dejar SOLO este producto
    previo = list(_carrito(context))
    if previo:
        context.user_data["carrito_guardado"] = previo
    context.user_data["carrito"] = [item]
    context.user_data["compra_directa"] = True

    # a los datos de pago, derecho. cb_pagar ya hace todo lo demás: depura,
    # pide dirección si es físico, aplica descuento de plan y cupón.
    return await cb_pagar(update, context)


def _restaurar_carrito_previo(context):
    """v81 — devuelve el carro que el cliente tenía antes de una compra directa.

    Se llama cuando la compra directa TERMINA (canceló o confirmó el pedido).
    Si no había compra directa en curso, no toca nada.
    """
    if not context.user_data.pop("compra_directa", False):
        return False
    previo = context.user_data.pop("carrito_guardado", None)
    context.user_data["carrito"] = list(previo) if previo else []
    return bool(previo)


# ---------- carrito ----------

async def ver_carrito(update: Update, context: ContextTypes.DEFAULT_TYPE):
    carrito = _carrito(context)
    texto = _texto_carrito(carrito, _pais(context))
    # v67 — el teclado necesita los ítems para poner un 🗑️ por línea
    kb = kb_carrito(vacio=not carrito, items=carrito)
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(texto, reply_markup=kb)
    else:
        await update.message.reply_text(texto, reply_markup=kb)


async def cb_quitar_item(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v67 — saca UN producto del carro. cb: quitar:<índice>

    Antes solo existía "vaciar todo": si te equivocabas en un ítem, tirabas el
    carro entero y lo rearmabas. Con el carrusel de productos que mete cosas
    solas (el bug que arreglamos en esta misma versión), esto pasaba seguido.
    """
    q = update.callback_query
    carrito = _carrito(context)
    try:
        i = int(q.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await q.answer()
        return await ver_carrito(update, context)
    if not (0 <= i < len(carrito)):
        # el carrito cambió (otro toque, sesión vieja): no reventamos
        await q.answer("Ese producto ya no está en el carrito.")
        return await ver_carrito(update, context)

    fuera = carrito.pop(i)
    # el cupón se calculó sobre un carro que ya no existe: se cae solo, si no
    # el cliente podría quedarse con un descuento que ya no le corresponde.
    if context.user_data.pop("cupon_aplicado_id", None):
        await q.answer(
            f"Quité {fuera.get('nombre','el producto')}.\n\n"
            "Ojo: se quitó el cupón, porque el total cambió. "
            "Puedes volver a aplicarlo al pagar.", show_alert=True)
    else:
        await q.answer(f"Quité {fuera.get('nombre','el producto')}.")
    return await ver_carrito(update, context)


async def cb_vaciar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["carrito"] = []
    context.user_data.pop("cupon_aplicado_id", None)
    q = update.callback_query
    await q.answer("Carrito vaciado")
    await q.edit_message_text("🗑️ Carrito vaciado.", reply_markup=kb_carrito(vacio=True))


# ---------- checkout ----------

def _texto_metodos_pago(s, fallback):
    """
    Arma el texto de las formas de pago que verá el cliente.

    Si el dueño configuró métodos activos (tabla MetodoPago), los lista todos
    con su nombre y datos/link. Si no configuró ninguno, cae al viejo campo
    único 'instrucciones_pago' (retrocompatibilidad total).
    """
    metodos = repo.listar_metodos_pago(s, solo_activos=True)
    if not metodos:
        return fallback
    partes = ["Elige cómo pagar:\n"]
    for m in metodos:
        etiqueta = repo.TIPOS_METODO_PAGO.get(m.tipo, "💳")
        datos = (m.datos or "").strip() or "(el vendedor te dará los datos)"
        partes.append(f"\n*{m.nombre}* {etiqueta}\n{datos}")
    return "\n".join(partes)


def _datos_pago(s):
    """v62 — los datos de transferencia, en un solo lugar.

    Antes esto vivía inline dentro de cb_pagar, así que el resto del checkout
    (el cupón, por ejemplo) no tenía cómo volver a mostrarlos: el cliente veía
    la cuenta bancaria UNA vez y si el mensaje se editaba, chao cuenta.
    """
    return _texto_metodos_pago(
        s, repo.get_config(
            s, "instrucciones_pago",
            "Transfiere a la cuenta indicada y sube tu comprobante."))


def _resumen_checkout(s, user_id, carrito, cupon=None, pais=moneda.PAIS_DEFAULT):
    """
    Calcula el total real del checkout aplicando (en este orden):
      1) el % de descuento del plan de suscripción vigente (beneficio prometido
         que antes NUNCA se aplicaba — bug corregido en v44), y
      2) el cupón de descuento, si el cliente ingresó uno válido.
    Devuelve (total_final, lineas_desglose).
    """
    subtotal = _total_carrito(carrito)
    lineas = []
    total = subtotal
    pct = repo.descuento_plan_activo(s, user_id)
    if pct:
        total, desc = repo.aplicar_descuento_pct(total, pct)
        lineas.append(f"⭐ Descuento suscripción ({pct}%): -{fmt_clp(desc, pais)}")
    if cupon is not None:
        total, desc = repo.aplicar_cupon(total, cupon)
        if desc:
            lineas.append(f"🎟️ Cupón {cupon.codigo}: -{fmt_clp(desc, pais)}")
    if lineas:
        lineas.insert(0, f"Subtotal: {fmt_clp(subtotal, pais)}")
    return total, lineas


def _kb_confirmar_pago_con_cupon(tiene_cupon):
    # v62 — 🏦 primero: el cliente necesita VER la cuenta antes de transferir, y
    # poder volver a verla cuantas veces quiera. Antes los datos aparecían una
    # sola vez en el cuerpo del mensaje y si algo lo editaba (el cupón, sin ir
    # más lejos) se perdían para siempre. No había cómo recuperarlos.
    filas = [[InlineKeyboardButton("🏦 Ver datos de transferencia",
                                   callback_data="ver_datos_pago")],
             [InlineKeyboardButton("✅ Ya pagué, subir comprobante",
                                   callback_data="ya_pague")]]
    if not tiene_cupon:
        filas.append([InlineKeyboardButton("🎟️ Tengo un cupón",
                                           callback_data="cupon_ingresar")])
    filas.append([InlineKeyboardButton("❌ Cancelar", callback_data="cancelar_pago")])
    return InlineKeyboardMarkup(filas)


async def cb_ver_datos_pago(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v62 — 🏦 Ver datos de transferencia.

    Manda los datos en un mensaje NUEVO (no edita el del checkout): así el
    cliente lo puede dejar arriba, copiar el número de cuenta, irse al banco y
    volver, sin perder el botón de subir el comprobante.
    """
    q = update.callback_query
    await q.answer()
    user = update.effective_user
    carrito = _carrito(context)
    cupon = None

    # v64 — este botón ahora también se usa desde el checkout de SUSCRIPCIÓN, y
    # ahí el carrito está vacío: el total sale del plan, no del carro. Si no se
    # contempla, la suscripción mostraría "Total: $0".
    plan_id = context.user_data.get("suscribiendo_plan_id")
    with context.bot_data["Session"]() as s:
        datos = _datos_pago(s)
        if plan_id and not carrito:
            plan = repo.get_plan(s, plan_id)
            if not plan:
                return await q.answer(
                    "Ese plan ya no está disponible.", show_alert=True)
            total = plan.precio
            concepto = f"Suscripción {plan.nombre}"
        else:
            cupon_id = context.user_data.get("cupon_aplicado_id")
            if cupon_id:
                cupon = repo.get_cupon(s, cupon_id)
            total, _ = _resumen_checkout(s, user.id, carrito, cupon, _pais(context))
            concepto = None

    cuerpo = f"🏦 Datos de transferencia\n\n{datos}\n\n"
    if concepto:
        cuerpo += f"{concepto}\n"
    cuerpo += f"Total a pagar: {fmt_clp(total, _pais(context))}\n\n"

    if plan_id and not carrito:
        cuerpo += "Cuando transfieras, envía aquí la foto del comprobante."
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a los planes",
                                 callback_data="sub:lista")]])
    else:
        cuerpo += "Cuando transfieras, vuelve acá y toca ✅ Ya pagué."
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ya pagué, subir comprobante",
                                  callback_data="ya_pague")],
            [InlineKeyboardButton("❌ Cancelar",
                                  callback_data="cancelar_pago")]])

    await _responder_md_seguro(q.message, cuerpo, reply_markup=kb)


async def cb_pagar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    carrito = _carrito(context)
    if not carrito:
        return await q.edit_message_text("Tu carrito está vacío.",
                                         reply_markup=kb_carrito(vacio=True))
    # revisar que todo lo del carro siga disponible (el dueño pudo ocultar o
    # agotar un producto desde que el cliente lo agregó). Los que ya no están,
    # se sacan del carro y se avisa claramente.
    quitados = _depurar_carrito(context)
    if quitados:
        carrito = _carrito(context)
        nombres = ", ".join(quitados)
        if not carrito:
            return await q.edit_message_text(
                f"⚠️ «{nombres}» ya no está disponible, así que se quitó de tu "
                "carrito. Tu carrito quedó vacío.",
                reply_markup=kb_carrito(vacio=True))
        await q.message.reply_text(
            f"⚠️ «{nombres}» ya no está disponible y se quitó de tu carrito. "
            "Puedes continuar con el resto.")
    # ENVÍO FÍSICO (v58): si en el carrito hay algo tangible y todavía no dio su
    # dirección, se la pedimos ANTES de mostrarle la cuenta bancaria. El cliente
    # tiene derecho a saber a dónde le llega la cosa antes de transferir.
    with context.bot_data["Session"]() as s:
        necesita_envio = repo.carrito_requiere_envio(s, _carrito(context))
    if necesita_envio and not context.user_data.get("direccion"):
        context.user_data["esperando_direccion"] = True
        return await q.edit_message_text(
            "📍 Uno de tus productos se despacha a domicilio.\n\n"
            "Escríbeme tu dirección completa: calle, número, depto/casa y comuna.\n\n"
            "Ejemplo: Av. Siempre Viva 742, depto 3, Padre Hurtado")

    user = update.effective_user
    cupon = None
    cupon_id = context.user_data.get("cupon_aplicado_id")
    with context.bot_data["Session"]() as s:
        datos_pago = _datos_pago(s)
        if cupon_id:
            cupon = repo.get_cupon(s, cupon_id)
        total, desglose = _resumen_checkout(s, user.id, carrito, cupon, _pais(context))
    detalle = ("\n".join(desglose) + "\n") if desglose else ""
    texto = (
        f"💳 Datos de pago\n\n{datos_pago}\n\n"
        f"{detalle}"
        f"Total a pagar: {fmt_clp(total, _pais(context))}\n\n"
        "Cuando hayas pagado, toca el botón para subir tu comprobante."
    )
    await _editar_md_seguro(q, texto,
                            reply_markup=_kb_confirmar_pago_con_cupon(bool(cupon)))


async def cb_cupon_ingresar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón 🎟️ Tengo un cupón: pide el código por texto."""
    q = update.callback_query
    await q.answer()
    context.user_data["esperando_cupon"] = True
    await q.edit_message_text(
        "🎟️ Escribe el código de tu cupón (ej: PROMO10).\n"
        "Si no tienes, toca 🏠 Menú principal y vuelve al carrito.")


async def recibir_cupon_texto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Valida el cupón que escribió el cliente y re-muestra el checkout."""
    context.user_data["esperando_cupon"] = False
    texto = (update.message.text or "").strip()
    user = update.effective_user
    carrito = _carrito(context)
    with context.bot_data["Session"]() as s:
        cupon, motivo = repo.validar_cupon(s, texto)
        if cupon:
            context.user_data["cupon_aplicado_id"] = cupon.id
            total, desglose = _resumen_checkout(s, user.id, carrito, cupon, _pais(context))
            datos_pago = _datos_pago(s)
    if not cupon:
        return await update.message.reply_text(
            f"❌ {motivo}\nPuedes volver al carrito y seguir sin cupón.",
            reply_markup=_kb_persistente(context))
    detalle = ("\n".join(desglose) + "\n") if desglose else ""
    # v62 — acá estaba el bug de fondo: al aplicar el cupón se re-mostraba el
    # total pero NO los datos de pago, y como cb_cupon_ingresar ya había editado
    # el mensaje del checkout, la cuenta bancaria desaparecía del chat. El
    # cliente quedaba con un total a pagar y ningún lugar a dónde transferir.
    await _responder_md_seguro(
        update.message,
        f"✅ ¡Cupón aplicado!\n\n{detalle}"
        f"Total a pagar: {fmt_clp(total, _pais(context))}\n\n"
        f"🏦 Datos de transferencia\n\n{datos_pago}\n\n"
        "Cuando hayas pagado, toca el botón para subir tu comprobante.",
        reply_markup=_kb_confirmar_pago_con_cupon(True))


async def cb_ya_pague(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["esperando_comprobante"] = True
    await q.edit_message_text(
        "📎 Sube tu comprobante:\n\n"
        "1️⃣ Toca el clip 📎\n"
        "2️⃣ Elige Foto o Archivo\n"
        "3️⃣ Envía la imagen del pago")


async def cb_cancelar_pago(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["esperando_comprobante"] = False
    # v81 — si venía de un ⚡ Comprar ahora, el carrito real es el que tenía
    # ANTES: hay que devolvérselo. Si no, cancelar una compra directa le
    # borraría lo que ya tenía guardado.
    habia = _restaurar_carrito_previo(context)
    if habia:
        return await q.edit_message_text(
            "Compra cancelada. Tu carrito quedó como estaba.",
            reply_markup=kb_carrito(items=_carrito(context)))
    await q.edit_message_text("Pago cancelado. Tu carrito sigue guardado.",
                              reply_markup=kb_carrito(
                                  vacio=not _carrito(context),
                                  items=_carrito(context)))


async def _recibir_comprobante_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    file_id = None
    if msg.photo:
        file_id = msg.photo[-1].file_id
    elif msg.document:
        file_id = msg.document.file_id
    if not file_id:
        return await msg.reply_text("Envía una foto o archivo del comprobante.")

    plan_id = context.user_data.get("suscribiendo_plan_id")
    if not plan_id:
        context.user_data["esperando_comprobante_sub"] = False
        return await msg.reply_text("No hay un plan seleccionado. Vuelve a intentarlo.")

    user = update.effective_user
    with context.bot_data["Session"]() as s:
        repo.get_or_create_usuario(s, user.id, user.username, user.full_name)
        plan = repo.get_plan(s, plan_id)
        sub = repo.crear_suscripcion_pendiente(s, user.id, plan_id, file_id)
        admin_id = repo.get_config(s, "admin_id")
        sub_id = sub.id
        plan_nombre = plan.nombre if plan else "?"
        plan_precio = plan.precio if plan else 0

    context.user_data["esperando_comprobante_sub"] = False
    context.user_data.pop("suscribiendo_plan_id", None)

    await msg.reply_text(
        f"✅ Comprobante recibido (Suscripción #{sub_id} — {plan_nombre}).\n"
        "Está en revisión. Te avisaremos cuando se active.",
        reply_markup=_kb_persistente(context))

    if admin_id:
        try:
            await context.bot.send_photo(
                chat_id=int(admin_id), photo=file_id,
                caption=(f"⭐ Nueva suscripción #{sub_id}\n"
                         f"Plan: {plan_nombre} ({fmt_clp(plan_precio, _pais(context))})\n"
                         f"Usuario: {user.full_name} (@{user.username})"),
                reply_markup=_kb_aprobar_rechazar_sub(sub_id))
        except Exception:
            pass


async def _aprobar_sub_core(context, sub_id):
    """
    Aprueba una suscripción y avisa al cliente con instrucción clara para
    empezar a chatear (si el plan tiene chat IA). Devuelve texto de resultado
    para mostrarle al admin. Reusable desde el panel y desde la notificación.
    """
    with context.bot_data["Session"]() as s:
        sub = repo.aprobar_suscripcion(s, sub_id)
        if not sub:
            return "Esa suscripción ya no existe."
        plan = repo.get_plan(s, sub.plan_id) if sub.plan_id else None
        user_id = sub.user_id
        plan_nombre = plan.nombre if plan else "?"
        tiene_chat = bool(plan and plan.chat_ia)
        vence = (sub.fecha_vencimiento.strftime("%d/%m/%Y")
                 if sub.fecha_vencimiento else "?")

    if user_id:
        texto = (f"✅ ¡Tu suscripción «{plan_nombre}» está activa!\n"
                 f"Válida hasta el {vence}.")
        kb = None
        if tiene_chat:
            texto += "\n\n💬 Ya puedes chatear. Toca el botón para empezar:"
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("💬 Empezar a chatear",
                                     callback_data="ir_chat_sub")]])
        else:
            texto += " ¡Gracias!"
        try:
            await context.bot.send_message(
                chat_id=int(user_id), text=texto, reply_markup=kb)
        except Exception:
            pass
    return f"✅ Suscripción #{sub_id} activada (vence {vence})."


async def aprobar_desde_notif(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ✅ Aprobar en la notificación con el comprobante (fuera del panel)."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    sub_id = int(q.data.split(":")[1])
    resultado = await _aprobar_sub_core(context, sub_id)
    try:
        await q.edit_message_caption(caption=f"{q.message.caption}\n\n{resultado}")
    except Exception:
        try:
            await q.message.reply_text(resultado)
        except Exception:
            pass


async def iniciar_renovacion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Botón 🔄 Renovar (llega en el aviso previo o de vencimiento). Pone al cliente
    a subir el comprobante de la renovación, reusando el mismo flujo de pago.
    callback_data: renovar:<sub_id>
    """
    q = update.callback_query
    await q.answer()
    sub_id = int(q.data.split(":")[1])
    user = update.effective_user
    with context.bot_data["Session"]() as s:
        sub = s.get(models.SuscripcionUsuario, sub_id)
        if not sub or sub.user_id != user.id:
            return await q.edit_message_text(
                "No encontré esa suscripción para renovar. Abre los planes desde el menú.")
        plan = repo.get_plan(s, sub.plan_id)
        if not plan:
            return await q.edit_message_text(
                "El plan de esa suscripción ya no está disponible.")
        instrucciones = repo.get_config(
            s, "instrucciones_pago",
            "Transfiere y luego envía aquí la foto del comprobante.")
        plan_nombre = plan.nombre
        plan_precio = plan.precio

    context.user_data["renovando_sub_id"] = sub_id
    context.user_data["esperando_comprobante_renov"] = True
    try:
        await q.edit_message_text(
            f"🔄 Para renovar *{plan_nombre}* ({fmt_clp(plan_precio, _pais(context))}):\n\n"
            f"{instrucciones}\n\n"
            "Cuando termines, envía aquí la *foto del comprobante*.",
            parse_mode="Markdown")
    except Exception:
        await context.bot.send_message(
            chat_id=user.id,
            text=(f"🔄 Para renovar {plan_nombre} ({fmt_clp(plan_precio, _pais(context))}):\n\n"
                  f"{instrucciones}\n\nEnvía aquí la foto del comprobante."))


async def _recibir_comprobante_renov(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comprobante de una renovación: crea la renovación pendiente y avisa al admin."""
    msg = update.message
    file_id = None
    if msg.photo:
        file_id = msg.photo[-1].file_id
    elif msg.document:
        file_id = msg.document.file_id
    if not file_id:
        return await msg.reply_text("Envía una foto o archivo del comprobante.")

    sub_id = context.user_data.get("renovando_sub_id")
    if not sub_id:
        context.user_data["esperando_comprobante_renov"] = False
        return await msg.reply_text("No hay una renovación en curso. Vuelve a intentarlo.")

    user = update.effective_user
    with context.bot_data["Session"]() as s:
        repo.get_or_create_usuario(s, user.id, user.username, user.full_name)
        nueva = repo.crear_renovacion_pendiente(s, sub_id, file_id)
        if not nueva:
            context.user_data["esperando_comprobante_renov"] = False
            context.user_data.pop("renovando_sub_id", None)
            return await msg.reply_text(
                "No encontré la suscripción a renovar. Abre los planes desde el menú.")
        plan = repo.get_plan(s, nueva.plan_id)
        admin_id = repo.get_config(s, "admin_id")
        nueva_id = nueva.id
        plan_nombre = plan.nombre if plan else "?"
        plan_precio = plan.precio if plan else 0

    context.user_data["esperando_comprobante_renov"] = False
    context.user_data.pop("renovando_sub_id", None)

    await msg.reply_text(
        f"✅ Comprobante de renovación recibido (Suscripción #{nueva_id} — {plan_nombre}).\n"
        "Está en revisión. Te avisaremos cuando se active.",
        reply_markup=_kb_persistente(context))

    if admin_id:
        try:
            await context.bot.send_photo(
                chat_id=int(admin_id), photo=file_id,
                caption=(f"🔄 Renovación de suscripción #{nueva_id}\n"
                         f"Plan: {plan_nombre} ({fmt_clp(plan_precio, _pais(context))})\n"
                         f"Usuario: {user.full_name} (@{user.username})"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ Aprobar", callback_data=f"renaprob:{nueva_id}"),
                    InlineKeyboardButton("❌ Rechazar", callback_data=f"subrech:{nueva_id}"),
                ]]))
        except Exception:
            pass


async def _aprobar_renov_core(context, sub_id):
    """Aprueba una renovación (suma el tiempo si sigue vigente). Avisa al cliente."""
    with context.bot_data["Session"]() as s:
        sub = repo.aprobar_renovacion(s, sub_id)
        if not sub:
            return "Esa renovación ya no existe."
        plan = repo.get_plan(s, sub.plan_id) if sub.plan_id else None
        user_id = sub.user_id
        plan_nombre = plan.nombre if plan else "?"
        tiene_chat = bool(plan and plan.chat_ia)
        vence = (sub.fecha_vencimiento.strftime("%d/%m/%Y")
                 if sub.fecha_vencimiento else "?")

    if user_id:
        texto = (f"✅ ¡Tu suscripción «{plan_nombre}» fue renovada!\n"
                 f"Ahora válida hasta el {vence}.")
        kb = None
        if tiene_chat:
            texto += "\n\n💬 Puedes seguir chateando cuando quieras:"
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("💬 Empezar a chatear",
                                     callback_data="ir_chat_sub")]])
        else:
            texto += " ¡Gracias!"
        try:
            await context.bot.send_message(
                chat_id=int(user_id), text=texto, reply_markup=kb)
        except Exception:
            pass
    return f"✅ Renovación #{sub_id} activada (vence {vence})."


async def aprobar_renov_desde_notif(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ✅ Aprobar en la notificación de una renovación."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    sub_id = int(q.data.split(":")[1])
    resultado = await _aprobar_renov_core(context, sub_id)
    try:
        await q.edit_message_caption(caption=f"{q.message.caption}\n\n{resultado}")
    except Exception:
        try:
            await q.message.reply_text(resultado)
        except Exception:
            pass


async def rechazar_desde_notif(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ❌ Rechazar: muestra los motivos preestablecidos (o escribir uno)."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    sub_id = int(q.data.split(":")[1])
    try:
        await q.edit_message_caption(
            caption=f"{_caption_base(q.message.caption)}\n\n¿Por qué se rechaza?",
            reply_markup=_kb_motivos_rechazo("subrechm", sub_id))
    except Exception:
        await q.message.reply_text(
            "¿Por qué se rechaza?",
            reply_markup=_kb_motivos_rechazo("subrechm", sub_id))


async def cancelar_rechazo_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ◀️ Cancelar dentro del menú de motivos: vuelve a Aprobar/Rechazar."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    sub_id = int(q.data.split(":")[1])
    context.user_data.pop("rechazando_sub_id", None)
    try:
        await q.edit_message_caption(
            caption=_caption_base(q.message.caption),
            reply_markup=_kb_aprobar_rechazar_sub(sub_id))
    except Exception:
        pass


async def _finalizar_rechazo_sub(context, sub_id, motivo):
    """Marca la suscripción como rechazada y avisa al cliente con el motivo."""
    with context.bot_data["Session"]() as s:
        sub = repo.rechazar_suscripcion(s, sub_id, motivo)
        user_id = sub.user_id if sub else None
        plan = repo.get_plan(s, sub.plan_id) if sub and sub.plan_id else None
        plan_nombre = plan.nombre if plan else "?"
    if user_id:
        try:
            await context.bot.send_message(
                chat_id=int(user_id),
                text=(f"❌ Tu comprobante para «{plan_nombre}» fue rechazado.\n"
                      f"Motivo: {motivo}\n\n"
                      "Puedes volver a intentarlo con un comprobante válido."))
        except Exception:
            pass
    return user_id is not None


async def rechazar_sub_motivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El admin tocó un motivo preestablecido, o 'Otro motivo' (pide texto)."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    _, sub_id_txt, clave = q.data.split(":")
    sub_id = int(sub_id_txt)
    if clave == "otro":
        context.user_data["rechazando_sub_id"] = sub_id
        try:
            await q.edit_message_caption(
                caption=(f"{_caption_base(q.message.caption)}\n\n"
                         "✍️ Escríbeme el motivo del rechazo "
                         "(se lo enviaré al cliente)."))
        except Exception:
            await q.message.reply_text(
                "✍️ Escríbeme el motivo del rechazo (se lo enviaré al cliente).")
        return
    motivo = dict(repo.MOTIVOS_RECHAZO_PAGO).get(clave, "No especificado")
    await _finalizar_rechazo_sub(context, sub_id, motivo)
    try:
        await q.edit_message_caption(
            caption=(f"{_caption_base(q.message.caption)}\n\n"
                     f"❌ Suscripción #{sub_id} rechazada.\nMotivo: {motivo}"))
    except Exception:
        try:
            await q.message.reply_text(
                f"❌ Suscripción #{sub_id} rechazada. Motivo: {motivo}")
        except Exception:
            pass


async def _procesar_motivo_rechazo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el texto del motivo (caso 'Otro motivo') y notifica al cliente.
    Solo si hay rechazo en curso."""
    sub_id = context.user_data.get("rechazando_sub_id")
    if not sub_id:
        return False
    motivo = (update.message.text or "").strip()
    await _finalizar_rechazo_sub(context, sub_id, motivo)
    context.user_data.pop("rechazando_sub_id", None)
    await update.message.reply_text(
        f"❌ Suscripción #{sub_id} rechazada. Se avisó al cliente con el motivo.")
    return True


async def aprobar_pedido_desde_notif(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ✅ Aprobar pago junto al comprobante del pedido (fuera del panel)."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    pedido_id = int(q.data.split(":")[1])
    from .admin import _entregar_digitales
    with context.bot_data["Session"]() as s:
        p = repo.cambiar_estado_pedido(s, pedido_id, "pago_recibido")
        if not p:
            return await q.edit_message_caption(caption="Ese pedido ya no existe.")
        user_id = p.user_id
    try:
        await context.bot.send_message(
            chat_id=user_id, text="✅ Tu pago fue aprobado. Preparando tu pedido…")
    except Exception:
        pass
    # entrega automática de productos digitales, si los hay
    await _entregar_digitales(context, pedido_id, user_id)
    try:
        await q.edit_message_caption(
            caption=f"{q.message.caption}\n\n✅ Pago aprobado (pedido #{pedido_id}).")
    except Exception:
        try:
            await q.message.reply_text(f"✅ Pago aprobado (pedido #{pedido_id}).")
        except Exception:
            pass


async def rechazar_pedido_desde_notif(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ❌ Rechazar junto al comprobante del pedido: muestra los motivos."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    pedido_id = int(q.data.split(":")[1])
    try:
        await q.edit_message_caption(
            caption=f"{_caption_base(q.message.caption)}\n\n¿Por qué se rechaza?",
            reply_markup=_kb_motivos_rechazo("pedrechm", pedido_id))
    except Exception:
        await q.message.reply_text(
            "¿Por qué se rechaza?",
            reply_markup=_kb_motivos_rechazo("pedrechm", pedido_id))


async def cancelar_rechazo_pedido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón ◀️ Cancelar dentro del menú de motivos: vuelve a Aprobar/Rechazar."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    pedido_id = int(q.data.split(":")[1])
    context.user_data.pop("rechazando_pedido_id", None)
    try:
        await q.edit_message_caption(
            caption=_caption_base(q.message.caption),
            reply_markup=_kb_aprobar_rechazar_pedido(pedido_id))
    except Exception:
        pass


async def _finalizar_rechazo_pedido(context, pedido_id, motivo):
    """Rechaza el pedido: lo CANCELA, devuelve el stock y avisa al cliente.

    v93 — antes volvía a 'pendiente_pago' con el motivo, pero como la cola y el
    contador de 'pedidos por revisar' cuentan todos los pendiente_pago, el
    pedido rechazado quedaba estancado ahí para siempre (y el reenvío del cliente
    crea un pedido NUEVO, dejando el viejo huérfano). Ahora rechazar = cancelar:
    se va limpio de la cola y las unidades vuelven al stock. Si el cliente quiere
    reintentar, hace un pedido nuevo (que es lo que ya pasaba de todas formas)."""
    with context.bot_data["Session"]() as s:
        p = repo.cambiar_estado_pedido(s, pedido_id, "cancelado",
                                       motivo_rechazo=motivo)
        user_id = p.user_id if p else None
        # devolver al stock las unidades del pedido rechazado (igual que al
        # cancelar a mano). Solo toca productos con stock finito.
        if p:
            repo.restaurar_stock_pedido(s, pedido_id)
    if user_id:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=("⚠️ Tu comprobante no pudo ser verificado y el pedido "
                      "fue rechazado.\n"
                      f"Motivo: {motivo}\n\n"
                      "Si crees que es un error o quieres intentarlo de nuevo, "
                      "vuelve a hacer el pedido o contáctanos."))
        except Exception:
            pass
    return user_id is not None


async def rechazar_pedido_motivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El admin tocó un motivo preestablecido, o 'Otro motivo' (pide texto)."""
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    _, pedido_id_txt, clave = q.data.split(":")
    pedido_id = int(pedido_id_txt)
    if clave == "otro":
        context.user_data["rechazando_pedido_id"] = pedido_id
        try:
            await q.edit_message_caption(
                caption=(f"{_caption_base(q.message.caption)}\n\n"
                         "✍️ Escríbeme el motivo del rechazo "
                         "(se lo enviaré al cliente)."))
        except Exception:
            await q.message.reply_text(
                "✍️ Escríbeme el motivo del rechazo (se lo enviaré al cliente).")
        return
    motivo = dict(repo.MOTIVOS_RECHAZO_PAGO).get(clave, "No especificado")
    await _finalizar_rechazo_pedido(context, pedido_id, motivo)
    try:
        await q.edit_message_caption(
            caption=(f"{_caption_base(q.message.caption)}\n\n"
                     f"❌ Rechazado (pedido #{pedido_id}).\nMotivo: {motivo}"))
    except Exception:
        try:
            await q.message.reply_text(
                f"❌ Pedido #{pedido_id} rechazado. Motivo: {motivo}")
        except Exception:
            pass


async def _procesar_motivo_rechazo_pedido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el texto del motivo (caso 'Otro motivo') y notifica al cliente.
    Solo si hay rechazo de PEDIDO en curso."""
    pedido_id = context.user_data.get("rechazando_pedido_id")
    if not pedido_id:
        return False
    motivo = (update.message.text or "").strip()
    await _finalizar_rechazo_pedido(context, pedido_id, motivo)
    context.user_data.pop("rechazando_pedido_id", None)
    await update.message.reply_text(
        f"❌ Pedido #{pedido_id} rechazado. Se avisó al cliente con el motivo.")
    return True


async def ir_chat_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El cliente tocó 'Empezar a chatear' tras la aprobación: activa el modo chat."""
    q = update.callback_query
    await q.answer()
    ya = bool(context.user_data.get("modo_chat_ia"))
    context.user_data["modo_chat_ia"] = True
    context.user_data.pop("ia_historial", None)
    await q.message.reply_text(
        "💬 Chat activado. Escríbeme tu consulta cuando quieras.\n\n"
        "_(Para salir, toca 🏠 Menú principal)_",
        reply_markup=_kb_persistente(context))
    if not ya:
        await _notificar_entrada_chat(context, update.effective_user)


async def recibir_comprobante(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # v45: en grupos sin "responder", el bot ignora también las fotos/archivos
    # (si no, una imagen cualquiera en el grupo podría entrar al flujo de pago).
    if not _puede_atender(update, context):
        return
    # ¿comprobante de una renovación?
    if context.user_data.get("esperando_comprobante_renov"):
        return await _recibir_comprobante_renov(update, context)
    # ¿comprobante de una suscripción?
    if context.user_data.get("esperando_comprobante_sub"):
        return await _recibir_comprobante_sub(update, context)
    if not context.user_data.get("esperando_comprobante"):
        return
    msg = update.message
    file_id = None
    if msg.photo:
        file_id = msg.photo[-1].file_id
    elif msg.document:
        file_id = msg.document.file_id
    if not file_id:
        return await msg.reply_text("Envía una foto o archivo del comprobante.")

    carrito = _carrito(context)
    if not carrito:
        context.user_data["esperando_comprobante"] = False
        return await msg.reply_text("Tu carrito está vacío.")

    # última verificación antes de crear el pedido: si algo se ocultó/agotó
    # entre que tocó pagar y subió el comprobante, sacarlo y avisar.
    quitados = _depurar_carrito(context)
    if quitados:
        carrito = _carrito(context)
        nombres = ", ".join(quitados)
        if not carrito:
            context.user_data["esperando_comprobante"] = False
            return await msg.reply_text(
                f"⚠️ «{nombres}» ya no está disponible, así que no se pudo "
                "completar el pedido. Tu carrito quedó vacío. Disculpa la molestia.")
        await msg.reply_text(
            f"⚠️ «{nombres}» ya no está disponible y se quitó del pedido. "
            "Sigo con el resto.")

    user = update.effective_user
    cupon_id = context.user_data.get("cupon_aplicado_id")
    with context.bot_data["Session"]() as s:
        u = repo.get_or_create_usuario(s, user.id, user.username, user.full_name)
        cupon = repo.get_cupon(s, cupon_id) if cupon_id else None
        # el total del pedido lleva los descuentos reales (plan + cupón)
        total, _desglose = _resumen_checkout(s, user.id, carrito, cupon, _pais(context))
        datos_cliente = {
            "nombre": u.nombre, "email": u.email, "telefono": u.telefono,
        }
        # envío físico (v58): la dirección viaja con el pedido
        if context.user_data.get("direccion"):
            datos_cliente["direccion"] = context.user_data["direccion"]
        if cupon:
            datos_cliente["cupon"] = cupon.codigo
        pedido = repo.crear_pedido(
            s, user.id, carrito, total, datos_cliente, file_id)
        if cupon:
            repo.usar_cupon(s, cupon.id)  # el uso se descuenta recién aquí
        admin_id = repo.get_config(s, "admin_id")
        pedido_id = pedido.id

    # v81 — si el pedido salió de un ⚡ Comprar ahora, el carrito de acá tenía
    # SOLO ese producto. Vaciarlo a secas le borraría lo que el cliente ya tenía
    # guardado antes de la compra directa: se lo devolvemos.
    if not _restaurar_carrito_previo(context):
        context.user_data["carrito"] = []
    context.user_data["esperando_comprobante"] = False
    context.user_data.pop("cupon_aplicado_id", None)
    # envío físico (v58): limpiar la dirección. Si no, un pedido siguiente de
    # puros digitales saldría con la dirección pegada del pedido anterior.
    context.user_data.pop("direccion", None)
    context.user_data.pop("esperando_direccion", None)

    await msg.reply_text(
        f"✅ Comprobante recibido (Pedido #{pedido_id}).\n"
        "Está en revisión, normalmente son minutos. Te avisaremos cuando se apruebe.",
        reply_markup=_kb_persistente(context))

    # notificar al admin con botones de aprobación directos
    if admin_id:
        try:
            await context.bot.send_photo(
                chat_id=int(admin_id), photo=file_id,
                caption=(f"📢 Nuevo pedido #{pedido_id}\n"
                         f"Usuario: {user.full_name} (@{user.username})\n"
                         f"Total: {fmt_clp(total, _pais(context))}"),
                reply_markup=_kb_aprobar_rechazar_pedido(pedido_id))
        except Exception:
            pass


# ---------- /estado ----------

async def cmd_estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _puede_atender(update, context):
        return   # grupo vigilado sin "responder": el bot no contesta
    user = update.effective_user
    with context.bot_data["Session"]() as s:
        pedidos = repo.pedidos_de_usuario(s, user.id)
    if not pedidos:
        return await update.message.reply_text("No tienes pedidos aún.")
    nombres = {
        "pendiente_pago": "⏳ Pendiente de aprobación",
        "pago_recibido": "✅ Pago aprobado, en preparación",
        "en_preparacion": "🔧 En preparación",
        "entregado": "📦 Entregado",
        "cancelado": "❌ Cancelado",
    }
    lineas = ["Tus pedidos:", ""]
    for p in pedidos[:10]:
        lineas.append(f"Pedido #{p.id} — {fmt_clp(p.precio_total, _pais(context))} — "
                      f"{nombres.get(p.estado, p.estado)}")
    await update.message.reply_text("\n".join(lineas))


# ---------- asistente de ventas (IA) ----------

async def abrir_asesor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botón '💬 Hablar con asesor': activa el modo chat con la IA."""
    context.user_data["modo_asesor"] = True
    context.user_data["ia_historial"] = []
    with context.bot_data["Session"]() as s:
        saludo = ia_asistente._respuesta_demo("hola", s, context.bot_data.get("nombre", "la tienda"))
    await update.message.reply_text(
        saludo + "\n\n_(Para volver al menú, toca 🏠 Menú principal)_",
        reply_markup=_kb_persistente(context))


async def abrir_chat_ia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Botón de chat IA por suscripción. Verifica que el cliente tenga un plan
    de chat IA vigente. Si lo tiene, abre el chat; si no, ofrece suscribirse.
    """
    user = update.effective_user
    with context.bot_data["Session"]() as s:
        sub, plan = repo.plan_ia_activo(s, user.id)
        nombre_plan = plan.nombre if plan else ""
        vence = sub.fecha_vencimiento if sub else None
    if not plan:
        # no tiene acceso: mostrar los planes disponibles
        await update.message.reply_text(
            "🔒 El chat es exclusivo para suscriptores.\n"
            "Mira los planes disponibles y suscríbete para activarlo.")
        return await mostrar_suscripciones(update, context)

    ya = bool(context.user_data.get("modo_chat_ia"))
    context.user_data["modo_chat_ia"] = True
    context.user_data["ia_historial"] = []
    vence_txt = vence.strftime("%d/%m/%Y %H:%M") + " UTC" if vence else "—"
    with context.bot_data["Session"]() as s:
        aviso = repo.get_config(s, "aviso_privacidad_chat", "")
        aviso_iv = repo.get_config(s, "aviso_intervencion_chat", "")
    # avisos que se muestran UNA vez al entrar: privacidad + posible intervención
    extras = "".join(f"\n\n{a}" for a in (aviso, aviso_iv) if a)
    await update.message.reply_text(
        f"✅ Chat «{nombre_plan}» activado (vigente hasta {vence_txt}).\n"
        "Escríbeme tu consulta cuando quieras.\n\n"
        "_(Para salir, toca 🏠 Menú principal)_" + extras,
        reply_markup=_kb_persistente(context))
    if not ya:
        await _notificar_entrada_chat(context, user, nombre_plan)


async def chat_asesor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Captura texto libre. Prioridad: cantidad custom > chat IA por suscripción
    > asistente de ventas genérico.
    """
    # 1) prioridad: cantidad custom en curso
    if context.user_data.get("esperando_cantidad"):
        return await recibir_cantidad_texto(update, context)

    # 1.2) prioridad: el cliente está escribiendo un código de cupón
    if context.user_data.get("esperando_cupon"):
        return await recibir_cupon_texto(update, context)

    texto = update.message.text
    user = update.effective_user

    # 1.4) INTERVENCIÓN HUMANA: si un humano tomó esta conversación, el mensaje
    # del cliente NO va a la IA: se guarda y se reenvía al admin. El cliente no
    # percibe la transición (el traspaso de soporte es fluido; ya se le avisó al
    # entrar al chat que alguien del equipo puede sumarse).
    if context.user_data.get("modo_chat_ia") or \
            context.user_data.get("modo_chat_ia_codigo"):
        with context.bot_data["Session"]() as s:
            tomada = repo.intervencion_activa(s, user.id)
        if tomada:
            with context.bot_data["Session"]() as s:
                repo.guardar_mensaje_chat(s, user.id, "user", texto,
                                          origen="humano")
                admin_id = repo.get_config(s, "admin_id")
            if admin_id:
                nombre = user.full_name or (f"@{user.username}" if user.username else str(user.id))
                try:
                    await context.bot.send_message(
                        chat_id=int(admin_id),
                        text=(f"💬 [{nombre} · id {user.id}]\n{texto}"),
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton(
                                "🤖 Devolver a la IA",
                                callback_data=f"iv:soltar:{user.id}")]]))
                except Exception:
                    pass
            # el cliente no recibe respuesta automática: responde el humano
            return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")

    # 1.5) canje de código de sesión en un paso. Manda la validación REAL contra
    # la BD: si el texto es un código existente y activo, se activa el chat. La
    # heurística parece_codigo_sesion() es solo el prefiltro barato; NO decide.
    #
    # FIX v86: antes, si el texto "tenía pinta" de código pero no existía, se
    # cortaba con "código no válido" y el mensaje NO llegaba a la IA. El problema
    # es que palabras normales de 8 letras ("pregunta", "entregas", "mensajes",
    # "descarga") tienen la misma forma que un código sin prefijo: el cliente
    # escribía "pregunta" y recibía un error en vez de respuesta. Ahora el error
    # solo se muestra cuando el texto es INEQUÍVOCAMENTE un código (con prefijo o
    # con dígitos); una palabra normal cae al flujo de IA de más abajo.
    #
    # Además ya no se entra acá si el cliente está en un chat por código en curso
    # (modo_chat_ia_codigo): en ese caso cada mensaje debe ir al puente (1.6).
    if not context.user_data.get("modo_chat_ia") \
            and not context.user_data.get("modo_chat_ia_codigo") \
            and repo.parece_codigo_sesion(texto):
        with context.bot_data["Session"]() as s:
            cod = repo.validar_codigo_sesion(s, texto)
            if cod:
                plan = repo.get_plan(s, cod.plan_id) if cod.plan_id else None
                nombre_plan = plan.nombre if plan else "Chat"
                # FIX v44: re-ligar el código al usuario REAL antes de marcarlo
                # usado. Antes se marcaba usado aquí y el puente (que re-liga
                # solo si NO está usado) ya nunca corregía el user_id: el
                # historial quedaba pegado a quien generó el código (el admin)
                # y las memorias de clientes distintos se mezclaban.
                if not cod.usado and cod.user_id != user.id:
                    repo.get_or_create_usuario(s, user.id, user.username,
                                               user.full_name)
                    cod.user_id = user.id
                    s.commit()
                repo.marcar_sesion_usada(s, texto)
        if cod:
            # activar modo chat por código; los siguientes mensajes van al puente
            context.user_data["modo_chat_ia_codigo"] = texto.strip().upper()
            context.user_data.pop("ia_historial", None)
            with context.bot_data["Session"]() as s:
                aviso = repo.get_config(s, "aviso_privacidad_chat", "")
                aviso_iv = repo.get_config(s, "aviso_intervencion_chat", "")
            extras = "".join(f"\n\n{a}" for a in (aviso, aviso_iv) if a)
            await _notificar_entrada_chat(context, user, nombre_plan)
            return await update.message.reply_text(
                f"✅ ¡Código válido! Chat «{nombre_plan}» activado.\n"
                "Escríbeme tu consulta cuando quieras.\n\n"
                "_(Para salir, toca 🏠 Menú principal)_" + extras,
                reply_markup=_kb_persistente(context))
        # el código NO existe. Solo avisamos "código no válido" si el texto era
        # inequívocamente un intento de código (con prefijo o con dígitos). Si era
        # una palabra normal, NO cortamos: cae al asistente de IA de más abajo.
        if repo.codigo_inequivoco(texto):
            return await update.message.reply_text(
                "Ese código no es válido o ya no está activo. "
                "Revisa que lo hayas escrito bien.",
                reply_markup=_kb_persistente(context))

    # 1.6) si ya está en chat activado por código, cada mensaje pasa por el puente
    if context.user_data.get("modo_chat_ia_codigo"):
        codigo = context.user_data["modo_chat_ia_codigo"]
        with context.bot_data["Session"]() as s:
            estado, respuesta = await ia_bridge.atender_por_codigo(
                s, codigo, texto, context,
                context.bot_data.get("nombre", "la tienda"), user_id=user.id)
        if estado == ia_bridge.CODIGO_INVALIDO:
            # el código fue revocado en medio de la conversación
            context.user_data.pop("modo_chat_ia_codigo", None)
        return await update.message.reply_text(
            respuesta, reply_markup=_kb_persistente(context))

    # 2) chat IA por suscripción: validar que siga vigente EN CADA mensaje
    if context.user_data.get("modo_chat_ia"):
        respuesta_ia = None
        with context.bot_data["Session"]() as s:
            sub, plan = repo.plan_ia_activo(s, user.id)
            # el acceso se corta SIEMPRE al vencer, esté o no configurada la IA
            if not plan:
                respuesta_venc = ("⌛ Tu suscripción al chat ha vencido. "
                                  "Si quieres seguir, vuelve a suscribirte.")
            else:
                # modo inmersivo: el personaje manda. NO se le inyecta el
                # contexto comercial (compras/suscripciones) ni las Pautas de
                # asesor, que rompían el personaje y hacían rechazar el rolplay.
                inmersivo = bool(getattr(plan, "ia_inmersivo", False))
                hechos = ("" if inmersivo
                          else repo.resumen_hechos_cliente(s, user.id))
                system_prompt = ia_asistente.construir_system_prompt_plan(
                    plan, context.bot_data.get("nombre", "la tienda"),
                    hechos_cliente=hechos, inmersivo=inmersivo)
                # historial persistente desde la BD (sobrevive reinicios)
                historial = repo.cargar_historial_chat(s, user.id)
                respuesta_ia = await ia_asistente._llamar_ia(
                    system_prompt, historial, texto, s, modelo=plan.ia_modelo,
                    user_id=user.id, origen="chat", bot_data=context.bot_data)
                if respuesta_ia is not None:
                    # persistir el intercambio para la memoria entre sesiones
                    repo.guardar_mensaje_chat(s, user.id, "user", texto,
                                              plan_id=plan.id)
                    repo.guardar_mensaje_chat(s, user.id, "assistant",
                                              respuesta_ia, plan_id=plan.id)
        # cortar acceso fuera del 'with' para no dejar la sesión abierta
        if not plan:
            context.user_data["modo_chat_ia"] = False
            return await update.message.reply_text(
                respuesta_venc, reply_markup=_kb_persistente(context))
        if respuesta_ia is None:
            respuesta = ("⚠️ El chat con IA no está disponible en este momento "
                         "(el negocio aún no lo ha configurado). Intenta más tarde.")
        else:
            respuesta = respuesta_ia
        return await update.message.reply_text(
            respuesta, reply_markup=_kb_persistente(context))

    # 3) asistente de ventas genérico (siempre disponible para texto libre)
    with context.bot_data["Session"]() as s:
        respuesta = await ia_asistente.responder(
            texto, context, s, context.bot_data.get("nombre", "la tienda"),
            user_id=user.id)
    await update.message.reply_text(respuesta, reply_markup=_kb_persistente(context))


# ---------- router de callbacks simples ----------

async def cb_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = update.callback_query.data
    if data == "menu":
        return await mostrar_menu(update, context)
    if data == "carrito":
        return await ver_carrito(update, context)
    if data == "vaciar":
        return await cb_vaciar(update, context)
    if data == "pagar":
        return await cb_pagar(update, context)
    if data == "ya_pague":
        return await cb_ya_pague(update, context)
    if data == "cancelar_pago":
        return await cb_cancelar_pago(update, context)
    if data == "noop":
        return await update.callback_query.answer()


# ---------- registro de handlers ----------

# ---------- suscripciones (cliente) ----------

def _texto_plan(p, pais=moneda.PAIS_DEFAULT):
    lineas = [f"⭐ *{p.nombre}* — {fmt_clp(p.precio, pais)}"]
    if p.descripcion:
        lineas.append(p.descripcion)
    benef = []
    if p.descuento_porcentaje:
        benef.append(f"{p.descuento_porcentaje}% de descuento en tus compras")
    if p.items_gratis_por_ciclo:
        benef.append(f"{p.items_gratis_por_ciclo} ítem(s) gratis por ciclo")
    if benef:
        lineas.append("Incluye: " + "; ".join(benef))
    dur = repo.fmt_duracion(
        getattr(p, "dias_duracion", 0) or 0,
        getattr(p, "horas_duracion", 0) or 0,
        getattr(p, "minutos_duracion", 0) or 0)
    lineas.append(f"Duración: {dur}")
    return "\n".join(lineas)


async def mostrar_suscripciones(update, context):
    """Lista los planes disponibles y el estado de la suscripción del cliente."""
    user = update.effective_user
    with context.bot_data["Session"]() as s:
        planes = repo.listar_planes(s, solo_activos=True)
        sub = repo.suscripcion_activa(s, user.id)
        restantes = repo.items_gratis_restantes(s, user.id) if sub else 0
        plan_actual = repo.get_plan(s, sub.plan_id) if sub else None

    if not planes:
        txt = "Por ahora no hay planes de suscripción disponibles."
        return await _responder(update, txt, _kb_persistente(context))

    partes = []
    if sub and plan_actual:
        vence = sub.fecha_vencimiento.strftime("%d/%m/%Y") if sub.fecha_vencimiento else "?"
        partes.append(
            f"✅ Tienes activa: *{plan_actual.nombre}* (vence {vence}).")
        if plan_actual.items_gratis_por_ciclo:
            partes.append(f"Ítems gratis disponibles este ciclo: {restantes}")
        partes.append("")
    partes.append("Planes disponibles:")
    txt = "\n".join(partes)

    filas = [[InlineKeyboardButton(f"{p.nombre} — {fmt_clp(p.precio, _pais(context))}",
                                   callback_data=f"sub:ver:{p.id}")]
             for p in planes]
    # si el cliente tiene un plan de chat vigente, ofrecer entrar aquí mismo
    if plan_actual and getattr(plan_actual, "chat_ia", False):
        filas.insert(0, [InlineKeyboardButton(
            "💬 Entrar al chat", callback_data="sub:chat")])
    kb = InlineKeyboardMarkup(filas)
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(txt, reply_markup=kb, parse_mode="Markdown")
    else:
        await update.message.reply_text(txt, reply_markup=kb, parse_mode="Markdown")


async def cb_suscripciones(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Callbacks sub:ver:<id> y sub:pagar:<id>."""
    q = update.callback_query
    await q.answer()
    partes = q.data.split(":")
    accion = partes[1]

    if accion == "chat":
        # entrar al chat desde la pantalla de suscripciones (valida vigencia)
        user = update.effective_user
        with context.bot_data["Session"]() as s:
            sub, plan = repo.plan_ia_activo(s, user.id)
            nombre_plan = plan.nombre if plan else ""
            vence = sub.fecha_vencimiento if sub else None
        if not plan:
            return await q.edit_message_text(
                "Tu acceso al chat no está activo. Suscríbete para activarlo.")
        ya = bool(context.user_data.get("modo_chat_ia"))
        context.user_data["modo_chat_ia"] = True
        context.user_data["ia_historial"] = []
        vence_txt = vence.strftime("%d/%m/%Y %H:%M") + " UTC" if vence else "—"
        with context.bot_data["Session"]() as s:
            aviso = repo.get_config(s, "aviso_privacidad_chat", "")
            aviso_iv = repo.get_config(s, "aviso_intervencion_chat", "")
        extras = "".join(f"\n\n{a}" for a in (aviso, aviso_iv) if a)
        if not ya:
            await _notificar_entrada_chat(context, user, nombre_plan)
        return await q.edit_message_text(
            f"✅ Chat «{nombre_plan}» activado (vigente hasta {vence_txt}).\n"
            "Escríbeme tu consulta cuando quieras.\n"
            "(Para salir, toca 🏠 Menú principal)" + extras)

    if accion == "ver":
        plan_id = int(partes[2])
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
        if not p:
            return await q.edit_message_text("Plan no encontrado.")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Suscribirme (pago por transferencia)",
                                  callback_data=f"sub:pagar:{p.id}")],
            [InlineKeyboardButton("← Volver", callback_data="sub:lista")],
        ])
        return await q.edit_message_text(
            _texto_plan(p, _pais(context)), reply_markup=kb, parse_mode="Markdown")

    if accion == "lista":
        return await mostrar_suscripciones(update, context)

    if accion == "pagar":
        plan_id = int(partes[2])
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            instrucciones = _texto_metodos_pago(
                s,
                repo.get_config(
                    s, "instrucciones_pago",
                    "Transfiere y luego envía aquí la foto del comprobante."))
        # FIX v44: si el dueño borró el plan entre que el cliente lo vio y tocó
        # pagar, antes reventaba con p.nombre de None. Ahora avisa y vuelve.
        if not p:
            return await q.edit_message_text(
                "Ese plan ya no está disponible. Mira los planes vigentes:",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⭐ Ver planes", callback_data="sub:lista")]]))
        context.user_data["suscribiendo_plan_id"] = plan_id
        context.user_data["esperando_comprobante_sub"] = True
        # v64 — acá faltaba el 🏦: la pantalla de suscripción mostraba la cuenta
        # UNA vez y sin ningún botón. Si el cliente scrolleaba o se iba al banco
        # y volvía, no tenía cómo recuperar los datos de transferencia.
        return await _editar_md_seguro(
            q,
            f"Para suscribirte a *{p.nombre}* ({fmt_clp(p.precio, _pais(context))}):\n\n"
            f"{instrucciones}\n\n"
            "Cuando termines, envía aquí la *foto del comprobante*.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏦 Ver datos de transferencia",
                                      callback_data="ver_datos_pago")],
                [InlineKeyboardButton("← Volver a los planes",
                                      callback_data="sub:lista")]]))


async def _responder(update, texto, kb):
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(texto, reply_markup=kb)
    else:
        await update.message.reply_text(texto, reply_markup=kb)



# ---------- ENVÍO FÍSICO (v58) ----------

async def _recibir_direccion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    El cliente escribió su dirección de envío.

    OJO: esto NO se registra como un MessageHandler propio. `router_botones` ya
    se come TODO el texto libre en group=1, y en python-telegram-bot solo corre
    el PRIMER handler que matchea dentro de un mismo group: un handler nuevo ahí
    nunca se ejecutaría (es el bug que costó las versiones v53-v55). Por eso se
    llama desde adentro de router_botones, que es quien recibe el texto.

    Devuelve True si consumió el mensaje (era una dirección), False si no.
    """
    if not context.user_data.get("esperando_direccion"):
        return False

    msg = update.message
    texto = (msg.text or "").strip() if msg else ""

    valida, error = repo.validar_direccion(texto)
    if not valida:
        await msg.reply_text(f"⚠️ {error}\n\nEscríbela de nuevo:")
        return True   # sigue esperando la dirección

    context.user_data["direccion"] = repo.formato_direccion_para_pedido(texto)
    context.user_data["esperando_direccion"] = False

    # dirección lista: ahora sí se le muestran los datos de pago
    user = update.effective_user
    carrito = _carrito(context)
    cupon_id = context.user_data.get("cupon_aplicado_id")
    cupon = None
    with context.bot_data["Session"]() as s:
        datos_pago = _datos_pago(s)
        if cupon_id:
            cupon = repo.get_cupon(s, cupon_id)
        total, desglose = _resumen_checkout(s, user.id, carrito, cupon, _pais(context))
    detalle = ("\n".join(desglose) + "\n") if desglose else ""

    await msg.reply_text(
        f"✅ Anotado. Te lo despachamos a:\n{context.user_data['direccion']}\n\n"
        f"💳 Datos de pago\n\n{datos_pago}\n\n"
        f"{detalle}"
        f"Total a pagar: {fmt_clp(total, _pais(context))}\n\n"
        "Cuando hayas pagado, toca el botón para subir tu comprobante.",
        reply_markup=_kb_confirmar_pago_con_cupon(bool(cupon)))
    return True


async def router_botones(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Un solo handler para toda la barra persistente. Busca el botón por su
    texto exacto y ejecuta la acción configurada. Si el texto no coincide con
    ningún botón, cae al asistente de ventas (texto libre).
    """
    # FIX v45: este handler era el culpable de que el bot contestara como
    # vendedor a los comentarios del grupo enlazado al canal. Ahora, en grupos,
    # solo atiende si el dueño encendió «🤖 Responder en el grupo» en Vigilancia
    # (default: NO → el bot solo vigila y se calla).
    if not _puede_atender(update, context):
        return

    # ENVÍO FÍSICO (v58): si estamos esperando la dirección, este texto ES la
    # dirección, no un botón ni una consulta al asistente.
    if await _recibir_direccion(update, context):
        return

    # PROPINA (v60): si estamos esperando el monto, este texto ES el monto.
    if await _recibir_propina(update, context):
        return

    texto = (update.message.text or "").strip()

    # ¿el admin tiene una conversación tomada? su texto va al cliente, no al bot.
    if _es_admin_ctx(update, context) and context.user_data.get("iv_cliente_activo"):
        if await admin_responde_cliente(update, context):
            return

    # ¿el admin está escribiendo el motivo de un rechazo? (fix v31: este texto
    # antes se lo comía el asistente de ventas y el rechazo quedaba a medias)
    if context.user_data.get("rechazando_sub_id") and _es_admin_ctx(update, context):
        if await _procesar_motivo_rechazo(update, context):
            return

    # v78: mismo intercepto, pero para el motivo de rechazo de un PEDIDO.
    if context.user_data.get("rechazando_pedido_id") and _es_admin_ctx(update, context):
        if await _procesar_motivo_rechazo_pedido(update, context):
            return

    with context.bot_data["Session"]() as s:
        botones = repo.listar_botones(s, solo_activos=True)
        elegido = next((b for b in botones if b.texto.strip() == texto), None)
        accion = elegido.accion if elegido else None
        categoria_id = elegido.categoria_id if elegido else None
        url = elegido.url if elegido else None
        texto_boton = elegido.texto.strip() if elegido else ""

    if accion == "abrir_menu":
        return await mostrar_menu(update, context)
    if accion == "ver_carrito":
        return await ver_carrito(update, context)
    if accion == "mi_pedido":
        return await cmd_estado(update, context)
    if accion == "asesor":
        return await abrir_asesor(update, context)
    if accion == "suscripciones":
        return await mostrar_suscripciones(update, context)
    if accion == "chat_ia":
        return await abrir_chat_ia(update, context)
    if accion == "abrir_categoria" and categoria_id:
        return await _mostrar_nivel(update, context, parent_id=categoria_id)
    if accion == "abrir_url" and url:
        # enlace puesto en la barra de abajo: mostrar botón clickeable inline
        return await update.message.reply_text(
            f"{texto_boton}:",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔗 Abrir", url=url)]]))

    # v60 — LA DUEÑA NO ES UNA CLIENTA.
    # Antes, si el dueño escribía cualquier cosa en su propio bot, le contestaba
    # el asistente de VENTAS ("cuéntame qué buscas y te ayudo a encontrar lo
    # ideal 😊"). Absurdo: es su bot, no está comprando. Ahora se le ofrece su
    # panel y se le deja tranquilo.
    if _es_admin_ctx(update, context):
        return await update.message.reply_text(
            "👋 Eres la dueña de este bot, así que no te voy a vender nada 🙂\n\n"
            "Escribe /admin para abrir tu panel.\n\n"
            "_Si quieres probar cómo lo ve un cliente, usa otra cuenta de "
            "Telegram: contigo el bot siempre se comporta como admin._",
            parse_mode="Markdown")

    # no era un botón: texto libre (cantidad custom o asistente)
    return await chat_asesor(update, context)


async def _notificar_entrada_chat(context, user, nombre_plan=""):
    """
    Avisa al admin UNA vez, cuando un cliente ENTRA al chat con IA (ya NO en cada
    mensaje: eso saturaba el chat del dueño). Trae el botón «🙋 Tomar» por si
    quiere intervenir. El toggle de config 'notificar_chat_en_vivo' (on/off) lo
    silencia por completo.

    Para leer la conversación entera, el dueño la ve/descarga desde la ficha del
    cliente (📊 ¿Cómo va el negocio? → cliente → 💬 Ver/descargar chat).
    """
    with context.bot_data["Session"]() as s:
        admin_id = repo.get_config(s, "admin_id")
        avisar = repo.get_config(s, "notificar_chat_en_vivo", "on")
    if not admin_id or (avisar or "on").lower() in ("off", "no", "0", "false"):
        return
    nombre = user.full_name or (f"@{user.username}" if user.username else str(user.id))
    plan_txt = f" «{nombre_plan}»" if nombre_plan else ""
    try:
        await context.bot.send_message(
            chat_id=int(admin_id),
            text=f"🟢 Entró al chat{plan_txt}: {nombre} (id {user.id})",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🙋 Tomar conversación",
                                     callback_data=f"iv:tomar:{user.id}")]]))
    except Exception:
        pass


async def cb_intervencion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Toggle de intervención humana (solo admin). callbacks:
      iv:tomar:<user_id>   -> el humano toma la conversación de ese cliente
      iv:soltar:<user_id>  -> la devuelve a la IA

    El cambio NO se le notifica al cliente (traspaso de soporte fluido; el
    cliente ya fue avisado al entrar de que alguien del equipo puede sumarse).
    Tras tomar, el admin responde a ese cliente escribiendo aquí; se enruta al
    cliente activo guardado en su user_data.
    """
    q = update.callback_query
    if not _es_admin_ctx(update, context):
        return await q.answer("⛔ Solo el administrador puede hacer esto.",
                              show_alert=True)
    await q.answer()
    _, accion, uid_str = q.data.split(":")
    uid = int(uid_str)

    # v73 — si el super admin apagó el módulo de intervención, no se puede
    # TOMAR una conversación nueva (soltar siempre se permite, para no dejar
    # a nadie atrapado si ya la había tomado antes de apagarse el permiso).
    if accion == "tomar":
        CentralSession = context.bot_data.get("CentralSession")
        tenant_id = context.bot_data.get("tenant_id")
        if CentralSession is not None and tenant_id is not None:
            from ..db import central
            try:
                with CentralSession() as cs:
                    permitido = central.feature_habilitada(
                        cs, tenant_id, "feat_intervencion")
            except Exception:
                permitido = True
            if not permitido:
                return await q.answer(
                    "⛔ La intervención manual está desactivada para este "
                    "negocio (contacta al super admin).", show_alert=True)

    with context.bot_data["Session"]() as s:
        if accion == "tomar":
            repo.tomar_conversacion(s, uid)
        else:
            repo.soltar_conversacion(s, uid)

    if accion == "tomar":
        # el admin queda "hablando con" este cliente: sus próximos textos van a él
        context.user_data["iv_cliente_activo"] = uid
        try:
            await q.edit_message_text(
                f"{q.message.text}\n\n🙋 Tomaste esta conversación. Lo que escribas "
                "aquí le llegará al cliente. Toca «Devolver a la IA» para soltar.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🤖 Devolver a la IA",
                                         callback_data=f"iv:soltar:{uid}")]]))
        except Exception:
            pass
    else:
        if context.user_data.get("iv_cliente_activo") == uid:
            context.user_data.pop("iv_cliente_activo", None)
        try:
            await q.edit_message_text(
                f"{q.message.text}\n\n🤖 Conversación devuelta a la IA.")
        except Exception:
            pass


async def admin_responde_cliente(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Si el admin tiene una conversación tomada (iv_cliente_activo), su texto libre
    se reenvía a ese cliente como respuesta del asesor y se guarda en el historial
    con origen 'humano'. Devuelve True si consumió el mensaje.
    """
    uid = context.user_data.get("iv_cliente_activo")
    if not uid:
        return False
    texto = update.message.text or ""
    with context.bot_data["Session"]() as s:
        activa = repo.intervencion_activa(s, uid)
    if not activa:
        context.user_data.pop("iv_cliente_activo", None)
        return False
    try:
        await context.bot.send_message(chat_id=uid, text=texto)
    except Exception:
        await update.message.reply_text(
            "⚠️ No pude entregarle el mensaje al cliente.")
        return True
    with context.bot_data["Session"]() as s:
        repo.guardar_mensaje_chat(s, uid, "assistant", texto, origen="humano")
    await update.message.reply_text("✅ Enviado al cliente.")
    return True


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /id — dice el chat_id del chat donde se escribe, y de paso revela si el
    admin_id configurado calza con quien lo escribe (v51).

    Para qué existe: para dar de alta un grupo en el panel hay que saber su
    chat_id, y con el bot corriendo `getUpdates` sale vacío (el propio bot ya
    consumió esas actualizaciones). Este comando lo resuelve sin apagar nada.

    POR QUÉ RESPONDE SIEMPRE (corrección v51):
    En v50 este comando callaba si quien lo escribía no era el dueño. Mal diseño:
    cuando el admin_id guardado no coincidía con la cuenta real del dueño, /id se
    quedaba mudo y era IMPOSIBLE distinguir "no eres el dueño" de "el bot está
    roto". Le pasó a Alvaro y nos costó varias vueltas.

    Ahora responde siempre: un chat_id no es un secreto (cualquier miembro del
    grupo puede sacarlo con otras herramientas), y a cambio el comando sirve para
    diagnosticarse a sí mismo. Al dueño le muestra además si su admin_id calza.
    """
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None or update.message is None:
        return

    etiquetas = {
        "private": "chat privado",
        "group": "grupo",
        "supergroup": "supergrupo (el de comentarios de un canal es de este tipo)",
        "channel": "canal de difusión",
    }
    tipo = chat.type
    admin_id = context.bot_data.get("admin_id")
    es_admin = bool(admin_id) and user.id == admin_id

    with context.bot_data["Session"]() as s:
        canal = repo.get_canal_por_chat_id(s, str(chat.id))

    lineas = [
        "🆔 *Datos de este chat*",
        "",
        f"chat\\_id: `{chat.id}`",
        f"Tipo: {etiquetas.get(tipo, tipo)}",
        f"Nombre: {chat.title or '—'}",
        "",
        f"Tu user\\_id: `{user.id}`",
    ]

    # el chequeo que resuelve el problema de raíz: ¿el bot te reconoce como dueño?
    if user.id == 136817688:
        # @Channel_Bot: Telegram atribuye a ESTE id los mensajes enviados "en
        # nombre del canal". No es una persona. Si aparece acá, es que en el
        # grupo estás escribiendo con la identidad del CANAL, no con tu cuenta,
        # y por eso el bot no puede reconocerte como dueño.
        lineas.append(
            "⚠️ *Estás escribiendo como EL CANAL, no con tu cuenta.*\n\n"
            "Ese user\\_id (136817688) es la cuenta de servicio de Telegram para "
            "los mensajes firmados por un canal, no una persona.\n\n"
            "Junto al campo de escribir hay un selector de identidad: cámbialo "
            "de «el canal» a *tu cuenta personal* y escribe /id otra vez.")
    elif not admin_id:
        lineas.append("⚠️ Este bot NO tiene admin\\_id configurado.")
    elif es_admin:
        lineas.append("✅ Eres el dueño configurado de este bot.")
    else:
        lineas.append(
            f"❌ *El bot NO te reconoce como dueño.*\n"
            f"admin\\_id guardado: `{admin_id}`\n"
            f"Tu user\\_id: `{user.id}`\n"
            f"No calzan. Por eso /admin y otras funciones de dueño no te "
            f"responden. Corrígelo en /superadmin → el negocio → "
            f"👤 Cambiar dueño.")

    lineas.append("")
    if canal:
        lineas.append(
            f"✅ Este chat ya está dado de alta como «{canal.nombre or chat.id}».")
        lineas.append("Configúralo en /admin → 📢 Administrar canal/grupo.")
    else:
        lineas.append("⚠️ Este chat *NO* está dado de alta en el panel.")
        lineas.append("Para vigilarlo: /admin → 📢 Administrar canal/grupo → "
                      "➕ Agregar, y pega el chat\\_id de arriba.")

    if tipo == "channel":
        lineas.append("")
        lineas.append("💡 Este es el CANAL. Para moderar los comentarios, el que "
                      "debes dar de alta es el GRUPO enlazado: escribe /id ahí.")

    await update.message.reply_text("\n".join(lineas), parse_mode="Markdown")


def register(app):
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("estado", cmd_estado))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CallbackQueryHandler(cb_categoria, pattern=r"^cat:"))
    # v67 — quitar UN producto del carro (no vaciar todo)
    app.add_handler(CallbackQueryHandler(cb_quitar_item, pattern=r"^quitar:\d+$"))
    app.add_handler(CallbackQueryHandler(cb_producto, pattern=r"^prod:"))
    app.add_handler(CallbackQueryHandler(cb_variante, pattern=r"^var:"))
    app.add_handler(CallbackQueryHandler(cb_cantidad, pattern=r"^qty:"))
    # v81 — ⚡ Comprar ahora (salta el carrito)
    app.add_handler(CallbackQueryHandler(cb_comprar_ahora,
                                         pattern=r"^comprar:\d+$"))
    app.add_handler(CallbackQueryHandler(
        cb_router, pattern=r"^(menu|carrito|vaciar|pagar|ya_pague|cancelar_pago|noop)$"))
    app.add_handler(CallbackQueryHandler(cb_cupon_ingresar,
                                         pattern=r"^cupon_ingresar$"))
    # v62 — 🏦 Ver datos de transferencia
    app.add_handler(CallbackQueryHandler(cb_ver_datos_pago,
                                         pattern=r"^ver_datos_pago$"))
    app.add_handler(CallbackQueryHandler(cb_suscripciones, pattern=r"^sub:"))
    # aprobar/rechazar desde la notificación del comprobante (fuera del panel)
    app.add_handler(CallbackQueryHandler(aprobar_desde_notif, pattern=r"^subaprob:"))
    app.add_handler(CallbackQueryHandler(rechazar_desde_notif, pattern=r"^subrech:"))
    # v78: motivos preestablecidos de rechazo (suscripción)
    app.add_handler(CallbackQueryHandler(rechazar_sub_motivo, pattern=r"^subrechm:"))
    app.add_handler(CallbackQueryHandler(cancelar_rechazo_sub, pattern=r"^subcancelrech:"))
    # aprobación directa de pedidos (botón junto al comprobante, fuera del panel)
    app.add_handler(CallbackQueryHandler(aprobar_pedido_desde_notif, pattern=r"^pedaprob:"))
    app.add_handler(CallbackQueryHandler(rechazar_pedido_desde_notif, pattern=r"^pedrech:"))
    # v78: motivos preestablecidos de rechazo (pedido)
    app.add_handler(CallbackQueryHandler(rechazar_pedido_motivo, pattern=r"^pedrechm:"))
    app.add_handler(CallbackQueryHandler(cancelar_rechazo_pedido, pattern=r"^pedcancelrech:"))
    # renovación en un toque (Fase 3): iniciar + aprobar
    app.add_handler(CallbackQueryHandler(iniciar_renovacion, pattern=r"^renovar:"))
    app.add_handler(CallbackQueryHandler(aprobar_renov_desde_notif, pattern=r"^renaprob:"))
    app.add_handler(CallbackQueryHandler(ir_chat_sub, pattern=r"^ir_chat_sub$"))
    # intervención humana (toggle silencioso, solo admin)
    app.add_handler(CallbackQueryHandler(cb_intervencion, pattern=r"^iv:(tomar|soltar):"))

    # comprobante (foto/documento) y router de texto van en un GROUP POSTERIOR
    # (group 1) para que el ConversationHandler del admin (group 0) tenga
    # prioridad. Si no, al subir archivos/textos DENTRO del panel de admin, estos
    # handlers globales los interceptaban primero y colgaban el flujo (ej: subir
    # un video al pack no respondía, o no se podía completar acciones del panel).
    app.add_handler(MessageHandler(
        filters.PHOTO | filters.Document.ALL | filters.VIDEO | filters.AUDIO,
        recibir_comprobante), group=1)
    # TODA la barra de botones + texto libre pasan por un solo router.
    # (los botones ahora tienen textos arbitrarios, así que no se pueden
    #  enrutar con Regex fijos; el router los resuelve por su acción)
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND, router_botones), group=1)
