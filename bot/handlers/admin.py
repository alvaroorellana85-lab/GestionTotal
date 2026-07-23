"""
Panel de administración (/admin) como ConversationHandler.
Todo editable desde Telegram: categorías, productos, variantes, precios, stock.
Solo accesible por ADMIN_ID.
"""
import asyncio
import functools
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, CallbackQueryHandler, MessageHandler,
    ConversationHandler, filters, ApplicationHandlerStop,
)
from ..db import repo
from ..db import central
from ..db import models
from ..keyboards import fmt_clp
from .. import vigilancia
from .. import marca_agua
from .. import moneda

log = logging.getLogger(__name__)

# La sesión de BD y el admin_id viven en app.bot_data (propios de cada bot).


def _es_admin(update, context):
    admin_id = context.bot_data.get("admin_id")
    return admin_id and update.effective_user.id == admin_id


def _md(texto):
    """
    Escapa lo que rompe el Markdown de Telegram. Mismo problema que se arregló
    en el panel del superadmin (v69): un negocio llamado `Full_Bot` reventaba
    la pantalla porque el guion bajo abre cursiva.
    """
    t = str(texto or "")
    for c in ("_", "*", "`", "["):
        t = t.replace(c, "\\" + c)
    return t


def _permiso(context, clave, default=True):
    """
    v73 — ¿este negocio tiene el permiso `clave` habilitado por el super admin?
    Si no hay contexto de plataforma (pruebas, o algo raro), no bloquea nada.
    """
    CentralSession = context.bot_data.get("CentralSession")
    tenant_id = context.bot_data.get("tenant_id")
    if CentralSession is None or tenant_id is None:
        return default
    try:
        with CentralSession() as cs:
            return central.feature_habilitada(cs, tenant_id, clave)
    except Exception:
        return default


def _pais(context):
    """
    v74 — País del negocio (define moneda, símbolo, formato y si hay centavos).

    Se cachea en bot_data para no pegarle a la BD en cada precio que se pinta
    (se muestran decenas por pantalla). El caché se invalida solo cuando el
    dueño cambia el país, en pais_elegido().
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


async def _bloqueado_por_plataforma(update, context, clave, etiqueta):
    """
    Si el permiso `clave` está apagado, avisa y devuelve el estado del menú
    principal (usar así: `if (r := await _bloqueado_por_plataforma(...)) is not
    None: return r`). Si el permiso está activo, devuelve None y el llamador
    sigue su flujo normal.
    """
    if _permiso(context, clave):
        return None
    q = update.callback_query
    texto = (f"⛔ *{etiqueta}* está desactivado para este negocio por la "
             "plataforma.\n\nContacta al super admin si necesitas activarlo.")
    if q is not None:
        try:
            await q.answer()
        except Exception:
            pass
    try:
        await context.bot.send_message(
            chat_id=update.effective_chat.id, text=texto, parse_mode="Markdown")
    except Exception:
        pass
    return await _mostrar_menu(update, context)


def _corta_propagacion(fn):
    """
    Envuelve un handler de INPUT del panel: tras manejar el mensaje, corta la
    propagación a los demás groups con ApplicationHandlerStop(estado).

    Sin esto, el mismo texto/archivo que el admin escribe DENTRO del panel
    también lo procesaba el router del cliente (group 1) y el asistente de
    ventas le respondía en medio de la configuración (flujo sucio). El
    ConversationHandler de PTB toma el nuevo estado desde la excepción, así
    que el flujo del panel sigue intacto y queda 100% aislado del cliente.
    """
    @functools.wraps(fn)
    async def wrapper(update, context):
        estado = await fn(update, context)
        raise ApplicationHandlerStop(estado)
    return wrapper


# --- Estados ---
(MENU, CAT_LISTA, CAT_EDITAR, CAT_INPUT,
 PROD_CAT, PROD_LISTA, PROD_EDITAR, PROD_INPUT,
 VAR_LISTA, VAR_EDITAR, VAR_INPUT,
 PEDIDOS_LISTA, PEDIDO_DET,
 CONFIG_INPUT,
 BTN_LISTA, BTN_EDITAR, BTN_INPUT,
 SUB_LISTA, SUB_EDITAR, SUB_INPUT, SUB_PEND,
 PREFIJO_INPUT, PROMPT_IA, PROD_ARCHIVO,
 MP_LISTA, MP_EDITAR, MP_INPUT,
 CANAL_LISTA, CANAL_EDITAR, CANAL_INPUT, CANAL_MSG_INPUT,
 VIG_MENU, VIG_INPUT,
 CUP_LISTA, CUP_INPUT, CUP_TIPO, BCAST_INPUT,
 IMPORT_ESPERA, IMPORT_CONFIRMA,
 FILTRO_INPUT,
 PEDIDO_RECHAZO_MOTIVO,
 BANCO_MENU, BANCO_SUBIR, BANCO_INPUT,
 FECHAS_MENU, FECHAS_INPUT,
 CANAL_IA, CANAL_IA_INPUT, MODELO_MENU, MODELO_INPUT,
 BUSCAR_CLIENTE, ENTRENAR_IA) = range(52)


# ---------- entrada ----------

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _es_admin(update, context):
        await update.message.reply_text("⛔ No tienes acceso.")
        return ConversationHandler.END
    # negocio nuevo/incompleto -> asistente de configuración
    with context.bot_data["Session"]() as s:
        estado = repo.estado_onboarding(s)
    if not estado["completo"] and not context.user_data.get("onboarding_omitido"):
        return await _mostrar_onboarding(update, context, estado)
    return await _mostrar_menu(update, context)


async def _mostrar_onboarding(update, context, estado):
    """Asistente de bienvenida: checklist para dejar la tienda lista.

    v74 — ahora son 4 pasos: el PAÍS va primero porque define la moneda con la
    que se cargan todos los precios.
    """
    def marca(ok):
        return "✅" if ok else "⬜"
    _pp = _pais(context)
    _lbl_pais = (f"{moneda.info(_pp)['emoji']} {moneda.info(_pp)['nombre']} "
                 f"({moneda.nombre_moneda(_pp)})" if estado.get("pais")
                 else "País y moneda")
    filas = [
        [InlineKeyboardButton(
            f"{marca(estado.get('pais'))} 1. {_lbl_pais}",
            callback_data="a_pais")],
        [InlineKeyboardButton(
            f"{marca(estado['pago'])} 2. Datos de transferencia",
            callback_data="cfg:instrucciones_pago")],
        [InlineKeyboardButton(
            f"{marca(estado['bienvenida'])} 3. Mensaje de bienvenida",
            callback_data="cfg:texto_bienvenida")],
        [InlineKeyboardButton(
            f"{marca(estado['catalogo'])} 4. Primer producto o plan",
            callback_data="a_prods")],
    ]
    if estado["completo"]:
        filas.append([InlineKeyboardButton("🎉 ¡Listo! Ir al panel", callback_data="a_menu")])
    else:
        filas.append([InlineKeyboardButton("Saltar por ahora →", callback_data="skip_onboarding")])
    kb = InlineKeyboardMarkup(filas)
    faltan = sum(1 for k in ("pais", "pago", "bienvenida", "catalogo")
                 if not estado.get(k))
    txt = ("👋 *¡Bienvenido! Configuremos tu tienda*\n\n"
           "Toca cada paso para completarlo. Te faltan "
           f"*{faltan}* de 4:\n\n"
           "Empieza por el país: define la moneda con la que vas a cobrar.\n\n"
           "Cuando termines los cuatro, tu tienda estará lista para vender.")
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    else:
        await update.message.reply_text(txt, parse_mode="Markdown", reply_markup=kb)
    return MENU


# ---------- ZONA HORARIA (v75) ----------
#
# Reportado por Álvaro: "me confunde que mi reloj me marca una hora y para el
# bot debo poner otra". Todo lo programado se sigue guardando en UTC (correcto
# y sin ambigüedades), pero el dueño escribe y lee SIEMPRE en su hora local.

async def zona_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from datetime import datetime, timezone as _tz
    q = update.callback_query
    if q:
        await q.answer()
    with context.bot_data["Session"]() as s:
        actual = repo.zona_negocio(s)
        off = repo.offset_zona(s)
        lbl = repo.etiqueta_zona(s)
    ahora_local = repo.utc_a_local(datetime.now(_tz.utc), off)

    filas, fila = [], []
    for clave, (nombre, o) in repo.ZONAS.items():
        marca = "✅ " if clave == actual else ""
        etq = f"{marca}{nombre}" if o == 0 else f"{marca}{nombre} (UTC{o:+d})"
        fila.append(InlineKeyboardButton(etq, callback_data=f"zona:{clave}"))
        if len(fila) == 1:      # nombres largos: una por fila, se leen mejor
            filas.append(fila)
            fila = []
    if fila:
        filas.append(fila)
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_menu")])

    txt = ("🕐 *Tu zona horaria*\n\n"
           f"Ahora: *{_md(lbl)}*\n"
           f"Según eso, en tu reloj deberían ser las "
           f"*{ahora_local.strftime('%H:%M')}*.\n\n"
           "👉 Si esa hora NO coincide con tu reloj, elige la correcta abajo.\n\n"
           "Esto afecta a los mensajes programados y a la ventana horaria de "
           "publicación: los escribes y los lees en TU hora, y el bot hace la "
           "conversión solo.")
    kb = InlineKeyboardMarkup(filas)
    if q:
        await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    else:
        await update.message.reply_text(txt, parse_mode="Markdown", reply_markup=kb)
    return MENU


async def zona_elegida(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from datetime import datetime, timezone as _tz
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":", 1)[1]
    with context.bot_data["Session"]() as s:
        ok = repo.set_zona_negocio(s, clave)
        off = repo.offset_zona(s)
        lbl = repo.etiqueta_zona(s)
    if not ok:
        return await zona_menu(update, context)
    ahora_local = repo.utc_a_local(datetime.now(_tz.utc), off)
    await q.edit_message_text(
        f"✅ Zona horaria: *{_md(lbl)}*\n\n"
        f"En tu reloj deberían ser las *{ahora_local.strftime('%H:%M')}*.\n\n"
        "Los mensajes que programes de ahora en adelante los escribes en esta "
        "hora.\n\n"
        "⚠️ Los que YA tenías programados se guardaron con la zona anterior: "
        "revísalos en la cola.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🕐 Cambiar de nuevo", callback_data="a_zona")],
            [InlineKeyboardButton("← Volver al panel", callback_data="a_menu")],
        ]))
    return MENU


async def skip_onboarding(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["onboarding_omitido"] = True
    return await _mostrar_menu(update, context)


# ---------- PAÍS Y MONEDA (v74) ----------
#
# Se elige en el onboarding (paso 1) y se puede cambiar después desde Ajustes,
# porque siempre hay alguien que se equivoca. Cambiarlo cuando YA hay precios
# cargados es delicado: si la moneda nueva tiene distinta cantidad de decimales,
# los precios guardados se reinterpretan solos. Por eso se pide confirmación y
# repo.cambiar_pais() reescala. Ver la nota gorda en bot/moneda.py.

async def pais_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra la grilla de países para elegir."""
    q = update.callback_query
    if q:
        await q.answer()
    actual = _pais(context)
    with context.bot_data["Session"]() as s:
        elegido = repo.pais_configurado(s)   # v76: guardado != asumido
    filas, fila = [], []
    for cod, d in moneda.lista_para_teclado():
        # solo marcamos el que el dueño ELIGIÓ. Si todavía no eligió ninguno,
        # no marcamos nada: mostrar "✅ Chile" sin haberlo guardado es lo que
        # confundía (parecía elegido y el onboarding seguía pidiéndolo).
        marca = "✅ " if (elegido and cod == actual) else ""
        fila.append(InlineKeyboardButton(
            f"{marca}{d['emoji']} {d['nombre']}", callback_data=f"pais:{cod}"))
        if len(fila) == 2:
            filas.append(fila)
            fila = []
    if fila:
        filas.append(fila)
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_menu")])

    d = moneda.info(actual)
    ejemplo = fmt_clp(moneda.parse(moneda.ejemplo_input(actual), actual), actual)
    txt = ("🌎 *¿En qué país cobras?*\n\n"
           "Define la moneda, el símbolo y el formato de todos los precios "
           "que ven tus clientes.\n\n")
    if elegido:
        txt += (f"Ahora mismo: {d['emoji']} *{_md(d['nombre'])}* — "
                f"{d['moneda']}, se ve así: `{ejemplo}`")
    else:
        txt += ("👉 Todavía no eliges ninguno. Mientras tanto el bot asume "
                f"{d['emoji']} *{_md(d['nombre'])}* ({d['moneda']}, `{ejemplo}`).\n\n"
                "Toca el tuyo abajo — aunque sea el mismo — para dejarlo fijo.")
    kb = InlineKeyboardMarkup(filas)
    if q:
        await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    else:
        await update.message.reply_text(txt, parse_mode="Markdown", reply_markup=kb)
    return MENU


async def pais_elegido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El dueño tocó un país. Si ya tiene precios cargados y la moneda nueva
    cambia los decimales, se pide confirmación antes de reescalar."""
    q = update.callback_query
    await q.answer()
    nuevo = q.data.split(":", 1)[1].strip().upper()
    if nuevo not in moneda.PAISES:
        return await pais_menu(update, context)

    actual = _pais(context)
    with context.bot_data["Session"]() as s:
        ya_estaba_guardado = repo.pais_configurado(s)
    # v76 — FIX del loop: antes, si tocabas Chile y el bot ya venía ASUMIENDO
    # Chile por defecto (sin tenerlo guardado), esto salía por acá sin escribir
    # nada. Resultado: el paso del onboarding jamás se completaba y /admin te
    # volvía a pedir el país una y otra vez. Ahora, si no estaba guardado, se
    # guarda igual — aunque sea el mismo que ya se estaba asumiendo.
    if nuevo == actual and ya_estaba_guardado:
        return await pais_menu(update, context)
    if nuevo == actual and not ya_estaba_guardado:
        return await _aplicar_pais(update, context, nuevo)

    with context.bot_data["Session"]() as s:
        tiene_precios = bool(s.query(models.Producto).first()
                             or s.query(models.PlanSuscripcion).first())

    cambia_decimales = moneda.decimales(actual) != moneda.decimales(nuevo)
    if tiene_precios and cambia_decimales:
        # Acá está el peligro real: mismo entero, distinto significado.
        d_new = moneda.info(nuevo)
        context.user_data["pais_pendiente"] = nuevo
        pierde = moneda.decimales(actual) > moneda.decimales(nuevo)
        aviso = ("⚠️ *Ojo con esto*\n\n"
                 f"Pasas de *{_md(moneda.info(actual)['nombre'])}* "
                 f"({moneda.nombre_moneda(actual)}) a "
                 f"*{_md(d_new['nombre'])}* ({d_new['moneda']}).\n\n"
                 "Voy a ajustar tus precios para que el NÚMERO se mantenga "
                 "igual (si algo valía 15.990, va a seguir diciendo 15.990).\n\n"
                 "❗ *Esto NO convierte el tipo de cambio.* No estoy pasando "
                 "pesos a dólares: solo cambio el formato. **Revisa tus "
                 "precios después**, porque probablemente tengas que "
                 "reponerlos.\n\n")
        if pierde:
            aviso += ("Además, la moneda nueva no usa centavos: los centavos "
                      "que tengas se van a perder.\n\n")
        aviso += "¿Seguimos?"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Sí, cambiar el país", callback_data="pais_ok")],
            [InlineKeyboardButton("No, dejarlo como está", callback_data="a_pais")],
        ])
        await q.edit_message_text(aviso, parse_mode="Markdown", reply_markup=kb)
        return MENU

    return await _aplicar_pais(update, context, nuevo)


async def pais_confirmar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Confirmó el cambio riesgoso (ya tenía precios y cambian los decimales)."""
    q = update.callback_query
    await q.answer()
    nuevo = context.user_data.pop("pais_pendiente", None)
    if not nuevo:
        return await pais_menu(update, context)
    return await _aplicar_pais(update, context, nuevo)


async def _aplicar_pais(update, context, nuevo):
    with context.bot_data["Session"]() as s:
        r = repo.cambiar_pais(s, nuevo)
        # v75 — al elegir país, proponerle la zona horaria de ese país. Solo si
        # todavía no había elegido una: si ya la tocó, se respeta su decisión.
        if r["ok"] and repo.zona_negocio(s) == repo.ZONA_DEFAULT:
            sug = repo.ZONA_SUGERIDA.get(r["pais_nuevo"])
            if sug:
                repo.set_zona_negocio(s, sug)
    if not r["ok"]:
        return await pais_menu(update, context)

    # el caché de bot_data quedó viejo: si no se limpia, el bot sigue pintando
    # precios con la moneda anterior hasta que se reinicie
    context.bot_data["pais"] = r["pais_nuevo"]

    d = moneda.info(r["pais_nuevo"])
    ejemplo = fmt_clp(moneda.parse(moneda.ejemplo_input(r["pais_nuevo"]),
                                   r["pais_nuevo"]), r["pais_nuevo"])
    lineas = [f"✅ Listo: {d['emoji']} *{_md(d['nombre'])}*",
              f"Moneda: *{d['moneda']}* ({d['simbolo']})",
              f"Tus precios se van a ver así: `{ejemplo}`"]
    if r["reescalados"]:
        lineas += ["", f"Ajusté {r['reescalados']} precio(s) para que el número "
                       "no se te desfigurara solo.",
                   "⚠️ *Revísalos*: no convertí tipo de cambio, solo el formato."]
    if r["perdio_centavos"]:
        lineas.append("⚠️ La moneda nueva no usa centavos: los que había se "
                      "truncaron.")
    q = update.callback_query
    await q.edit_message_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🌎 Cambiar de nuevo", callback_data="a_pais")],
            [InlineKeyboardButton("← Volver al panel", callback_data="a_menu")],
        ]))
    return MENU


async def _mostrar_menu(update, context):
    """
    v59 — Menú principal reordenado.

    Antes: 13 botones planos, todos al mismo nivel. El dueño nuevo no sabía por
    dónde empezar ni qué era urgente.

    Ahora: arriba lo del DÍA A DÍA (¿me pagaron? ¿me escribieron? ¿cómo voy?),
    y lo demás agrupado en 3 cajones. El contador de pedidos por revisar va en
    el propio botón: la plata esperando se ve sin entrar a buscarla.
    """
    with context.bot_data["Session"]() as s:
        try:
            por_revisar = repo.contar_pedidos_por_revisar(s)
        except Exception:
            por_revisar = 0

    lbl_pedidos = ("📋 Pedidos por revisar"
                   + (f" ({por_revisar}) 🔴" if por_revisar else " (0)"))

    kb = InlineKeyboardMarkup([
        # --- EL DÍA A DÍA (lo que se mira todos los días) ---
        [InlineKeyboardButton(lbl_pedidos, callback_data="a_pedidos")],
        [InlineKeyboardButton("💬 Conversaciones con clientes",
                              callback_data="a_intervenciones")],
        [InlineKeyboardButton("📊 ¿Cómo va el negocio?", callback_data="a_stats")],
        # --- LOS CAJONES (se entra cuando hace falta) ---
        [InlineKeyboardButton("🛍️ Mi catálogo (productos, planes, cupones)",
                              callback_data="a_catalogo")],
        [InlineKeyboardButton("👥 Mi comunidad (canal, grupo, mensajes)",
                              callback_data="a_comunidad")],
        [InlineKeyboardButton("⚙️ Ajustes", callback_data="a_config")],
        [InlineKeyboardButton("❌ Cerrar", callback_data="a_cerrar")],
    ])
    txt = ("🔧 *Tu panel*\n\n"
           + (f"Tienes *{por_revisar}* pedido(s) esperando que los revises."
              if por_revisar else
              "No tienes pedidos pendientes. Todo al día. ✅"))
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    else:
        await update.message.reply_text(txt, parse_mode="Markdown",
                                        reply_markup=kb)
    return MENU


async def catalogo_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🛍️ Cajón del catálogo: todo lo que el dueño VENDE."""
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Mis productos", callback_data="a_prods")],
        [InlineKeyboardButton("📁 Categorías (para ordenarlos)",
                              callback_data="a_cats")],
        [InlineKeyboardButton("📥 Cargar muchos de una vez (Excel)",
                              callback_data="a_import")],
        [InlineKeyboardButton("⭐ Planes y membresías", callback_data="a_subs")],
        [InlineKeyboardButton("🎟️ Cupones de descuento",
                              callback_data="a_cupones")],
        [InlineKeyboardButton("🕵️ ¿Quién me filtró esto?",
                              callback_data="a_filtro")],
        [InlineKeyboardButton("← Volver", callback_data="a_menu")],
    ])
    await q.edit_message_text(
        "🛍️ *Mi catálogo*\n\nTodo lo que vendes: productos sueltos, planes de "
        "suscripción, membresías de grupo y cupones.",
        parse_mode="Markdown", reply_markup=kb)
    return MENU


async def filtro_pedir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v60 — «¿Quién me filtró esto?»

    Ella encuentra su foto circulando por ahí, con el codigito estampado en un
    rincón. Lo escribe acá y el bot le dice QUIÉN la compró: nombre, usuario,
    y qué le vendió. Eso es lo que convierte la marca de agua en algo útil de
    verdad, en vez de un adorno.
    """
    q = update.callback_query
    await q.answer()
    context.user_data["input_target"] = "filtro_codigo"
    await q.edit_message_text(
        "🕵️ *¿Quién me filtró esto?*\n\n"
        "Si encontraste tu material circulando por ahí, mira el código chiquito "
        "que está estampado en la imagen (algo como `#2YQ3JZC`).\n\n"
        "*Escríbelo acá abajo* y te digo quién lo compró.\n\n"
        "_Solo aparece en las imágenes que entregaste con 💧 Marca de agua "
        "encendida._",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_catalogo")]]))
    return FILTRO_INPUT


async def filtro_resolver(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el código estampado y dice de quién es."""
    codigo = (update.message.text or "").strip()
    context.user_data.pop("input_target", None)
    uid = marca_agua.user_id_desde_codigo(codigo)
    volver = InlineKeyboardMarkup([[
        InlineKeyboardButton("🕵️ Probar otro código", callback_data="a_filtro"),
    ], [
        InlineKeyboardButton("← Volver", callback_data="a_catalogo"),
    ]])

    if uid is None:
        await update.message.reply_text(
            f"❌ «{codigo}» no es un código válido.\n\n"
            "Debe ser el códigito estampado en la imagen: letras y números, "
            "algo como `#2YQ3JZC`.",
            parse_mode="Markdown", reply_markup=volver)
        return MENU

    with context.bot_data["Session"]() as s:
        u = s.get(repo.Usuario, uid)
        compras = repo.pedidos_de_usuario(s, uid) if hasattr(
            repo, "pedidos_de_usuario") else []

    if not u:
        await update.message.reply_text(
            f"🔍 El código `{codigo}` apunta al usuario de Telegram `{uid}`, "
            f"pero esa persona no está en tus clientes.\n\n"
            "Puede que el código esté mal copiado, o que la imagen no la "
            "hayas entregado tú.",
            parse_mode="Markdown", reply_markup=volver)
        return MENU

    lineas = [
        "🕵️ *Lo encontré.*", "",
        f"*Quién:* {u.nombre or '(sin nombre)'}",
        f"*Usuario:* @{u.username}" if u.username else "*Usuario:* (sin @)",
        f"*ID de Telegram:* `{uid}`",
        f"*Su código:* `#{marca_agua.codigo_comprador(uid)}`",
    ]
    if compras:
        lineas.append("")
        lineas.append(f"*Le vendiste {len(compras)} pedido(s).*")
    lineas.append("")
    lineas.append("_Esta persona compró esa imagen. La copia que circula lleva "
                  "su firma._")
    await update.message.reply_text("\n".join(lineas), parse_mode="Markdown",
                                    reply_markup=volver)
    return MENU


async def comunidad_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """👥 Cajón de la comunidad: canal, grupo y mensajes masivos."""
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Mi canal / grupo", callback_data="a_canales")],
        # v83 — banco de fotos: el dueño carga, la IA publica de a poco
        [InlineKeyboardButton("🖼️ Banco de fotos (la IA las publica)",
                              callback_data="a_banco")],
        [InlineKeyboardButton("📅 Fechas clave del año",
                              callback_data="a_fechas")],
        [InlineKeyboardButton("📣 Mandarle un mensaje a todos mis clientes",
                              callback_data="a_bcast")],
        [InlineKeyboardButton("← Volver", callback_data="a_menu")],
    ])
    await q.edit_message_text(
        "👥 *Mi comunidad*\n\nAcá administras tu canal y tu grupo: publicar, "
        "cuidarlo del spam, y avisarle cosas a todos tus clientes de una vez.",
        parse_mode="Markdown", reply_markup=kb)
    return MENU


async def cerrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_text("Panel cerrado.")
    return ConversationHandler.END


# ---------- CATEGORIAS ----------

async def cat_lista_raiz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entrada a categorías desde el menú admin: empieza en el nivel raíz."""
    context.user_data["acat_parent"] = None
    return await cat_lista(update, context)


async def cat_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lista categorías de un nivel. context.user_data['acat_parent'] = nivel actual."""
    q = update.callback_query
    await q.answer()
    parent = context.user_data.get("acat_parent")  # None = raíz
    with context.bot_data["Session"]() as s:
        subs = repo.listar_subcategorias(s, parent, solo_activas=False)
        if parent:
            ruta = repo.ruta_categoria(s, parent)
            nivel = repo.profundidad_categoria(s, parent)
            cabecera = "📁 " + " › ".join(c.nombre for c in ruta) + f"  (nivel {nivel})"
            cat_actual = repo.get_categoria(s, parent)
            abuelo = cat_actual.parent_id if cat_actual else None
        else:
            cabecera = "📁 Categorías (nivel 1)"
            nivel = 0
            abuelo = None
    filas = []
    for c in subs:
        estado = "" if c.activa else " ⛔"
        filas.append([InlineKeyboardButton(
            f"{c.emoji} {c.nombre}{estado}", callback_data=f"acat:{c.id}")])
    # crear nueva en este nivel (respetando el máximo de 7)
    if nivel < repo.MAX_NIVELES:
        etiqueta = "➕ Crear subcategoría aquí" if parent else "➕ Crear categoría"
        filas.append([InlineKeyboardButton(etiqueta, callback_data="acat_nueva")])
    # navegación
    if parent is not None:
        filas.append([InlineKeyboardButton("⬆️ Subir un nivel", callback_data="acat_subir")])
    filas.append([InlineKeyboardButton("← Volver a Mi catálogo", callback_data="a_catalogo")])
    await q.edit_message_text(cabecera, reply_markup=InlineKeyboardMarkup(filas))
    return CAT_LISTA


async def cat_subir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sube un nivel en el árbol del admin."""
    parent = context.user_data.get("acat_parent")
    if parent:
        with context.bot_data["Session"]() as s:
            c = repo.get_categoria(s, parent)
            context.user_data["acat_parent"] = c.parent_id if c else None
    else:
        context.user_data["acat_parent"] = None
    return await cat_lista(update, context)


async def cat_editar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cat_id = int(q.data.split(":")[1])
    context.user_data["cat_id"] = cat_id
    with context.bot_data["Session"]() as s:
        c = repo.get_categoria(s, cat_id)
        n_subs = len(repo.listar_subcategorias(s, cat_id, solo_activas=False))
        n_prods = len(repo.listar_productos(s, cat_id, solo_activos=False))
        nivel = repo.profundidad_categoria(s, cat_id)
    filas = []
    # entrar a las subcategorías de esta categoría
    if nivel < repo.MAX_NIVELES:
        filas.append([InlineKeyboardButton(
            f"📂 Abrir subcategorías ({n_subs})", callback_data="cedit:abrir")])
    filas += [
        [InlineKeyboardButton("✏️ Renombrar", callback_data="cedit:nombre"),
         InlineKeyboardButton("😀 Emoji", callback_data="cedit:emoji")],
        [InlineKeyboardButton("📝 Descripción", callback_data="cedit:descripcion"),
         InlineKeyboardButton("🔢 Orden", callback_data="cedit:orden")],
        [InlineKeyboardButton(
            "🚫 Desactivar" if c.activa else "✅ Activar", callback_data="cedit:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="cedit:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="a_cats")],
    ]
    await q.edit_message_text(
        f"{c.emoji} {c.nombre}  (nivel {nivel})\n"
        f"{c.descripcion or '(sin descripción)'}\n"
        f"Contiene: {n_subs} subcategoría(s), {n_prods} producto(s)\n"
        f"{'activa' if c.activa else 'inactiva'}",
        reply_markup=InlineKeyboardMarkup(filas))
    return CAT_EDITAR


async def cat_editar_campo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":")[1]
    cat_id = context.user_data["cat_id"]

    if campo == "toggle":
        with context.bot_data["Session"]() as s:
            c = repo.get_categoria(s, cat_id)
            repo.actualizar_categoria(s, cat_id, activa=not c.activa)
        return await cat_editar_refresh(update, context)

    if campo == "eliminar":
        with context.bot_data["Session"]() as s:
            res = repo.eliminar_categoria(s, cat_id)
        msg = ("Se ocultó del catálogo (tenía productos; se conserva por historial)."
               if res == "soft" else "Eliminada.")
        await q.edit_message_text(
            f"🗑️ {msg}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_cats")]]))
        return CAT_LISTA

    if campo == "abrir":
        # entrar al nivel de subcategorías de esta categoría
        context.user_data["acat_parent"] = cat_id
        return await cat_lista(update, context)

    prompts = {
        "nombre": "Escribe el nuevo nombre:",
        "emoji": "Escribe el emoji (1 carácter):",
        "descripcion": "Escribe la descripción:",
        "orden": "Escribe el orden (número):",
    }
    context.user_data["cat_campo"] = campo
    context.user_data["input_target"] = "categoria"
    await q.edit_message_text(prompts[campo])
    return CAT_INPUT


async def cat_editar_refresh(update, context):
    # re-render tras toggle
    cat_id = context.user_data["cat_id"]
    with context.bot_data["Session"]() as s:
        c = repo.get_categoria(s, cat_id)
    q = update.callback_query
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Renombrar", callback_data="cedit:nombre"),
         InlineKeyboardButton("😀 Emoji", callback_data="cedit:emoji")],
        [InlineKeyboardButton("📝 Descripción", callback_data="cedit:descripcion"),
         InlineKeyboardButton("🔢 Orden", callback_data="cedit:orden")],
        [InlineKeyboardButton(
            "🚫 Desactivar" if c.activa else "✅ Activar", callback_data="cedit:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="cedit:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="a_cats")],
    ])
    await q.edit_message_text(
        f"{c.emoji} {c.nombre}\n{c.descripcion or '(sin descripción)'}\n"
        f"Orden: {c.orden} | {'activa' if c.activa else 'inactiva'}",
        reply_markup=kb)
    return CAT_EDITAR


async def cat_nueva(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["nueva_cat"] = {}
    context.user_data["input_target"] = "cat_nueva"
    context.user_data["cat_campo"] = "nombre"
    await q.edit_message_text("Nombre de la nueva categoría:")
    return CAT_INPUT


async def cat_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    target = context.user_data.get("input_target")
    campo = context.user_data.get("cat_campo")

    if target == "cat_nueva":
        nueva = context.user_data["nueva_cat"]
        if campo == "nombre":
            nueva["nombre"] = txt
            context.user_data["cat_campo"] = "emoji"
            await update.message.reply_text("Emoji (1 carácter, o '.' para omitir):")
            return CAT_INPUT
        if campo == "emoji":
            nueva["emoji"] = "📦" if txt == "." else txt[:2]
            context.user_data["cat_campo"] = "orden"
            await update.message.reply_text("Orden en el menú (número, o '.' = 0):")
            return CAT_INPUT
        if campo == "orden":
            nueva["orden"] = int(txt) if txt.isdigit() else 0
            parent = context.user_data.get("acat_parent")  # nivel actual
            with context.bot_data["Session"]() as s:
                cat_creada = repo.crear_categoria(
                    s, nueva["nombre"], nueva.get("emoji", "📦"),
                    orden=nueva["orden"], parent_id=parent)
                cat_creada_id = cat_creada.id
            ubicacion = "subcategoría" if parent else "categoría"
            # v60 — encadenado: la categoría recién creada queda seleccionada,
            # así se le puede meter un producto EN EL ACTO sin volver al listado
            # y tener que buscarla de nuevo.
            context.user_data["cat_id"] = cat_creada_id
            context.user_data.pop("input_target", None)
            context.user_data.pop("cat_campo", None)
            await update.message.reply_text(
                f"✅ {ubicacion.capitalize()} *{nueva['nombre']}* creada.\n\n"
                f"¿Y ahora?",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        f"📦 Agregar un producto a «{nueva['nombre']}»",
                        callback_data="aprod_nuevo")],
                    [InlineKeyboardButton(
                        f"➕ Crear otra {ubicacion} aquí",
                        callback_data="acat_nueva")],
                    [InlineKeyboardButton("← Ver la lista", callback_data="a_cats")],
                ]))
            return CAT_LISTA

    # edición de categoría existente
    cat_id = context.user_data["cat_id"]
    valor = txt
    if campo == "orden":
        valor = int(txt) if txt.lstrip("-").isdigit() else 0
    if campo == "emoji":
        valor = txt[:2]
    with context.bot_data["Session"]() as s:
        repo.actualizar_categoria(s, cat_id, **{campo: valor})
    await update.message.reply_text(
        "✅ Actualizado.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_cats")]]))
    return CAT_LISTA


# ---------- PRODUCTOS ----------

async def prod_categorias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        cats = repo.listar_categorias(s, solo_activas=False)
    filas = [[InlineKeyboardButton(f"{c.emoji} {c.nombre}",
                                   callback_data=f"apcat:{c.id}")] for c in cats]
    filas.append([InlineKeyboardButton("← Volver a Mi catálogo", callback_data="a_catalogo")])
    await q.edit_message_text("📦 Elige categoría:", reply_markup=InlineKeyboardMarkup(filas))
    return PROD_CAT


async def prod_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cat_id = int(q.data.split(":")[1])
    context.user_data["cat_id"] = cat_id
    with context.bot_data["Session"]() as s:
        prods = repo.listar_productos(s, cat_id, solo_activos=False)
    filas = []
    for p in prods:
        stock = "∞" if p.stock is None else str(p.stock)
        estado = "" if p.activo else " ⛔"
        filas.append([InlineKeyboardButton(
            f"{p.nombre} - {fmt_clp(p.precio_base, _pais(context))} (stock {stock}){estado}",
            callback_data=f"aprod:{p.id}")])
    filas.append([InlineKeyboardButton("➕ Nuevo producto", callback_data="aprod_nuevo")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_prods")])
    await q.edit_message_text("Productos:", reply_markup=InlineKeyboardMarkup(filas))
    return PROD_LISTA


async def prod_editar(update: Update, context: ContextTypes.DEFAULT_TYPE,
                      prod_id: int | None = None):
    """Ficha del producto.

    v80 — `prod_id` explícito. Antes, para reusar esta función desde otro
    handler, el código hacía `q.data = f"aprod:{id}"` y la llamaba. Eso
    **REVIENTA**: en PTB 21.6 los objetos de Telegram están CONGELADOS
    (`Update.de_json` deja `_frozen=True`) y asignar `q.data` tira
    `AttributeError: Attribute 'data' of class 'CallbackQuery' can't be set!`.
    El handler moría ahí mismo, en silencio, y el botón "no hacía nada".
    """
    q = update.callback_query
    await q.answer()
    if prod_id is None:
        prod_id = int(q.data.split(":")[1])
    context.user_data["prod_id"] = prod_id
    # v64 — al volver a la ficha se apaga el modo pack. Como ya NO se apaga solo
    # al recibir cada archivo (para poder mandar 10 fotos de una), si no se
    # apagara acá el bot seguiría tragándose cualquier archivo que mandes después.
    context.user_data.pop("dig_esperando", None)
    context.user_data.pop("pack_grupo_visto", None)
    # v79 — si abrís una ficha, el asistente de alta terminó (o se abandonó).
    # Dejar el flag colgado haría que editar un producto viejo se comportara
    # como si lo estuvieras creando.
    context.user_data.pop("wizard", None)
    context.user_data.pop("pack_tanda_token", None)
    with context.bot_data["Session"]() as s:
        p = repo.get_producto(s, prod_id)
        # v65 — hace falta la BD para saber si el pack está entero protegido
        _n_pack = repo.contar_archivos_pack(s, prod_id)
        _todo_prot = repo.producto_todo_protegido(s, prod_id)
    filas = [
        [InlineKeyboardButton("✏️ Nombre", callback_data="pedit:nombre"),
         InlineKeyboardButton("💲 Precio", callback_data="pedit:precio_base")],
        [InlineKeyboardButton("📝 Descripción", callback_data="pedit:descripcion"),
         InlineKeyboardButton("📦 Stock", callback_data="pedit:stock")],
        [InlineKeyboardButton("🔀 Tipo (simple/variantes)", callback_data="pedit:tipo")],
        [InlineKeyboardButton(
            "🔢 Máximo 1 por cliente (tocar para permitir varios)" if p.cantidad_fija
            else "🔢 Cliente puede comprar varios (tocar para limitar a 1)",
            callback_data="pedit:cantidad_fija")],
        # envío físico (v58)
        [InlineKeyboardButton(
            "🚚 Físico: SÍ, pide dirección (tocar para quitarlo)" if p.requiere_envio
            else "🚚 Físico: NO (tocar si hay que despacharlo)",
            callback_data="pedit:requiere_envio")],
        # propina de monto libre (v60)
        [InlineKeyboardButton(
            "💝 Propina: el cliente elige cuánto (tocar para quitar)"
            if getattr(p, "es_propina", False)
            else "💝 Convertir en propina (monto libre)",
            callback_data="pedit:propina")],
        [InlineKeyboardButton(
            "🔗 Es un enlace (abre URL)" if p.tipo_producto != "enlace"
            else "🔗 Cambiar URL del enlace",
            callback_data="pedit:enlace")],
    ]
    if p.tipo_producto == "con_variantes":
        filas.append([InlineKeyboardButton("🎛️ Variantes", callback_data="pedit:variantes")])
    # producto digital: cargar contenido + etiquetas
    filas.append([InlineKeyboardButton(
        "💾 Contenido digital" if p.tipo_producto != "digital"
        else "💾 Cambiar contenido digital",
        callback_data="pedit:digital")])
    if p.tipo_producto == "digital":
        filas.append([InlineKeyboardButton("🏷️ Etiquetas", callback_data="pedit:etiquetas")])
        filas.append([InlineKeyboardButton(
            "🎁 Entrega: GRATIS (cambiar a pago)" if p.es_gratis
            else "🎁 Entrega: de pago (cambiar a gratis)",
            callback_data="pedit:gratis")])
        # v60 — marca de agua por comprador: cada uno recibe SU copia firmada
        filas.append([InlineKeyboardButton(
            "💧 Marca de agua: ENCENDIDA (tocar para quitar)"
            if getattr(p, "marca_agua", False)
            else "💧 Marca de agua: apagada (tocar para firmar cada copia)",
            callback_data="pedit:marca_agua")])
        # v63 — cuánto se nota. Solo aparece si la marca está encendida: elegir
        # la intensidad de algo apagado no significa nada.
        if getattr(p, "marca_agua", False):
            _int = repo.intensidad_marca(p)
            _et = {"discreta": "🔅 Intensidad: DISCRETA (casi no se nota)",
                   "media": "🔆 Intensidad: MEDIA (recomendada)",
                   "fuerte": "🔒 Intensidad: FUERTE (se nota)"}[_int]
            filas.append([InlineKeyboardButton(
                _et + " — tocar para cambiar",
                callback_data="pedit:marca_intensidad")])
        # v65 — EL BOTÓN MAESTRO. Antes esto solo salía si entrega_tipo ==
        # "archivo": los PACKS había que candadearlos archivo por archivo, y con
        # 30 fotos eso no lo hace nadie -> quedaban desprotegidos en la práctica.
        # Ahora protege el producto Y todo su pack de un toque.
        _tiene_contenido = bool(p.archivo_file_id) or _n_pack > 0
        if _tiene_contenido:
            filas.append([InlineKeyboardButton(
                "🔒 Protegido: TODO (tocar para liberar)" if _todo_prot
                else "🔓 Proteger TODO (bloquea reenvío y guardado)",
                callback_data="pedit:proteger_todo")])
        # y el control individual del archivo único, como estaba
        if p.entrega_tipo == "archivo" and p.archivo_file_id:
            filas.append([InlineKeyboardButton(
                "   └ archivo principal: 🔒 bloqueado" if p.proteger_descarga
                else "   └ archivo principal: 🔓 libre",
                callback_data="pedit:proteger")])
        # v65 — muestra gratis (el corte de 35s) + el gancho que la sigue
        if getattr(p, "teaser_file_id", None):
            _seg = getattr(p, "teaser_segundos", 0) or 0
            _cuando = f"gancho a los {_seg}s" if _seg else "sin gancho diferido"
            filas.append([InlineKeyboardButton(
                f"🎬 Muestra gratis: PUESTA ({_cuando})",
                callback_data="pedit:teaser")])
        else:
            filas.append([InlineKeyboardButton(
                "🎬 Poner muestra gratis (adelanto)",
                callback_data="pedit:teaser")])
    filas += [
        [InlineKeyboardButton("🚫 Desactivar" if p.activo else "✅ Activar",
                              callback_data="pedit:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="pedit:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data=f"apcat:{p.categoria_id}")],
    ]
    stock = "ilimitado" if p.stock is None else p.stock
    cant = "fija en 1" if p.cantidad_fija else "libre"
    extra = f"\nEnlace: {p.url}" if p.tipo_producto == "enlace" and p.url else ""
    if p.requiere_envio:
        extra += "\n🚚 Físico: se le pide dirección al cliente."
    if p.tipo_producto == "digital":
        entrega = p.entrega_tipo or "sin contenido"
        gratis = "GRATIS" if p.es_gratis else "de pago"
        extra += f"\nDigital: {entrega} | {gratis}"
    try:
        await q.edit_message_text(
            f"{p.nombre}\n{p.descripcion or ''}\n"
            f"Precio: {fmt_clp(p.precio_base, _pais(context))} | Tipo: {p.tipo_producto} | "
            f"Stock: {stock} | Cantidad: {cant} | {'activo' if p.activo else 'inactivo'}"
            f"{extra}",
            reply_markup=InlineKeyboardMarkup(filas))
    except Exception as e:
        # Telegram rechaza el edit si el contenido no cambió ("not modified").
        # No es un error real: el estado ya está guardado. Solo confirmamos.
        if "not modified" in str(e).lower():
            try:
                await q.answer("✅ Actualizado", show_alert=False)
            except Exception:
                pass
        else:
            raise
    return PROD_EDITAR


async def prod_editar_campo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":")[1]
    prod_id = context.user_data["prod_id"]

    if campo == "toggle":
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            repo.actualizar_producto(s, prod_id, activo=not p.activo)
        return await prod_editar(update, context, prod_id)

    if campo == "tipo":
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            nuevo = "con_variantes" if p.tipo_producto == "simple" else "simple"
            repo.actualizar_producto(s, prod_id, tipo_producto=nuevo)
        return await prod_editar(update, context, prod_id)

    if campo == "cantidad_fija":
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            repo.actualizar_producto(s, prod_id, cantidad_fija=not p.cantidad_fija)
        return await prod_editar(update, context, prod_id)

    # envío físico (v58)
    if campo == "requiere_envio":
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            va_a_activar = not p.requiere_envio
        if va_a_activar and (r := await _bloqueado_por_plataforma(
                update, context, "feat_envio_fisico", "Envío físico")) is not None:
            return r
        with context.bot_data["Session"]() as s:
            repo.actualizar_producto(s, prod_id, requiere_envio=va_a_activar)
        return await prod_editar(update, context, prod_id)

    if campo == "gratis":
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            repo.marcar_gratis(s, prod_id, not p.es_gratis)
        return await prod_editar(update, context, prod_id)

    if campo == "propina":
        with context.bot_data["Session"]() as s:
            pr = repo.get_producto(s, prod_id)
            nuevo = not bool(getattr(pr, "es_propina", False))
        if nuevo and (r := await _bloqueado_por_plataforma(
                update, context, "feat_propinas", "Propinas")) is not None:
            return r
        with context.bot_data["Session"]() as s:
            pr = repo.get_producto(s, prod_id)
            pr.es_propina = nuevo
            if nuevo:
                # una propina no tiene precio fijo ni stock: el monto lo pone
                # el cliente y se puede dar infinitas veces.
                pr.precio_base = 0
                pr.stock = None
                pr.cantidad_fija = True
            s.commit()
        _minp = fmt_clp(moneda.minimo_propina(_pais(context)), _pais(context))
        aviso = ("💝 PROPINA ACTIVADA.\n\n"
                 "Cuando el cliente toque este ítem, el bot le va a preguntar "
                 f"CUÁNTO quiere dar (mínimo {_minp}) y ese monto se va al "
                 "carrito.\n\n"
                 "Le quité el precio fijo y el stock: una propina no se agota."
                 if nuevo else
                 "Vuelve a ser un producto normal. Ponle un precio.")
        await q.answer(aviso, show_alert=True)
        return await prod_editar(update, context, prod_id)

    if campo == "marca_agua":
        with context.bot_data["Session"]() as s:
            nuevo = repo.toggle_marca_agua(s, prod_id)
        if nuevo:
            if marca_agua.disponible():
                aviso = (
                    "💧 MARCA DE AGUA ENCENDIDA.\n\n"
                    "A cada comprador le llega SU copia, con un código único "
                    "estampado encima.\n\n"
                    "Si tu material aparece filtrado, ese código te dice "
                    "exactamente quién lo compró.\n\n"
                    "⚠️ Solo funciona en IMÁGENES. Los videos se entregan sin "
                    "marca (por ahora): déjales el 🔒 candado.")
            else:
                aviso = (
                    "⚠️ Falta instalar Pillow en el servidor.\n\n"
                    "Sin él, las imágenes se entregan SIN marca. Corre esto y "
                    "reinicia el bot:\n\n"
                    "pip install Pillow")
        else:
            aviso = ("💧 Marca de agua apagada. Las copias salen sin firma: si "
                     "alguien filtra, no vas a poder saber quién fue.")
        await q.answer(aviso, show_alert=True)
        return await prod_editar(update, context, prod_id)

    if campo == "marca_intensidad":
        with context.bot_data["Session"]() as s:
            nueva = repo.ciclar_intensidad_marca(s, prod_id)
        # La advertencia de 'discreta' no es adorno: una marca que no se lee no
        # sirve para rastrear a nadie. Que el dueño lo decida sabiéndolo.
        avisos = {
            "discreta": (
                "🔅 DISCRETA — casi no se nota.\n\n"
                "⚠️ Ojo: sobre fondos claros (una pared blanca, el cielo) el "
                "código puede volverse ilegible. Si te filtran un recorte de esa "
                "zona, quizá NO puedas saber quién fue.\n\n"
                "Úsala si te importa más que la foto se luzca que poder rastrearla."),
            "media": (
                "🔆 MEDIA — la recomendada.\n\n"
                "Se lee sobre fondo claro y sobre fondo oscuro, sin arruinar la "
                "foto que tu clienta pagó. El código igual queda repetido por "
                "toda la imagen: recortar una esquina no lo saca."),
            "fuerte": (
                "🔒 FUERTE — se nota.\n\n"
                "Para material donde protegerlo te importa más que lucirlo. "
                "Molesta a la vista, y esa es justamente la idea: al que piensa "
                "filtrar, le arruina el botín."),
        }
        await q.answer(avisos[nueva], show_alert=True)
        return await prod_editar(update, context, prod_id)

    if campo == "proteger_todo":
        with context.bot_data["Session"]() as s:
            estaba = repo.producto_todo_protegido(s, prod_id)
            n = repo.proteger_todo_producto(s, prod_id, valor=not estaba)
            # v65 — LA VERDAD SE DICE UNA VEZ. Al ACTIVAR por primera vez en este
            # negocio, se explica qué protege y qué no, y queda registrado que el
            # dueño lo leyó. Después nunca más: repetirlo en cada clic solo lo
            # agota. El detalle completo va en la guía/contrato.
            primera = not estaba and repo.get_config(s, "aviso_proteccion_visto",
                                                     "0") != "1"
            if primera:
                repo.set_config(s, "aviso_proteccion_visto", "1")
        if primera:
            await q.answer(
                "🔒 Protección activada.\n\n"
                "Qué SÍ bloquea: reenviar, guardar y descargar. En Android "
                "oficial, también la captura.\n\n"
                "Qué NO puede bloquear (Telegram no lo permite): captura en "
                "iPhone, Telegram Web/Escritorio, y la cámara de otro celular "
                "apuntando a la pantalla.\n\n"
                "Sube el costo de filtrar, no lo hace imposible. Para saber QUIÉN "
                "filtró, usa la 💧 marca de agua: sobrevive al pantallazo.\n\n"
                "(Esto se explica una sola vez. Está en la guía del dueño.)",
                show_alert=True)
        else:
            await q.answer(
                f"🔒 Protegido: {n} archivo(s)." if not estaba
                else f"🔓 Liberado: {n} archivo(s).")
        return await prod_editar(update, context, prod_id)

    if campo == "teaser":
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            tiene = bool(getattr(p, "teaser_file_id", None))
            seg = getattr(p, "teaser_segundos", 0) or 0
            txt = repo.texto_teaser(p)
        if not tiene:
            context.user_data["dig_esperando"] = "teaser"
            await q.edit_message_text(
                "🎬 Mándame el ADELANTO gratis (el corte, la foto de muestra, "
                "las primeras páginas…).\n\n"
                "Es el archivo que ve cualquiera SIN pagar. El contenido "
                "completo sigue entregándose solo al aprobar el pago.\n\n"
                "Ojo: el bot no corta el video por ti. Sube el corte ya hecho.")
            return PROD_ARCHIVO
        await q.edit_message_text(
            f"🎬 Muestra gratis\n\n"
            f"Gancho: «{txt}»\n"
            f"Se manda a los {seg} segundos de enviado el adelanto.\n"
            + ("(con 0 segundos, solo va el botón fijo debajo)\n" if not seg else "")
            + "\nOJO: el reloj arranca cuando el bot ENVÍA el adelanto, no "
              "cuando el cliente lo REPRODUCE (Telegram no avisa por qué "
              "segundo va).",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⏱️ Cambiar los segundos",
                                      callback_data="pedit:teaser_seg")],
                [InlineKeyboardButton("✏️ Cambiar el texto del gancho",
                                      callback_data="pedit:teaser_txt")],
                [InlineKeyboardButton("🔄 Cambiar el archivo",
                                      callback_data="pedit:teaser_file")],
                [InlineKeyboardButton("🗑️ Quitar la muestra",
                                      callback_data="pedit:teaser_del")],
                [InlineKeyboardButton("← Volver",
                                      callback_data=f"aprod:{prod_id}")],
            ]))
        return PROD_EDITAR

    if campo == "teaser_file":
        context.user_data["dig_esperando"] = "teaser"
        await q.edit_message_text("🎬 Mándame el nuevo adelanto.")
        return PROD_ARCHIVO

    if campo == "teaser_seg":
        context.user_data["prod_campo"] = "teaser_segundos"
        context.user_data["input_target"] = "producto"
        await q.edit_message_text(
            "⏱️ ¿A los cuántos SEGUNDOS de enviado el adelanto mando el gancho?\n\n"
            "Ejemplo: si el corte dura 35s, pon 34 y el mensaje cae justo al "
            "terminar.\n\n"
            "Con 0 no se manda gancho diferido (solo el botón fijo). Máximo 600.")
        return PROD_INPUT

    if campo == "teaser_txt":
        context.user_data["prod_campo"] = "teaser_texto"
        context.user_data["input_target"] = "producto"
        await q.edit_message_text(
            "✏️ Escribe el mensaje del gancho.\n\n"
            f"Ahora dice: «{repo.TEASER_TEXTO_DEFAULT}»\n\n"
            "Ejemplo: «¿Te quedaste con ganas? El video completo está acá 👇»")
        return PROD_INPUT

    if campo == "teaser_del":
        with context.bot_data["Session"]() as s:
            repo.quitar_teaser(s, prod_id)
        await q.answer("🗑️ Muestra quitada.")
        return await prod_editar(update, context, prod_id)

    if campo == "proteger":
        with context.bot_data["Session"]() as s:
            nuevo = repo.toggle_proteger_producto(s, prod_id)
        aviso = ("🔒 Descarga bloqueada: el cliente no podrá reenviar ni guardar "
                 "este archivo en Telegram.\n\n"
                 "⚠️ Ojo: no impide que le saque una foto a la pantalla con otro "
                 "teléfono. Telegram no permite bloquear capturas."
                 if nuevo else
                 "🔓 Descarga permitida: el cliente podrá guardar y reenviar el archivo.")
        await q.answer(aviso, show_alert=True)
        return await prod_editar(update, context, prod_id)

    if campo == "enlace":
        context.user_data["prod_campo"] = "url"
        context.user_data["input_target"] = "producto"
        await q.edit_message_text(
            "Pega el enlace que abrirá este producto.\n\n"
            "Ejemplos válidos:\n"
            "• Web:  https://papelarte.cl\n"
            "• Instagram:  https://instagram.com/abby.nova.of\n"
            "• WhatsApp:  https://wa.me/56912345678\n\n"
            "⚠️ Debe empezar con https:// (o tg:// para Telegram).\n"
            "Escribe '.' para quitar el enlace y volverlo producto normal.")
        return PROD_INPUT

    if campo == "variantes":
        return await var_lista(update, context)

    if campo == "digital":
        # submenú: elegir entre archivo único, pack o texto
        await q.edit_message_text(
            "💾 Contenido digital: se entrega solo al aprobar el pago.\n\n"
            "¿Qué vas a entregar?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📎 Un archivo (PDF, ZIP, audio, imagen…)",
                                      callback_data="pdig:archivo")],
                [InlineKeyboardButton("📦 Un pack (varios archivos + texto)",
                                      callback_data="pdig:pack")],
                [InlineKeyboardButton("📝 Un texto (código, link, clave…)",
                                      callback_data="pdig:texto")],
                [InlineKeyboardButton("← Volver", callback_data=f"aprod:{prod_id}")],
            ]))
        return PROD_EDITAR

    if campo == "etiquetas":
        return await _mostrar_etiquetas(update, context, prod_id)

    if campo == "variantes":
        return await var_lista(update, context)

    if campo == "eliminar":
        with context.bot_data["Session"]() as s:
            res = repo.eliminar_producto(s, prod_id)
        msg = ("Se ocultó del catálogo (ya tuvo ventas o está en algún carrito; el "
               "historial de pedidos se conserva). Los clientes ya no lo verán."
               if res == "soft" else "Eliminado.")
        await q.edit_message_text(
            f"🗑️ {msg}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_prods")]]))
        return PROD_LISTA

    _pp = _pais(context)
    prompts = {
        "nombre": "Nuevo nombre:",
        "precio_base": (f"Nuevo precio en {moneda.nombre_moneda(_pp)} "
                        f"(ej: {moneda.ejemplo_input(_pp)}):"),
        "descripcion": "Nueva descripción:",
        "stock": "Stock (número, o 'ilimitado'):",
    }
    context.user_data["prod_campo"] = campo
    context.user_data["input_target"] = "producto"
    await q.edit_message_text(prompts[campo])
    return PROD_INPUT


def _kb_tipo_producto():
    """
    v79 — EL MENÚ DE TIPO, ahora es el PASO 2 (justo después del nombre).

    Antes vivía al FINAL del alta: te preguntaba precio, descripción y stock
    ANTES de saber qué estabas creando. Por eso a un enlace de Instagram te
    pedía precio y stock, y a un video te preguntaba cuántas unidades tenías.
    Preguntas sin sentido que Álvaro tuvo que contestar igual para poder seguir.

    Ahora primero se decide QUÉ ES, y cada rama pregunta SOLO lo suyo.
    El submenú `pdig:` (pack/archivo/texto) se aplanó acá adentro: era un nivel
    de más, y su "← Volver" estaba roto (ver `ptipo:atras`).
    """
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Pack (varias fotos/videos juntos)",
                              callback_data="ptipo:pack")],
        [InlineKeyboardButton("📎 Un solo archivo (video, foto, PDF…)",
                              callback_data="ptipo:archivo")],
        [InlineKeyboardButton("📝 Un texto (código, clave, link privado)",
                              callback_data="ptipo:texto")],
        [InlineKeyboardButton("🔗 Un enlace (Instagram, web, WhatsApp)",
                              callback_data="ptipo:enlace")],
        [InlineKeyboardButton("🛒 Producto físico (con stock)",
                              callback_data="ptipo:fisico")],
    ])


async def _preguntar_tipo_producto(update, context, nombre):
    """Paso 2 del alta: ¿qué tipo de producto es? (antes de precio y stock)."""
    texto = (f"✅ *{nombre}* — guardado como borrador.\n\n"
             "¿Qué es este producto?\n\n"
             "_Nadie lo ve todavía: se publica solo cuando terminemos._")
    q = update.callback_query
    if q:
        await q.edit_message_text(texto, parse_mode="Markdown",
                                  reply_markup=_kb_tipo_producto())
    else:
        await update.message.reply_text(texto, parse_mode="Markdown",
                                        reply_markup=_kb_tipo_producto())
    return PROD_EDITAR


# ═══════════════════════════════════════════════════════════════════
#  v79 — EL ASISTENTE DE ALTA (wizard)
#
#  `context.user_data["wizard"]` distingue "estoy creando un producto nuevo"
#  de "estoy editando uno que ya existe". La misma pantalla de subir archivo
#  se usa en los dos casos, pero solo en el alta sigue preguntando cobro y
#  límite por cliente. Editar un producto viejo no cambia de comportamiento.
# ═══════════════════════════════════════════════════════════════════

def _en_wizard(context):
    return bool(context.user_data.get("wizard"))


def _kb_esperando_archivo(prod_id, pack=False):
    """
    Botones mientras el bot espera archivos.

    v79 — antes esta pantalla salía SIN NINGÚN botón, y encima el estado
    PROD_ARCHIVO no tenía registrado ni un CallbackQueryHandler: cualquier botón
    que se dibujara ahí estaba muerto de nacimiento. Quedabas encerrado esperando
    un archivo, sin forma de volver ni de cerrar. (Ver el fix en PROD_ARCHIVO.)
    """
    filas = []
    if pack:
        filas.append([InlineKeyboardButton("✅ Listo, ya subí todo",
                                           callback_data="packfin")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="ptipo:atras")])
    return InlineKeyboardMarkup(filas)


async def _cerrar_tanda_pack(context, chat_id, prod_id, token, espera=3.0):
    """
    v79 — EL BUG QUE REPORTÓ ÁLVARO: "sale 📥 Recibiendo tu envío… y no sale de
    ese mensaje, jamás me avisa que ya las subió".

    Y era literal. El bot decía "te confirmo el total al terminar" y NUNCA
    confirmaba nada: no había temporizador, ni job, ni cierre. El mensaje mentía.
    Las fotos SÍ se guardaban, pero la conversación quedaba muerta ahí.

    Por qué es difícil: cuando mandas 10 fotos juntas, Telegram NO entrega un
    mensaje con 10 adjuntos — entrega 10 mensajes sueltos hermanados por el mismo
    `media_group_id`, y no marca cuál es el último. La única forma de saber que la
    tanda terminó es esperar a que dejen de llegar.

    Esto es un debounce: cada foto nueva invalida el cierre pendiente (subiendo el
    token) y agenda el suyo. El único que sobrevive es el del último archivo, y
    ese confirma el total.

    Se usa asyncio y NO `context.job_queue` A PROPÓSITO: JobQueue **no está
    instalado** en este proyecto (PTB va sin el extra [job-queue], así que
    `context.job_queue` es None). El resto del código ya resuelve lo periódico
    con asyncio.create_task (ver runner.py).
    """
    try:
        await asyncio.sleep(espera)
        if context.user_data.get("pack_tanda_token") != token:
            return   # llegó otro archivo después: no soy el último, me callo
        context.user_data.pop("pack_tanda_token", None)
        with context.bot_data["Session"]() as s:
            n = repo.contar_archivos_pack(s, prod_id)
        await context.bot.send_message(
            chat_id,
            f"✅ Recibí {n} archivo(s) en el pack.\n\n"
            "Puedes seguir mandando más, o cerrar acá.",
            reply_markup=_kb_esperando_archivo(prod_id, pack=True))
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("no se pudo cerrar la tanda del pack")


async def _preguntar_cobro(update, context, prod_id):
    """
    Paso 3 del alta (solo digitales): ¿se regala o se cobra?

    v79 — el "🎁 Regalo" viejo solo ponía precio 0, y el comentario del código
    juraba que así "queda oculto al cliente". FALSO: no hay un solo filtro por
    precio en repo.py. El producto quedaba visible y comprable, y el cliente
    tenía que pasar por el carrito y mandar un COMPROBANTE DE PAGO... de $0.
    El regalo de verdad es `es_gratis=True`: entrega automática, sin pago.
    """
    q = update.callback_query
    texto = ("💰 ¿Este contenido se regala o se cobra?\n\n"
             "🎁 *Regalo* — el cliente lo toca y lo recibe al instante, "
             "sin pagar ni mandar comprobante.\n"
             "💲 *De pago* — se entrega recién cuando apruebes su comprobante.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 Es un regalo (gratis)",
                              callback_data="pcobro:regalo")],
        [InlineKeyboardButton("💲 Se paga", callback_data="pcobro:pago")],
    ])
    if q:
        await q.edit_message_text(texto, parse_mode="Markdown", reply_markup=kb)
    else:
        await update.message.reply_text(texto, parse_mode="Markdown",
                                        reply_markup=kb)
    return PROD_EDITAR


async def _preguntar_max_por_cliente(update, context):
    """Paso 4 del alta: ¿puede comprarlo varias veces o una sola?

    v79 — `cantidad_fija` ya existía y en la ficha se llama literalmente
    "Máximo 1 por cliente", pero NUNCA se preguntaba al crear: todo nacía
    con compra múltiple y había que acordarse de ir a apagarlo a mano."""
    q = update.callback_query
    texto = ("🔢 ¿Cuántas veces lo puede comprar un mismo cliente?")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("1️⃣ Máximo 1 por cliente",
                              callback_data="pmax:si")],
        [InlineKeyboardButton("🔢 Puede comprar varios",
                              callback_data="pmax:no")],
    ])
    if q:
        await q.edit_message_text(texto, reply_markup=kb)
    else:
        await update.message.reply_text(texto, reply_markup=kb)
    return PROD_EDITAR


async def _publicar_producto(update, context, prod_id):
    """
    Cierra el alta: el borrador se PUBLICA (activo=True) y se muestra la ficha.

    v79 — el producto nace `activo=False` justo por esto. Antes se creaba activo
    de una, así que quedaba a la vista del cliente MIENTRAS lo armabas: vacío,
    sin contenido y en $0. Si alguien entraba al menú en ese rato, lo veía.
    """
    with context.bot_data["Session"]() as s:
        repo.actualizar_producto(s, prod_id, activo=True)
    context.user_data.pop("wizard", None)
    context.user_data.pop("dig_esperando", None)
    context.user_data.pop("pack_grupo_visto", None)
    context.user_data.pop("pack_tanda_token", None)
    q = update.callback_query
    if q:
        return await prod_editar(update, context, prod_id)
    # veníamos de un mensaje de texto: no hay callback que editar
    with context.bot_data["Session"]() as s:
        p = repo.get_producto(s, prod_id)
        nombre = p.nombre
    await update.message.reply_text(
        f"✅ *{nombre}* está publicado y visible para tus clientes.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⚙️ Ver / editar la ficha",
                                  callback_data=f"aprod:{prod_id}")],
            [InlineKeyboardButton("➕ Crear otro producto",
                                  callback_data="aprod_nuevo")],
        ]))
    return PROD_EDITAR


async def prod_tipo_elegir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v79 — el admin eligió QUÉ ES el producto. cb: ptipo:<tipo>

    Cada rama pregunta SOLO lo que su tipo necesita:
      🔗 enlace  → la URL. Y nada más: un link de Instagram no tiene precio, ni
                   se regala, ni tiene stock, ni "cuántos quiere el cliente".
      📎 archivo → el archivo → cobro → (precio) → límite por cliente.
      📦 pack    → varios archivos → cobro → (precio) → límite por cliente.
      📝 texto   → el texto → cobro → (precio) → límite por cliente.
      🛒 físico  → precio → stock. Acá el stock SÍ significa algo: hay unidades.

    Los digitales nunca preguntan stock: un video no se agota. Nace ilimitado.
    """
    q = update.callback_query
    await q.answer()
    tipo = q.data.split(":", 1)[1]
    prod_id = context.user_data.get("prod_id")
    if not prod_id:
        return await prod_categorias(update, context)

    # ← Volver: al menú de tipo. v79 — ANTES ESTO ESTABA ROTO: "atras" no
    # matcheaba ninguna rama y caía al else final, que te mandaba a la ficha del
    # producto en vez de un paso atrás. Álvaro: "el botón volver no funciona".
    if tipo == "atras":
        context.user_data.pop("dig_esperando", None)
        context.user_data.pop("pack_grupo_visto", None)
        context.user_data.pop("pack_tanda_token", None)
        if _en_wizard(context):
            with context.bot_data["Session"]() as s:
                p = repo.get_producto(s, prod_id)
                nombre = p.nombre if p else "el producto"
            return await _preguntar_tipo_producto(update, context, nombre)
        return await prod_editar(update, context, prod_id)

    # 📦 PACK — varios archivos juntos
    if tipo == "pack":
        context.user_data["dig_esperando"] = "pack"
        await q.edit_message_text(
            "📦 Mándame los archivos del pack (fotos, videos, PDF, audio…).\n\n"
            "Puedes seleccionar VARIOS y mandarlos todos juntos.\n"
            "Cuando termines, toca ✅ Listo.",
            reply_markup=_kb_esperando_archivo(prod_id, pack=True))
        return PROD_ARCHIVO

    # 📎 ARCHIVO ÚNICO — un video, una foto, un PDF
    if tipo == "archivo":
        context.user_data["dig_esperando"] = "archivo"
        await q.edit_message_text(
            "📎 Mándame el archivo (video, foto, PDF, audio…).",
            reply_markup=_kb_esperando_archivo(prod_id))
        return PROD_ARCHIVO

    # 📝 TEXTO — un código, una clave, un link privado
    if tipo == "texto":
        context.user_data["prod_campo"] = "contenido_texto"
        context.user_data["input_target"] = "producto_digital_texto"
        await q.edit_message_text(
            "📝 Escribe el texto que recibirá el cliente.\n\n"
            "Puede ser un código, una clave, un link privado, etc.")
        return PROD_INPUT

    # 🔗 ENLACE — se pide la URL y se termina. Sin precio, sin regalo, sin
    # stock, sin cantidad: nada de eso significa algo para un link.
    if tipo == "enlace":
        context.user_data["prod_campo"] = "url"
        context.user_data["input_target"] = "producto"
        await q.edit_message_text(
            "🔗 Pega el enlace que abrirá este producto.\n\n"
            "Ejemplos válidos:\n"
            "• Instagram:  https://instagram.com/abby.nova.of\n"
            "• Web:  https://papelarte.cl\n"
            "• WhatsApp:  https://wa.me/56912345678\n\n"
            "⚠️ Debe empezar con https:// (o tg:// para Telegram).")
        return PROD_INPUT

    # 🛒 FÍSICO — el único que lleva stock de verdad
    if tipo == "fisico":
        context.user_data["input_target"] = "prod_nuevo"
        context.user_data["prod_campo"] = "precio_base"
        _pp = _pais(context)
        await q.edit_message_text(
            f"💲 Precio en {moneda.nombre_moneda(_pp)} "
            f"(ej: {moneda.ejemplo_input(_pp)}):")
        return PROD_INPUT

    # cualquier otra cosa: a la ficha, que lo tiene todo
    return await prod_editar(update, context, prod_id)


async def prod_cobro_elegir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v79 — ¿regalo o de pago? cb: pcobro:<regalo|pago>"""
    q = update.callback_query
    await q.answer()
    opcion = q.data.split(":", 1)[1]
    prod_id = context.user_data["prod_id"]

    if opcion == "regalo":
        # el regalo REAL: es_gratis => entrega automática, sin carrito ni
        # comprobante. Precio 0 a secas NO alcanzaba (ver _preguntar_cobro).
        with context.bot_data["Session"]() as s:
            repo.actualizar_producto(s, prod_id, precio_base=0)
            repo.marcar_gratis(s, prod_id, True)
        return await _publicar_producto(update, context, prod_id)

    # de pago: recién acá se pregunta el precio
    context.user_data["prod_campo"] = "wiz_precio"
    context.user_data["input_target"] = "wizard"
    _pp = _pais(context)
    await q.edit_message_text(
        f"💲 ¿Cuánto cuesta? (en {moneda.nombre_moneda(_pp)}, "
        f"ej: {moneda.ejemplo_input(_pp)})")
    return PROD_INPUT


async def prod_max_elegir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v79 — ¿máximo 1 por cliente? cb: pmax:<si|no>"""
    q = update.callback_query
    await q.answer()
    prod_id = context.user_data["prod_id"]
    solo_uno = q.data.split(":", 1)[1] == "si"
    with context.bot_data["Session"]() as s:
        repo.actualizar_producto(s, prod_id, cantidad_fija=solo_uno)
    return await _publicar_producto(update, context, prod_id)


async def prod_pack_fin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v79 — '✅ Listo, ya subí todo' desde la pantalla de espera de archivos.

    Este botón ya se dibujaba antes, pero estaba MUERTO: el estado PROD_ARCHIVO
    no tenía ni un CallbackQueryHandler registrado, y `aprod:` tampoco estaba en
    los fallbacks. Tocarlo no hacía absolutamente nada."""
    q = update.callback_query
    prod_id = context.user_data["prod_id"]
    with context.bot_data["Session"]() as s:
        n = repo.contar_archivos_pack(s, prod_id)
    if n == 0:
        await q.answer("Todavía no me mandaste ningún archivo.", show_alert=True)
        return PROD_ARCHIVO
    await q.answer()
    context.user_data.pop("dig_esperando", None)
    context.user_data.pop("pack_grupo_visto", None)
    context.user_data.pop("pack_tanda_token", None)
    if _en_wizard(context):
        return await _preguntar_cobro(update, context, prod_id)
    return await _mostrar_pack(update, context, prod_id)


async def prod_digital_tipo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El admin eligió archivo/pack/texto al EDITAR un producto ya existente.
    callback: pdig:<tipo>. (En el alta nueva esto lo cubre `ptipo:` directo.)"""
    q = update.callback_query
    await q.answer()
    tipo = q.data.split(":")[1]
    prod_id = context.user_data["prod_id"]
    if tipo == "archivo":
        context.user_data["dig_esperando"] = "archivo"
        await q.edit_message_text(
            "📎 Envíame ahora el archivo (foto, PDF, ZIP, video, audio…) que se "
            "entregará al cliente cuando apruebes su pago.",
            reply_markup=_kb_esperando_archivo(prod_id))
        return PROD_ARCHIVO
    elif tipo == "pack":
        return await _mostrar_pack(update, context, prod_id)
    else:  # texto
        context.user_data["prod_campo"] = "contenido_texto"
        context.user_data["input_target"] = "producto_digital_texto"
        await q.edit_message_text(
            "📝 Escribe el texto que se entregará al cliente al aprobar el pago.\n\n"
            "Puede ser un código, un link privado, una clave de licencia, etc.")
        return PROD_INPUT


async def _mostrar_pack(update, context, prod_id):
    """Menú del pack: lista los archivos cargados + agregar + texto + terminar."""
    q = update.callback_query
    with context.bot_data["Session"]() as s:
        archivos = repo.listar_archivos_pack(s, prod_id)
        p = repo.get_producto(s, prod_id)
        tiene_texto = bool(p.contenido_texto)
    filas = []
    for a in archivos:
        etiqueta = {"foto": "🖼️", "video": "🎬", "audio": "🎵",
                    "documento": "📄"}.get(a.tipo, "📎")
        candado = "🔒" if a.proteger_descarga else "🔓"
        filas.append([
            InlineKeyboardButton(
                f"{etiqueta} {a.nombre or a.tipo}", callback_data=f"packinfo:{a.id}"),
            InlineKeyboardButton(candado, callback_data=f"packprot:{a.id}"),
            InlineKeyboardButton("🗑️", callback_data=f"packdel:{a.id}"),
        ])
    filas.append([InlineKeyboardButton("➕ Agregar archivo", callback_data="packadd")])
    filas.append([InlineKeyboardButton(
        "📝 Editar texto del pack" if tiene_texto else "📝 Agregar texto al pack",
        callback_data="packtexto")])
    filas.append([InlineKeyboardButton("✅ Listo", callback_data=f"aprod:{prod_id}")])
    n = len(archivos)
    resumen = f"{n} archivo(s)" + (" + texto" if tiene_texto else "")
    texto = ("📦 Pack de contenido digital.\n"
             "Agrega todos los archivos que quieras (PDF, fotos, video, audio) y "
             "opcionalmente un texto. Todo se entrega junto al aprobar el pago.\n\n"
             f"Actual: {resumen}")
    if q:
        try:
            await q.edit_message_text(texto, reply_markup=InlineKeyboardMarkup(filas))
        except Exception as e:
            if "not modified" not in str(e).lower():
                raise
    else:
        await update.message.reply_text(texto, reply_markup=InlineKeyboardMarkup(filas))
    return PROD_EDITAR


async def prod_pack_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Acciones del pack: agregar archivo, quitar archivo, agregar/editar texto."""
    q = update.callback_query
    await q.answer()
    prod_id = context.user_data["prod_id"]
    if q.data == "packadd":
        context.user_data["dig_esperando"] = "pack"
        await q.edit_message_text(
            "📎 Mándame los archivos para el pack (fotos, PDF, video, audio…).\n\n"
            "Puedes seleccionar VARIAS fotos y mandarlas todas juntas: entran "
            "todas al pack.\n\n"
            "Cuando termines, toca ✅ Listo.",
            reply_markup=_kb_esperando_archivo(prod_id, pack=True))
        return PROD_ARCHIVO
    if q.data == "packtexto":
        context.user_data["prod_campo"] = "pack_texto"
        context.user_data["input_target"] = "producto_pack_texto"
        await q.edit_message_text(
            "📝 Escribe el texto que irá en el pack (descripción, código, link…).\n"
            "Se entrega junto con los archivos.")
        return PROD_INPUT
    if q.data.startswith("packdel:"):
        archivo_id = int(q.data.split(":")[1])
        with context.bot_data["Session"]() as s:
            repo.quitar_archivo_pack(s, archivo_id)
        return await _mostrar_pack(update, context, prod_id)
    if q.data.startswith("packprot:"):
        archivo_id = int(q.data.split(":")[1])
        with context.bot_data["Session"]() as s:
            nuevo = repo.toggle_proteger_archivo(s, archivo_id)
        aviso = ("🔒 Este archivo quedó con descarga bloqueada (no se puede reenviar "
                 "ni guardar). Ojo: no bloquea capturas de pantalla."
                 if nuevo else
                 "🔓 Este archivo quedó con descarga permitida.")
        await q.answer(aviso, show_alert=True)
        return await _mostrar_pack(update, context, prod_id)
    if q.data.startswith("packinfo:"):
        # el botón del nombre solo informa; el estado real se ve en el candado
        await q.answer("Usa 🔒/🔓 para proteger y 🗑️ para quitar este archivo.",
                       show_alert=False)
        return PROD_EDITAR
    return PROD_EDITAR


async def prod_recibir_archivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el archivo del contenido digital y guarda su file_id."""
    msg = update.message
    modo = context.user_data.get("dig_esperando")
    if modo not in ("archivo", "pack", "teaser"):
        return PROD_ARCHIVO
    file_id = None
    nombre = None
    archivo_tipo = None
    if msg.document:
        file_id = msg.document.file_id
        nombre = msg.document.file_name
        # un video o audio pesado (o subido desde PC) suele llegar como documento;
        # respetamos su mime para entregarlo con el método correcto de Telegram
        mime = (msg.document.mime_type or "").lower()
        if mime.startswith("video/"):
            archivo_tipo = "video"
        elif mime.startswith("audio/"):
            archivo_tipo = "audio"
        elif mime.startswith("image/"):
            archivo_tipo = "foto"
        else:
            archivo_tipo = "documento"
    elif msg.photo:
        file_id = msg.photo[-1].file_id
        nombre = "imagen"
        archivo_tipo = "foto"
    elif msg.audio:
        file_id = msg.audio.file_id
        nombre = msg.audio.file_name or "audio"
        archivo_tipo = "audio"
    elif msg.video:
        file_id = msg.video.file_id
        nombre = "video"
        archivo_tipo = "video"
    elif msg.voice:
        file_id = msg.voice.file_id
        nombre = "nota de voz"
        archivo_tipo = "audio"
    elif getattr(msg, "video_note", None):
        file_id = msg.video_note.file_id
        nombre = "video"
        archivo_tipo = "video"
    if not file_id:
        await msg.reply_text("Envíame un archivo, foto, audio o video (o toca /admin para salir).")
        return PROD_ARCHIVO

    prod_id = context.user_data["prod_id"]

    # v65 — el ADELANTO gratis: archivo aparte del contenido pagado
    if modo == "teaser":
        with context.bot_data["Session"]() as s:
            repo.set_teaser(s, prod_id, file_id=file_id, tipo=archivo_tipo)
            p = repo.get_producto(s, prod_id)
            seg = getattr(p, "teaser_segundos", 0) or 0
        context.user_data.pop("dig_esperando", None)
        await msg.reply_text(
            f"✅ Adelanto guardado ({nombre}).\n\n"
            + (f"El gancho sale a los {seg}s de enviarlo.\n"
               if seg else
               "Todavía NO tiene gancho diferido: ponle los segundos si quieres "
               "que el bot mande el mensaje solo.\n")
            + "\nEste archivo lo ve cualquiera SIN pagar. El contenido completo "
              "sigue saliendo solo al aprobar el pago.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⏱️ Poner los segundos",
                                      callback_data="pedit:teaser_seg")],
                [InlineKeyboardButton("✏️ Texto del gancho",
                                      callback_data="pedit:teaser_txt")],
                [InlineKeyboardButton("✅ Listo",
                                      callback_data=f"aprod:{prod_id}")],
            ]))
        return PROD_EDITAR

    # modo pack: agregar al pack
    if modo == "pack":
        with context.bot_data["Session"]() as s:
            repo.agregar_archivo_pack(s, prod_id, file_id, archivo_tipo, nombre)
            n = repo.contar_archivos_pack(s, prod_id)

        # v64 — VARIAS FOTOS DE UNA. Cuando seleccionas 10 fotos en Telegram y
        # las mandas juntas, NO llega un mensaje con 10: llegan 10 mensajes
        # sueltos, hermanados por un mismo `media_group_id`.
        #
        # v79 — LO QUE FALTABA. La v64 dejó de tragarse las fotos hermanas (bien),
        # pero contestaba "te confirmo el total al terminar" y NUNCA confirmaba:
        # no existía el cierre. Álvaro: "no sale de ese mensaje, jamás me avisa
        # que ya las subió". Telegram no marca cuál es la última foto de la tanda,
        # así que la única forma de saber que terminó es esperar a que dejen de
        # llegar: eso es `_cerrar_tanda_pack` (debounce).
        grupo = getattr(msg, "media_group_id", None)
        if grupo:
            context.user_data["pack_grupo_visto"] = grupo
            token = (context.user_data.get("pack_tanda_token") or 0) + 1
            context.user_data["pack_tanda_token"] = token
            # cada archivo nuevo agenda su propio cierre e invalida el anterior
            asyncio.create_task(_cerrar_tanda_pack(
                context, msg.chat_id, prod_id, token))
            return PROD_ARCHIVO

        # archivo suelto: se confirma en el acto, con botones VIVOS (antes el
        # "✅ Listo" de acá no hacía nada: PROD_ARCHIVO no tenía callbacks).
        context.user_data.pop("pack_grupo_visto", None)
        context.user_data.pop("pack_tanda_token", None)
        await msg.reply_text(
            f"✅ Agregado al pack ({nombre}). Van {n} archivo(s).\n\n"
            "Puedes seguir mandando archivos (de a uno o varios juntos), "
            "o tocar ✅ Listo.",
            reply_markup=_kb_esperando_archivo(prod_id, pack=True))
        # NO se apaga el modo pack: si manda otra foto, entra igual.
        return PROD_ARCHIVO

    # modo archivo único
    with context.bot_data["Session"]() as s:
        repo.marcar_producto_digital(
            s, prod_id, "archivo", archivo_file_id=file_id,
            archivo_nombre=nombre, archivo_tipo=archivo_tipo)
    context.user_data.pop("dig_esperando", None)

    # v79 — en el ALTA la conversación sigue: cobro → (precio) → límite por
    # cliente → publicar. Antes cortaba acá con un "← Volver" y el producto
    # quedaba con el precio que hubieras puesto ANTES de saber qué era.
    if _en_wizard(context):
        await msg.reply_text(f"✅ Archivo guardado ({nombre}).")
        return await _preguntar_cobro(update, context, prod_id)

    await msg.reply_text(
        f"✅ Archivo guardado como contenido digital ({nombre}).\n"
        "Se entregará solo cuando apruebes el pago del cliente.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data=f"aprod:{prod_id}")]]))
    return PROD_EDITAR


async def _mostrar_etiquetas(update, context, prod_id):
    """Menú de etiquetas de un producto: lista + agregar + quitar."""
    q = update.callback_query
    with context.bot_data["Session"]() as s:
        etiquetas = repo.listar_etiquetas(s, prod_id)
    filas = [[InlineKeyboardButton(f"🗑️ {et}", callback_data=f"petq_del:{et}")]
             for et in etiquetas]
    filas.append([InlineKeyboardButton("➕ Agregar etiqueta", callback_data="petq_add")])
    filas.append([InlineKeyboardButton("← Volver", callback_data=f"aprod:{prod_id}")])
    actuales = ", ".join(etiquetas) if etiquetas else "(ninguna todavía)"
    texto = ("🏷️ Etiquetas de este producto.\n"
             "Sirven para que el asistente lo recomiende según lo que le gusta al "
             "cliente.\n\n"
             f"Actuales: {actuales}")
    if q:
        await q.edit_message_text(texto, reply_markup=InlineKeyboardMarkup(filas))
    else:
        await update.message.reply_text(texto, reply_markup=InlineKeyboardMarkup(filas))
    return PROD_EDITAR


async def prod_etiqueta_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Agregar o quitar etiqueta. callbacks: petq_add | petq_del:<etiqueta>"""
    q = update.callback_query
    await q.answer()
    prod_id = context.user_data["prod_id"]
    if q.data == "petq_add":
        context.user_data["prod_campo"] = "etiqueta_nueva"
        context.user_data["input_target"] = "producto_etiqueta"
        await q.edit_message_text(
            "Escribe la etiqueta a agregar (una palabra o frase corta).\n"
            "Ej: romance, keto, cinematográfico, nivel-básico…")
        return PROD_INPUT
    if q.data.startswith("petq_del:"):
        etiqueta = q.data.split(":", 1)[1]
        with context.bot_data["Session"]() as s:
            repo.quitar_etiqueta(s, prod_id, etiqueta)
        return await _mostrar_etiquetas(update, context, prod_id)
    return PROD_EDITAR


async def prod_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    # v79 — arrancar limpio: si un alta anterior quedó a medias, sus flags no
    # deben contaminar esta (te subiría los archivos al producto equivocado).
    for k in ("wizard", "dig_esperando", "pack_grupo_visto",
              "pack_tanda_token", "prod_id"):
        context.user_data.pop(k, None)
    context.user_data["nuevo_prod"] = {"categoria_id": context.user_data["cat_id"]}
    context.user_data["input_target"] = "prod_nuevo"
    context.user_data["prod_campo"] = "nombre"
    await q.edit_message_text("Nombre del nuevo producto:")
    return PROD_INPUT


async def prod_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    target = context.user_data.get("input_target")

    # contenido digital tipo texto (código, link, clave)
    if target == "producto_digital_texto":
        prod_id = context.user_data["prod_id"]
        with context.bot_data["Session"]() as s:
            repo.marcar_producto_digital(s, prod_id, "texto", contenido_texto=txt)
        context.user_data.pop("input_target", None)
        # v79 — en el alta la conversación sigue (cobro → precio → límite)
        if _en_wizard(context):
            await update.message.reply_text("✅ Texto guardado.")
            return await _preguntar_cobro(update, context, prod_id)
        await update.message.reply_text(
            "✅ Texto guardado como contenido digital.\n"
            "Se entregará solo cuando apruebes el pago del cliente.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_prods")]]))
        return PROD_LISTA

    # nueva etiqueta para recomendación
    if target == "producto_etiqueta":
        prod_id = context.user_data["prod_id"]
        with context.bot_data["Session"]() as s:
            repo.agregar_etiqueta(s, prod_id, txt)
        context.user_data.pop("input_target", None)
        return await _mostrar_etiquetas(update, context, prod_id)

    # texto que acompaña a un pack (descripción, código, link)
    if target == "producto_pack_texto":
        prod_id = context.user_data["prod_id"]
        with context.bot_data["Session"]() as s:
            p = repo.get_producto(s, prod_id)
            p.tipo_producto = "digital"
            p.contenido_texto = txt
            s.commit()
        context.user_data.pop("input_target", None)
        return await _mostrar_pack(update, context, prod_id)
    campo = context.user_data.get("prod_campo")

    if target == "prod_nuevo":
        np = context.user_data["nuevo_prod"]
        if campo == "nombre":
            # v79 — EL PRODUCTO SE CREA ACÁ, como BORRADOR (activo=False).
            #
            # Antes se creaba recién después de precio + descripción + stock, y
            # el TIPO se preguntaba AL FINAL: por eso a un enlace de Instagram le
            # pedía precio y stock. Ahora existe primero (para poder colgarle los
            # archivos del pack, que necesitan un prod_id) y cada rama pregunta
            # solo lo suyo.
            #
            # Nace activo=False a propósito: `activo` es lo ÚNICO que esconde un
            # producto del cliente. El "precio 0 lo oculta" que decía el código
            # viejo es falso — no hay un solo filtro por precio en repo.py — así
            # que hasta ahora el producto quedaba a la venta, vacío, mientras lo
            # armabas. Se publica solo al terminar el alta.
            with context.bot_data["Session"]() as s:
                nuevo = repo.crear_producto(
                    s, np["categoria_id"], txt, 0, stock=None)
                nuevo.activo = False
                s.commit()
                nuevo_id = nuevo.id
            context.user_data["prod_id"] = nuevo_id
            context.user_data["wizard"] = True
            context.user_data.pop("input_target", None)
            context.user_data.pop("prod_campo", None)
            return await _preguntar_tipo_producto(update, context, txt)
        if campo == "precio_base":
            # rama 🛒 FÍSICO: es el único tipo al que se le pregunta precio acá
            # (y stock después). Los digitales pasan por `wiz_precio`.
            _pp = _pais(context)
            _val = moneda.parse(txt, _pp)
            if _val is None or _val < 0:
                await update.message.reply_text(
                    f"No entendí ese precio. Escríbelo en números "
                    f"(ej: {moneda.ejemplo_input(_pp)}).")
                return PROD_INPUT
            prod_id = context.user_data["prod_id"]
            with context.bot_data["Session"]() as s:
                repo.actualizar_producto(s, prod_id, precio_base=_val)
            context.user_data["prod_campo"] = "stock"
            await update.message.reply_text(
                "📦 Stock: ¿cuántas unidades tienes?\n"
                "(un número, o escribe 'ilimitado')")
            return PROD_INPUT
        if campo == "stock":
            prod_id = context.user_data["prod_id"]
            stock = (None if txt.lower().startswith("ilim")
                     else int(''.join(filter(str.isdigit, txt)) or 0))
            with context.bot_data["Session"]() as s:
                repo.actualizar_producto(s, prod_id, stock=stock)
            context.user_data.pop("input_target", None)
            context.user_data.pop("prod_campo", None)
            return await _preguntar_max_por_cliente(update, context)
        return PROD_INPUT

    # v79 — precio del asistente (digitales de pago): después va el límite por
    # cliente, y recién ahí se publica.
    if target == "wizard" and campo == "wiz_precio":
        _pp = _pais(context)
        _val = moneda.parse(txt, _pp)
        if _val is None or _val <= 0:
            await update.message.reply_text(
                f"No entendí ese precio. Escríbelo en números "
                f"(ej: {moneda.ejemplo_input(_pp)}).")
            return PROD_INPUT
        prod_id = context.user_data["prod_id"]
        with context.bot_data["Session"]() as s:
            repo.actualizar_producto(s, prod_id, precio_base=_val)
            repo.marcar_gratis(s, prod_id, False)
        context.user_data.pop("input_target", None)
        context.user_data.pop("prod_campo", None)
        return await _preguntar_max_por_cliente(update, context)

    # edición existente
    prod_id = context.user_data["prod_id"]
    valor = txt

    # v65 — campos del teaser: se guardan por su propia vía, no por actualizar_producto
    if campo in ("teaser_segundos", "teaser_texto"):
        with context.bot_data["Session"]() as s:
            if campo == "teaser_segundos":
                seg = int(''.join(filter(str.isdigit, txt)) or 0)
                repo.set_teaser(s, prod_id, segundos=seg)
                p = repo.get_producto(s, prod_id)
                seg = getattr(p, "teaser_segundos", 0) or 0   # ya viene topeado
                aviso = (f"⏱️ Listo: el gancho sale a los {seg}s de enviado el "
                         f"adelanto." if seg else
                         "⏱️ Gancho diferido APAGADO. Solo va el botón fijo "
                         "debajo del adelanto.")
            else:
                repo.set_teaser(s, prod_id, texto=txt)
                aviso = f"✏️ Listo. El gancho dirá:\n\n«{txt}»"
        context.user_data.pop("prod_campo", None)
        context.user_data.pop("input_target", None)
        await update.message.reply_text(
            aviso,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver al producto",
                                     callback_data=f"aprod:{prod_id}")]]))
        return PROD_EDITAR

    if campo == "precio_base":
        valor = 0 if txt == "." else int(''.join(filter(str.isdigit, txt)) or 0)
    elif campo == "stock":
        valor = None if txt.lower().startswith("ilim") else int(
            ''.join(filter(str.isdigit, txt)) or 0)
    elif campo == "url":
        if txt == ".":
            # quitar el enlace: vuelve a producto simple
            with context.bot_data["Session"]() as s:
                repo.actualizar_producto(
                    s, prod_id, url=None, tipo_producto="simple")
            await update.message.reply_text(
                "✅ Enlace quitado. Vuelve a ser un producto normal.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_prods")]]))
            return PROD_LISTA
        url_ok, error = _validar_url(txt)
        if url_ok is None:
            await update.message.reply_text(
                f"❌ {error}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Cancelar", callback_data="a_prods")]]))
            return PROD_INPUT
        with context.bot_data["Session"]() as s:
            repo.actualizar_producto(
                s, prod_id, url=url_ok, tipo_producto="enlace")
        # v79 — un ENLACE termina acá y se publica. No se le pregunta precio,
        # ni si es regalo, ni stock, ni cuántos puede llevar el cliente: un link
        # de Instagram no tiene nada de eso. Álvaro: "si es un link de mi
        # instagram no debería preguntar si tiene un precio o no".
        if _en_wizard(context):
            await update.message.reply_text(f"🔗 Enlace guardado:\n{url_ok}")
            return await _publicar_producto(update, context, prod_id)
        await update.message.reply_text(
            f"✅ Listo. Este producto ahora abre:\n{url_ok}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✏️ Seguir editándolo",
                                     callback_data=f"aprod:{prod_id}")],
                [InlineKeyboardButton("← Volver", callback_data="a_prods")]]))
        return PROD_EDITAR
    with context.bot_data["Session"]() as s:
        repo.actualizar_producto(s, prod_id, **{campo: valor})
    await update.message.reply_text(
        "✅ Actualizado.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_prods")]]))
    return PROD_LISTA


# ---------- VARIANTES ----------

async def var_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    prod_id = context.user_data["prod_id"]
    with context.bot_data["Session"]() as s:
        variantes = repo.listar_variantes(s, prod_id, solo_activas=False)
    filas = []
    for v in variantes:
        extra = (f" (+{fmt_clp(v.precio_adicional, _pais(context))})"
                 if v.precio_adicional else f" (+{fmt_clp(0, _pais(context))})")
        estado = "" if v.activa else " ⛔"
        filas.append([InlineKeyboardButton(
            f"{v.valor}{extra}{estado}", callback_data=f"avar:{v.id}")])
    filas.append([InlineKeyboardButton("➕ Nueva variante", callback_data="avar_nueva")])
    filas.append([InlineKeyboardButton("← Volver", callback_data=f"aprod:{prod_id}")])
    await q.edit_message_text("🎛️ Variantes:", reply_markup=InlineKeyboardMarkup(filas))
    return VAR_LISTA


async def var_editar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    var_id = int(q.data.split(":")[1])
    context.user_data["var_id"] = var_id
    with context.bot_data["Session"]() as s:
        v = repo.get_variante(s, var_id)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Valor", callback_data="vedit:valor"),
         InlineKeyboardButton("💲 Precio extra", callback_data="vedit:precio_adicional")],
        [InlineKeyboardButton("🚫 Desactivar" if v.activa else "✅ Activar",
                              callback_data="vedit:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="vedit:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="pedit:variantes")],
    ])
    await q.edit_message_text(
        f"{v.valor} — +{fmt_clp(v.precio_adicional, _pais(context))}\n"
        f"{'activa' if v.activa else 'inactiva'}",
        reply_markup=kb)
    return VAR_EDITAR


async def var_editar_campo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":")[1]
    var_id = context.user_data["var_id"]

    if campo == "toggle":
        with context.bot_data["Session"]() as s:
            v = repo.get_variante(s, var_id)
            repo.actualizar_variante(s, var_id, activa=not v.activa)
        return await var_lista(update, context)
    if campo == "eliminar":
        with context.bot_data["Session"]() as s:
            repo.eliminar_variante(s, var_id)
        return await var_lista(update, context)

    prompts = {"valor": "Nuevo valor (ej: 30 minutos):",
               "precio_adicional": "Precio extra (número, 0 si es base):"}
    context.user_data["var_campo"] = campo
    context.user_data["input_target"] = "variante"
    await q.edit_message_text(prompts[campo])
    return VAR_INPUT


async def var_nueva(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["nueva_var"] = {"producto_id": context.user_data["prod_id"]}
    context.user_data["input_target"] = "var_nueva"
    context.user_data["var_campo"] = "nombre"
    await q.edit_message_text("Nombre de la variante (ej: Duración):")
    return VAR_INPUT


async def var_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    target = context.user_data.get("input_target")
    campo = context.user_data.get("var_campo")

    if target == "var_nueva":
        nv = context.user_data["nueva_var"]
        if campo == "nombre":
            nv["nombre"] = txt
            context.user_data["var_campo"] = "valor"
            await update.message.reply_text("Valor (ej: 30 minutos):")
            return VAR_INPUT
        if campo == "valor":
            nv["valor"] = txt
            context.user_data["var_campo"] = "precio_adicional"
            _pp = _pais(context)
            await update.message.reply_text(
                f"Precio extra en {moneda.nombre_moneda(_pp)} "
                f"(ej: {moneda.ejemplo_input(_pp)}, o 0 si es el precio base):")
            return VAR_INPUT
        if campo == "precio_adicional":
            _pp = _pais(context)
            _val = moneda.parse(txt, _pp)          # v74: respeta centavos
            if _val is None or _val < 0:
                await update.message.reply_text(
                    f"No entendí ese precio. Escríbelo en números "
                    f"(ej: {moneda.ejemplo_input(_pp)}), o 0.")
                return VAR_INPUT
            nv["precio_adicional"] = _val
            with context.bot_data["Session"]() as s:
                repo.crear_variante(s, nv["producto_id"], nv["nombre"],
                                    nv["valor"], nv["precio_adicional"])
            await update.message.reply_text(
                "✅ Variante creada.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="pedit:variantes")]]))
            return VAR_LISTA

    var_id = context.user_data["var_id"]
    valor = txt
    if campo == "precio_adicional":
        valor = int(''.join(filter(str.isdigit, txt)) or 0)
    with context.bot_data["Session"]() as s:
        repo.actualizar_variante(s, var_id, **{campo: valor})
    await update.message.reply_text(
        "✅ Actualizado.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="pedit:variantes")]]))
    return VAR_LISTA


# ---------- PEDIDOS ----------

async def pedidos_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        pendientes = repo.listar_pedidos_por_estado(s, "pendiente_pago")
        pagados = repo.listar_pedidos_por_estado(s, "pago_recibido")
    pedidos = pendientes + pagados
    if not pedidos:
        await q.edit_message_text(
            "No hay pedidos pendientes.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_menu")]]))
        return PEDIDOS_LISTA
    filas = []
    for p in pedidos[:20]:
        # 🚚 = hay que despacharlo (el cliente dejó dirección)
        envio = "🚚 " if (p.datos_cliente or {}).get("direccion") else ""
        filas.append([InlineKeyboardButton(
            f"{envio}#{p.id} — {fmt_clp(p.precio_total, _pais(context))} — {p.estado}",
            callback_data=f"aped:{p.id}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_menu")])
    await q.edit_message_text("📋 Pedidos:", reply_markup=InlineKeyboardMarkup(filas))
    return PEDIDOS_LISTA


async def _pintar_pedido_detalle(update, context, pedido_id):
    """Dibuja la vista de detalle de un pedido. Reutilizable (ej: al cancelar
    el submenú de motivos de rechazo, para volver a esta misma pantalla)."""
    q = update.callback_query
    with context.bot_data["Session"]() as s:
        p = repo.get_pedido(s, pedido_id)
        items = (p.items_json or []) if p else []
    # FIX v44: guard si el pedido desapareció entre la lista y el detalle
    if not p:
        await q.edit_message_text(
            "Ese pedido ya no existe.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_pedidos")]]))
        return PEDIDOS_LISTA
    lineas = [f"Pedido #{p.id} — {p.estado}", f"Total: {fmt_clp(p.precio_total, _pais(context))}", ""]
    for it in items:
        lineas.append(f"• {it['nombre']} x{it['cantidad']} — {fmt_clp(it['subtotal'], _pais(context))}")
    dc = p.datos_cliente or {}
    if dc.get("cupon"):
        lineas.append(f"🎟️ Cupón usado: {dc['cupon']}")
    # envío físico (v58). Ojo: este mensaje va SIN parse_mode, así que una calle
    # con guion bajo o asterisco no rompe nada.
    if dc.get("direccion"):
        lineas.append("")
        lineas.append(f"📍 ENVIAR A: {dc['direccion']}")
    lineas.append("")
    lineas.append(f"Cliente: {dc.get('nombre') or '—'} | {dc.get('telefono') or '—'}")
    # v78/v93: si el pedido tiene un motivo de rechazo, mostrarlo. Desde v93 el
    # rechazo cancela el pedido, así que ya no filtramos por 'pendiente_pago':
    # si el dueño abre un pedido rechazado quiere ver por qué se rechazó.
    if p.motivo_rechazo:
        lineas.append("")
        lineas.append(f"🚫 Motivo del rechazo: {p.motivo_rechazo}")

    filas = []
    if p.estado == "pendiente_pago":
        filas.append([InlineKeyboardButton("✅ Aprobar pago", callback_data="pact:aprobar"),
                      InlineKeyboardButton("❌ Rechazar", callback_data="pact:rechazar")])
    elif p.estado in ("pago_recibido", "en_preparacion"):
        filas.append([InlineKeyboardButton("📦 Marcar entregado", callback_data="pact:entregar")])
    if p.estado in ("pendiente_pago", "pago_recibido", "en_preparacion"):
        # cancelar devuelve las unidades al stock (v44)
        filas.append([InlineKeyboardButton("✖️ Cancelar pedido (devuelve stock)",
                                           callback_data="pact:cancelar")])
    if p.comprobante_file_id:
        filas.append([InlineKeyboardButton("🖼️ Ver comprobante", callback_data="pact:comprobante")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_pedidos")])
    await q.edit_message_text("\n".join(lineas),
                              reply_markup=InlineKeyboardMarkup(filas))
    return PEDIDO_DET


async def pedido_detalle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    pedido_id = int(q.data.split(":")[1])
    context.user_data["pedido_id"] = pedido_id
    return await _pintar_pedido_detalle(update, context, pedido_id)


def _kb_motivos_rechazo_panel():
    """Menú de motivos preestablecidos + 'escribir otro', para el panel."""
    filas = [[InlineKeyboardButton(f"• {texto}", callback_data=f"pactrechm:{clave}")]
             for clave, texto in repo.MOTIVOS_RECHAZO_PAGO]
    filas.append([InlineKeyboardButton("✍️ Otro motivo (escribir)",
                                       callback_data="pactrechm:otro")])
    filas.append([InlineKeyboardButton("◀️ Cancelar", callback_data="pactrechm:cancelar")])
    return InlineKeyboardMarkup(filas)


async def pedido_rechazar_motivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El dueño tocó un motivo preestablecido (o 'Otro'/'Cancelar') dentro del panel."""
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":", 1)[1]
    pedido_id = context.user_data["pedido_id"]

    if clave == "cancelar":
        return await _pintar_pedido_detalle(update, context, pedido_id)

    if clave == "otro":
        await q.edit_message_text(
            "✍️ Escríbeme el motivo del rechazo (se lo enviaré al cliente).")
        return PEDIDO_RECHAZO_MOTIVO

    motivo = dict(repo.MOTIVOS_RECHAZO_PAGO).get(clave, "No especificado")
    from .tienda import _finalizar_rechazo_pedido
    await _finalizar_rechazo_pedido(context, pedido_id, motivo)
    await q.edit_message_text(
        f"❌ Pedido #{pedido_id} rechazado.\nMotivo: {motivo}\n\nSe avisó al cliente.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_pedidos")]]))
    return PEDIDOS_LISTA


async def pedido_rechazo_motivo_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el texto libre del motivo (caso 'Otro motivo') dentro del panel."""
    pedido_id = context.user_data.get("pedido_id")
    motivo = (update.message.text or "").strip()
    from .tienda import _finalizar_rechazo_pedido
    await _finalizar_rechazo_pedido(context, pedido_id, motivo)
    await update.message.reply_text(
        f"❌ Pedido #{pedido_id} rechazado. Se avisó al cliente con el motivo.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_pedidos")]]))
    return PEDIDOS_LISTA


async def pedido_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    pedido_id = context.user_data["pedido_id"]

    if accion == "comprobante":
        with context.bot_data["Session"]() as s:
            p = repo.get_pedido(s, pedido_id)
        if p.comprobante_file_id:
            await context.bot.send_photo(chat_id=q.message.chat_id,
                                         photo=p.comprobante_file_id)
        return PEDIDO_DET

    # v78: rechazar ya no aplica el estado directo — primero pide el motivo
    # (preestablecido o texto libre) mediante pedido_rechazar_motivo.
    if accion == "rechazar":
        await q.edit_message_text(
            "¿Por qué se rechaza el pago?",
            reply_markup=_kb_motivos_rechazo_panel())
        return PEDIDO_DET

    mapa = {"aprobar": "pago_recibido",
            "entregar": "entregado", "cancelar": "cancelado"}
    nuevo = mapa.get(accion)
    with context.bot_data["Session"]() as s:
        p = repo.cambiar_estado_pedido(s, pedido_id, nuevo)
        # FIX v44: si el pedido ya no existe, antes reventaba con p.user_id.
        if not p:
            await q.edit_message_text(
                "Ese pedido ya no existe.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_pedidos")]]))
            return PEDIDOS_LISTA
        user_id = p.user_id
        # al CANCELAR, las unidades vuelven al stock (fix v44: antes el stock
        # descontado al crear el pedido se perdía para siempre)
        if nuevo == "cancelado":
            repo.restaurar_stock_pedido(s, pedido_id)
    # notificar al usuario
    avisos = {
        "pago_recibido": "✅ Tu pago fue aprobado. Preparando tu pedido…",
        "entregado": "📦 Tu pedido fue entregado. ¡Gracias!",
        "cancelado": ("❌ Tu pedido fue cancelado. Si crees que es un error, "
                      "contáctanos y lo revisamos."),
    }
    if nuevo in avisos:
        try:
            await context.bot.send_message(chat_id=user_id, text=avisos[nuevo])
        except Exception:
            pass

    # entrega automática: si el pago se aprobó y el pedido tiene productos
    # digitales entregables, mandarlos al toque (archivo o texto).
    if nuevo == "pago_recibido":
        todo_digital, todo_ok = await _entregar_digitales(
            context, pedido_id, user_id)
        # v60 — AUTO-ENTREGADO.
        # Si el pedido es SOLO digital y los archivos salieron bien, el bot ya
        # cumplió: no tiene sentido que el dueño entre a tocar "Marcar
        # entregado" a mano. Se marca solo.
        # Si algo falló (el cliente bloqueó al bot, un file_id malo), NO se
        # marca: queda pendiente y el dueño lo ve, que es lo correcto.
        # Si el pedido lleva algo físico, tampoco: eso hay que despacharlo.
        if todo_digital and todo_ok:
            with context.bot_data["Session"]() as s:
                repo.cambiar_estado_pedido(s, pedido_id, "entregado")
            nuevo = "entregado"
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text="📦 Listo, ya tienes todo. ¡Gracias por tu compra!")
            except Exception:
                pass
        elif todo_ok and not todo_digital:
            # v73 — AUTO-CONFIRMAR ENTREGA (pedidos con algo físico).
            # Doble candado: permiso del super admin (feat_autoconfirmar_
            # entrega) Y switch propio del dueño (auto_confirmar_entrega).
            # Solo reemplaza el paso de "Marcar entregado"; la aprobación del
            # pago que se acaba de hacer arriba SIEMPRE fue manual.
            with context.bot_data["Session"]() as s:
                auto_dueno = repo.auto_confirmar_entrega_activo(s)
            if auto_dueno and _permiso(
                    context, "feat_autoconfirmar_entrega", default=False):
                with context.bot_data["Session"]() as s:
                    repo.cambiar_estado_pedido(s, pedido_id, "entregado")
                nuevo = "entregado"
                try:
                    await context.bot.send_message(
                        chat_id=user_id,
                        text="📦 ¡Listo! Tu pedido fue confirmado. "
                             "¡Gracias por tu compra!")
                except Exception:
                    pass

    await q.edit_message_text(
        f"Pedido #{pedido_id} → {nuevo}."
        + ("\n\n✅ Ya se entregó/confirmó solo, no tienes que hacer nada más."
           if nuevo == "entregado" and accion == "aprobar" else ""),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_pedidos")]]))
    return PEDIDOS_LISTA


async def _entregar_digitales(context, pedido_id, user_id):
    """
    Tras aprobar el pago, entrega automáticamente los productos digitales del
    pedido. Cada producto puede ser un pack: varios archivos + un texto, todo
    junto. Si algo falla con un item, sigue con los demás.

    v60 — Devuelve (todo_digital, todo_ok):
      - todo_digital: TODOS los items del pedido son digitales entregables.
        Si hay aunque sea uno físico, es False (eso hay que despacharlo a mano).
      - todo_ok: todas las entregas salieron bien.
    Con los dos en True, el pedido se marca entregado solo.
    """
    with context.bot_data["Session"]() as s:
        pedido = repo.get_pedido(s, pedido_id)
        if not pedido:
            return (False, False)
        items = pedido.items_json or []
        entregas = []
        todo_digital = bool(items)
        for it in items:
            prod_id = it.get("producto_id")
            prod = repo.get_producto(s, prod_id) if prod_id else None
            datos = repo.datos_entrega(prod, s) if prod else None
            if datos:
                entregas.append((prod.nombre, datos))
            else:
                # producto físico, enlace, o digital sin contenido cargado:
                # no se entrega solo. El dueño tiene que hacer algo.
                todo_digital = False

    todo_ok = True
    for nombre, datos in entregas:
        ok = await _entregar_uno(context.bot, user_id, nombre, datos)
        if not ok:
            todo_ok = False
    return (todo_digital, todo_ok)


async def _entregar_uno(bot, user_id, nombre, datos):
    """
    Entrega un producto digital (pack): todos sus archivos y su texto.
    v60 — Devuelve True si salió bien, False si falló (para no marcar como
    entregado un pedido que en realidad nunca le llegó al cliente).
    """
    try:
        archivos = datos.get("archivos", [])
        texto = datos.get("texto")
        desc = datos.get("descripcion")      # v66
        # v66 — LA DESCRIPCIÓN QUE NUNCA SE VEÍA. El caption era solo el nombre
        # del producto: el dueño escribía una descripción y al cliente NO le
        # llegaba nunca. Ahora encabeza la entrega.
        if len(archivos) > 1:
            # pack: el aviso de apertura ya existía, le sumamos la descripción
            await bot.send_message(
                chat_id=user_id,
                text=f"📦 Aquí está tu «{nombre}» ({len(archivos)} archivos):"
                     + (f"\n\n{desc}" if desc else ""))
        elif desc:
            # archivo único: el caption de Telegram tiene tope (1024), así que si
            # la descripción es larga va en su propio mensaje, no truncada.
            await bot.send_message(chat_id=user_id,
                                   text=f"📥 {nombre}\n\n{desc}")
        for i, a in enumerate(archivos):
            cap = f"📥 {nombre}" if len(archivos) == 1 else f"{nombre} ({i+1}/{len(archivos)})"
            await _enviar_archivo(bot, user_id, a, cap)
        if texto:
            await bot.send_message(
                chat_id=user_id, text=f"📝 {nombre}:\n\n{texto}")
        return True
    except Exception:
        try:
            await bot.send_message(
                chat_id=user_id,
                text=(f"Tuvimos un problema entregando «{nombre}». "
                      "Escríbenos y lo solucionamos enseguida."))
        except Exception:
            pass
        return False


async def _enviar_archivo(bot, chat_id, datos, caption):
    """
    Reenvía un archivo digital usando el método correcto de Telegram según su
    tipo. Un file_id de foto NO se puede mandar con send_document (y viceversa),
    por eso guardamos y respetamos el tipo. Si el tipo viejo no está (productos
    cargados antes de este arreglo), intenta documento y cae a foto.

    Si 'proteger' está activo, se envía con protect_content=True: Telegram bloquea
    que el cliente reenvíe o guarde el archivo (no bloquea capturas de pantalla,
    eso Telegram no lo permite a los bots).

    v60 — MARCA DE AGUA: si 'marca_agua' está activo y el archivo es una IMAGEN,
    se descarga, se le estampa el código del comprador (chat_id en base36) y se
    envía la copia marcada. Si el material aparece filtrado, ese código dice
    exactamente quién lo compró. Si algo falla, se manda el original: nunca se
    deja al cliente sin su compra por culpa del estampado.
    """
    tipo = datos.get("archivo_tipo") or "documento"
    file_id = datos["file_id"]
    proteger = bool(datos.get("proteger"))

    if (datos.get("marca_agua")
            and marca_agua.es_imagen(tipo, datos.get("nombre"))
            and marca_agua.disponible()):
        try:
            f = await bot.get_file(file_id)
            original = bytes(await f.download_as_bytearray())
            marcada = marca_agua.estampar(
                original, marca_agua.texto_marca(chat_id),
                intensidad=datos.get("marca_agua_intensidad") or "media")
            if marcada and marcada != original:
                await bot.send_photo(
                    chat_id=chat_id, photo=marcada, caption=caption,
                    protect_content=proteger)
                return
        except Exception as e:
            log.warning(f"marca de agua: se entrega sin estampar ({e})")

    if tipo == "foto":
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=caption,
                             protect_content=proteger)
    elif tipo == "video":
        await bot.send_video(chat_id=chat_id, video=file_id, caption=caption,
                             protect_content=proteger)
    elif tipo == "audio":
        await bot.send_audio(chat_id=chat_id, audio=file_id, caption=caption,
                             protect_content=proteger)
    else:
        try:
            await bot.send_document(chat_id=chat_id, document=file_id, caption=caption,
                                    protect_content=proteger)
        except Exception:
            # respaldo para file_id viejos sin tipo: probar como foto
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=caption,
                                 protect_content=proteger)


# ---------- ESTADISTICAS ----------

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        st = repo.estadisticas(s)
        m = repo.metricas_negocio(s, dias=7)

    # v60 — Lo primero que se ve es si está creciendo o cayendo. Antes solo
    # había totales históricos, que no dicen NADA sobre cómo va la cosa.
    if m["variacion"] is None:
        tendencia = "_(primera semana: todavía no hay con qué comparar)_"
    elif m["variacion"] > 0:
        tendencia = f"📈 *+{m['variacion']}%* vs. la semana pasada"
    elif m["variacion"] < 0:
        tendencia = f"📉 *{m['variacion']}%* vs. la semana pasada"
    else:
        tendencia = "➡️ igual que la semana pasada"

    lineas = [
        "📊 *Cómo va el negocio*", "",
        "*Últimos 7 días*",
        f"💰 Vendiste: {fmt_clp(m['ingresos'], _pais(context))}",
        tendencia,
        f"🛒 Pedidos: {m['pedidos']}",
        f"⭐ Suscriptores nuevos: {m['subs_nuevas']}",
        f"👋 Se te fueron: {m['bajas']}",
    ]
    neto = m["subs_nuevas"] - m["bajas"]
    if m["subs_nuevas"] or m["bajas"]:
        lineas.append(
            f"{'🟢' if neto > 0 else '🔴' if neto < 0 else '⚪'} "
            f"Neto: {'+' if neto > 0 else ''}{neto} suscriptor(es)")
    if m["top"]:
        lineas.append("")
        lineas.append("*Lo que más se vendió esta semana*")
        for nombre, n in m["top"]:
            lineas.append(f"  🏆 {nombre}: {n}")

    lineas += [
        "", "*Totales (desde siempre)*",
        f"👥 Clientes: {st['total_usuarios']}",
        f"🛒 Pedidos: {st['total_pedidos']}",
        f"💰 Ingresos: {fmt_clp(st['ingresos'], _pais(context))}",
        f"⭐ Suscripciones activas ahora: {m['subs_activas']}",
        f"⏳ Esperando que apruebes: {st['subs_pendientes']}",
    ]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 Ver clientes", callback_data="a_clientes")],
        [InlineKeyboardButton("👀 Todos los que entran", callback_data="a_todos")],
        [InlineKeyboardButton("📜 Historial de aprobaciones", callback_data="a_historial")],
        [InlineKeyboardButton("📤 Exportar Excel (pedidos+clientes)", callback_data="a_export")],
        [InlineKeyboardButton("🧹 Resetear datos", callback_data="a_reset")],
        [InlineKeyboardButton("← Volver", callback_data="a_menu")],
    ])
    await q.edit_message_text("\n".join(lineas), parse_mode="Markdown",
                              reply_markup=kb)
    return MENU


# ---------- RESET DE DATOS (fin de pruebas) ----------

async def reset_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Submenú de reset: opciones parciales + reset total. Todo con confirmación."""
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        st = repo.estadisticas(s)
        n_chats = repo.contar_mensajes_totales(s)
    txt = (
        "🧹 *Resetear datos*\n\n"
        "Úsalo cuando termines las pruebas y quieras empezar de 0.\n"
        "Cada opción pide confirmación. *Es irreversible.*\n\n"
        f"Ahora tienes: {st['total_pedidos']} pedidos, "
        f"{st['subs_activas'] + st['subs_pendientes']} suscripciones, "
        f"{n_chats} mensajes de chat.\n\n"
        "*Reset parcial* (elige qué borrar, deja tu catálogo intacto):"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🧾 Borrar pedidos y ventas", callback_data="rst:pedidos")],
        [InlineKeyboardButton("💬 Borrar chats guardados", callback_data="rst:chats")],
        [InlineKeyboardButton("🎫 Borrar suscripciones", callback_data="rst:subs")],
        [InlineKeyboardButton("⚠️ RESET TOTAL (borra todo)", callback_data="rst:total")],
        [InlineKeyboardButton("← Volver", callback_data="a_stats")],
    ])
    await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    return MENU


# textos de cada tipo de reset: qué borra y qué conserva
_RESET_INFO = {
    "pedidos": {
        "titulo": "🧾 Borrar pedidos y ventas",
        "borra": "todos los pedidos y el historial de ventas (las estadísticas de "
                 "ventas quedan en 0)",
        "conserva": "tu catálogo, suscripciones, clientes y chats",
    },
    "chats": {
        "titulo": "💬 Borrar chats guardados",
        "borra": "todas las conversaciones guardadas del chat con IA",
        "conserva": "todo lo demás (catálogo, ventas, suscripciones)",
    },
    "subs": {
        "titulo": "🎫 Borrar suscripciones",
        "borra": "todas las suscripciones de clientes y sus códigos de acceso",
        "conserva": "los planes (catálogo), pedidos y chats",
    },
    "total": {
        "titulo": "⚠️ RESET TOTAL",
        "borra": "TODO: pedidos, ventas, suscripciones, chats, clientes Y el "
                 "catálogo completo (categorías, productos, packs, archivos, "
                 "planes, botones)",
        "conserva": "solo la configuración base (textos de bienvenida, datos de "
                    "pago, API key). El negocio queda como recién creado",
    },
}


async def reset_confirmar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Paso 1: muestra qué hace y pide confirmación explícita."""
    q = update.callback_query
    await q.answer()
    tipo = q.data.split(":")[1]
    info = _RESET_INFO.get(tipo)
    if not info:
        return MENU
    context.user_data["reset_tipo"] = tipo
    aviso_extra = ""
    if tipo == "total":
        aviso_extra = ("\n\n🚨 *Esto deja tu tienda vacía.* Tendrás que volver a "
                       "cargar categorías, productos y planes desde cero.")
    txt = (
        f"*{info['titulo']}*\n\n"
        f"❌ Se borrará: {info['borra']}.\n\n"
        f"✅ Se conserva: {info['conserva']}.\n\n"
        f"Esto *no se puede deshacer*.{aviso_extra}\n\n"
        "¿Confirmas?"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Sí, borrar", callback_data=f"rstok:{tipo}")],
        [InlineKeyboardButton("❌ Cancelar", callback_data="a_reset")],
    ])
    await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    return MENU


async def reset_ejecutar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Paso 2: ejecuta el borrado tras la confirmación."""
    q = update.callback_query
    await q.answer()
    tipo = q.data.split(":")[1]
    # verificación de coherencia: el tipo confirmado debe coincidir
    if context.user_data.get("reset_tipo") != tipo:
        await q.edit_message_text(
            "La confirmación no coincide. Por seguridad no se borró nada.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_reset")]]))
        return MENU

    with context.bot_data["Session"]() as s:
        if tipo == "pedidos":
            n = repo.reset_pedidos(s)
            resumen = f"Se borraron {n} pedido(s). Ventas en 0."
        elif tipo == "chats":
            n = repo.reset_chats(s)
            resumen = f"Se borraron {n} mensaje(s) de chat."
        elif tipo == "subs":
            n = repo.reset_suscripciones(s)
            resumen = f"Se borraron {n} suscripción(es) y sus códigos."
        elif tipo == "total":
            r = repo.reset_total(s)
            resumen = (f"Reset total hecho.\n"
                       f"Borrados: {r['pedidos']} pedidos, {r['suscripciones']} "
                       f"suscripciones, {r['chats']} chats, {r['clientes']} "
                       f"clientes y todo el catálogo.")
        else:
            resumen = "Acción desconocida."
    context.user_data.pop("reset_tipo", None)
    await q.edit_message_text(
        f"✅ {resumen}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a estadísticas", callback_data="a_stats")]]))
    return MENU


async def clientes_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        clientes = repo.listar_clientes(s)
    if not clientes:
        await q.edit_message_text(
            "👥 Todavía no tienes clientes con compras confirmadas.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_stats")]]))
        return MENU
    filas = []
    for c in clientes:
        etiqueta = f"{c['nombre']} · {fmt_clp(c['total'], _pais(context))} ({c['n_pedidos']})"
        filas.append([InlineKeyboardButton(
            etiqueta[:60], callback_data=f"acli:{c['user_id']}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_stats")])
    await q.edit_message_text(
        "👥 *Tus clientes* (por total gastado)\n"
        "Toca uno para ver su ficha:",
        parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(filas))
    return MENU


# cuántas personas por página en la lista "todos los que entran"
TODOS_POR_PAGINA = 20


def _armar_lista_clientes(s, context, offset):
    """
    Construye (cuerpo, teclado) de la lista 👀 de clientes, respetando el filtro
    de búsqueda activo (context.user_data['busqueda_clientes']). Se comparte entre
    la vista por callback y la respuesta a la búsqueda por texto.

    Texto plano a propósito (sin Markdown): los nombres vienen de Telegram y
    pueden traer *, _, [ que romperían el formato.
    """
    admin_id = context.bot_data.get("admin_id")
    busqueda = (context.user_data.get("busqueda_clientes") or "").strip()
    if busqueda:
        items, total = repo.buscar_usuarios(
            s, busqueda, limite=TODOS_POR_PAGINA, offset=offset, excluir_id=admin_id)
    else:
        items, total = repo.listar_todos_los_usuarios(
            s, limite=TODOS_POR_PAGINA, offset=offset, excluir_id=admin_id)

    # cada persona es un BOTÓN (🛒 compró / 👀 solo mira · nombre · @usuario) que
    # abre su ficha, donde está el detalle y lo que miró. Más recientes primero.
    filas = []
    for it in items:
        user = f" (@{it['username']})" if it["username"] else ""
        marca = "🛒" if it["compro"] else "👀"
        etiqueta = f"{marca} {it['nombre']}{user}"
        filas.append([InlineKeyboardButton(
            etiqueta[:60], callback_data=f"acli:{it['user_id']}")])

    nav = []
    if offset > 0:
        nav.append(InlineKeyboardButton(
            "◀ Anteriores", callback_data=f"atodos:{max(0, offset - TODOS_POR_PAGINA)}"))
    if offset + TODOS_POR_PAGINA < total:
        nav.append(InlineKeyboardButton(
            "Siguientes ▶", callback_data=f"atodos:{offset + TODOS_POR_PAGINA}"))
    if nav:
        filas.append(nav)
    # buscador: activar, o quitar el filtro si ya hay uno
    if busqueda:
        filas.append([InlineKeyboardButton(
            f"❌ Quitar filtro «{busqueda}»", callback_data="busca_cli_off")])
    else:
        filas.append([InlineKeyboardButton(
            "🔍 Buscar cliente", callback_data="busca_cli")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_stats")])

    if total == 0:
        if busqueda:
            cuerpo = (f"🔍 Nadie coincide con «{busqueda}».\n"
                      "Probá con otra parte del nombre, el @usuario o el UID.")
        else:
            cuerpo = "👀 Todavía no ha entrado nadie al bot."
    else:
        desde, hasta = offset + 1, min(offset + TODOS_POR_PAGINA, total)
        encabezado = (f"🔍 Resultados de «{busqueda}» ({total})" if busqueda
                      else f"👀 Todos los que entraron ({total})")
        cuerpo = (f"{encabezado}\n"
                  f"🛒 compró · 👀 solo mira — toca a alguien para ver qué miró.\n"
                  f"Mostrando {desde}–{hasta} de {total}.")
    return cuerpo, InlineKeyboardMarkup(filas)


async def todos_usuarios_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    👀 Lista TODOS los que interactúan con el bot (no solo compradores).

    Callbacks: 'a_todos' (primera página, arranca SIN filtro) o
    'atodos:<offset>' (paginación, conserva el filtro de búsqueda activo).
    """
    q = update.callback_query
    await q.answer()
    offset = 0
    if q.data.startswith("atodos:"):
        try:
            offset = max(0, int(q.data.split(":")[1]))
        except (ValueError, IndexError):
            offset = 0
    else:
        # entrada fresca desde el menú (a_todos): limpiar cualquier filtro previo
        context.user_data.pop("busqueda_clientes", None)
    with context.bot_data["Session"]() as s:
        cuerpo, kb = _armar_lista_clientes(s, context, offset)
    await q.edit_message_text(cuerpo, reply_markup=kb)
    return MENU


async def clientes_buscar_pedir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🔍 Pide el texto a buscar (nombre/apellido/@usuario/UID)."""
    q = update.callback_query
    await q.answer()
    await q.edit_message_text(
        "🔍 Escríbeme parte del nombre, apellido, @usuario o UID del cliente.\n\n"
        "Ej: «alv» encuentra a Alvaro y a los Alvarez.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Cancelar", callback_data="a_todos")]]))
    return BUSCAR_CLIENTE


async def clientes_buscar_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el texto de búsqueda y muestra los resultados filtrados."""
    context.user_data["busqueda_clientes"] = (update.message.text or "").strip()
    with context.bot_data["Session"]() as s:
        cuerpo, kb = _armar_lista_clientes(s, context, 0)
    await update.message.reply_text(cuerpo, reply_markup=kb)
    return MENU


async def clientes_buscar_limpiar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """❌ Quita el filtro y vuelve a la lista completa."""
    q = update.callback_query
    await q.answer()
    context.user_data.pop("busqueda_clientes", None)
    with context.bot_data["Session"]() as s:
        cuerpo, kb = _armar_lista_clientes(s, context, 0)
    await q.edit_message_text(cuerpo, reply_markup=kb)
    return MENU


async def cliente_ficha(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        f = repo.ficha_cliente(s, user_id)
        u = f["usuario"]
        nombre = (u.nombre if u else None) or "(sin nombre)"
        username = f"@{u.username}" if u and u.username else "sin @usuario"
        entro = ""
        if u and u.created_at:
            entro = repo.utc_a_local(u.created_at, repo.offset_zona(s)).strftime("%d/%m/%Y")
        # v88 — resumen de qué contenido miró (para los botones de drill-down)
        resumen = repo.resumen_vistas_usuario(s, user_id)
        n_chat = repo.contar_mensajes_chat(s, user_id)
        lineas = [f"👤 {nombre} ({username})"]
        if entro:
            lineas.append(f"📅 Entró: {entro}")
        lineas.append("")
        lineas.append(f"🛒 Últimos pedidos ({len(f['pedidos'])}):")
        for p in f["pedidos"][:5]:
            lineas.append(f"  • #{p.id} · {fmt_clp(p.precio_total, _pais(context))} · {p.estado}")
        if not f["pedidos"]:
            lineas.append("  (ninguno)")
        lineas.append("")
        lineas.append(f"⭐ Suscripciones ({len(f['suscripciones'])}):")
        for sub in f["suscripciones"][:5]:
            lineas.append(f"  • #{sub.id} · {sub.estado}")
        if not f["suscripciones"]:
            lineas.append("  (ninguna)")
        lineas.append("")
        lineas.append("👁️ Contenido que miró:")
        if not resumen:
            lineas.append("  (todavía no ha abierto ningún producto)")

    # botones de contenido: uno por tipo con conteo > 0. Al tocarlos, salen los
    # nombres (handler vistas_por_tipo). Texto plano: los nombres se muestran allá.
    filas = []
    for tipo in repo.ORDEN_TIPOS_CONTENIDO:
        n = resumen.get(tipo, 0)
        if not n:
            continue
        emoji, sing, plur = repo.TIPO_CONTENIDO_LABEL.get(
            tipo, ("🔹", tipo, tipo))
        etiqueta = f"{emoji} {n} {sing if n == 1 else plur}"
        filas.append([InlineKeyboardButton(
            etiqueta, callback_data=f"vio:{user_id}:{tipo}")])
    # ver/descargar y borrar el historial de chat IA de este cliente.
    if n_chat:
        filas.append([InlineKeyboardButton(
            f"💬 Ver/descargar chat ({n_chat})",
            callback_data=f"chatver:{user_id}")])
        filas.append([InlineKeyboardButton(
            f"🧹 Borrar historial de chat ({n_chat})",
            callback_data=f"chatdel:{user_id}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_stats")])
    await q.edit_message_text(
        "\n".join(lineas),
        reply_markup=InlineKeyboardMarkup(filas))
    return MENU


async def cliente_chat_borrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """pide confirmar antes de borrar el historial de chat de un cliente."""
    q = update.callback_query
    await q.answer()
    user_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        n = repo.contar_mensajes_chat(s, user_id)
    await q.edit_message_text(
        f"🧹 ¿Borrar los {n} mensajes del historial de chat de este cliente?\n\n"
        "Esto NO se puede deshacer. El próximo chat arrancará limpio, sin memoria "
        "de lo hablado antes.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑️ Sí, borrar todo",
                                  callback_data=f"chatdelok:{user_id}")],
            [InlineKeyboardButton("← No, volver",
                                  callback_data=f"acli:{user_id}")],
        ]))
    return MENU


async def cliente_chat_borrar_ok(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """confirmado: borra el historial de chat del cliente."""
    q = update.callback_query
    await q.answer()
    user_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        n = repo.borrar_historial_chat(s, user_id)
    await q.edit_message_text(
        f"✅ Listo, se borraron {n} mensajes. El chat de este cliente arranca "
        "de cero.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a la ficha",
                                 callback_data=f"acli:{user_id}")]]))
    return MENU


async def cliente_chat_ver(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Arma la conversación COMPLETA de un cliente con la IA y se la manda al dueño
    como archivo .txt para leerla o descargarla (no la ventana acotada del
    prompt: todo el historial guardado, cronológico).
    """
    q = update.callback_query
    await q.answer()
    user_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        msgs = repo.historial_chat_completo(s, user_id)
        off = repo.offset_zona(s)
        f = repo.ficha_cliente(s, user_id)
        u = f["usuario"]
    nombre = (u.nombre if u else None) or f"cliente {user_id}"
    volver = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver a la ficha",
                             callback_data=f"acli:{user_id}")]])
    if not msgs:
        await q.edit_message_text(
            "Este cliente todavía no tiene mensajes de chat guardados.",
            reply_markup=volver)
        return MENU
    lineas = [f"Chat con {nombre} (id {user_id})",
              f"Total: {len(msgs)} mensajes",
              "=" * 40, ""]
    for m in msgs:
        ts = ""
        if m["created_at"]:
            ts = repo.utc_a_local(m["created_at"], off).strftime("%d/%m/%Y %H:%M")
        quien = nombre if m["rol"] == "user" else "IA"
        lineas.append(f"[{ts}] {quien}:")
        lineas.append(m["contenido"] or "")
        lineas.append("")
    import io
    from telegram import InputFile
    buf = io.BytesIO("\n".join(lineas).encode("utf-8"))
    try:
        await context.bot.send_document(
            chat_id=q.message.chat_id,
            document=InputFile(buf, filename=f"chat_{user_id}.txt"),
            caption=f"💬 Conversación de {nombre} ({len(msgs)} mensajes).")
    except Exception:
        await q.edit_message_text(
            "No pude generar el archivo del chat. Intenta de nuevo.",
            reply_markup=volver)
        return MENU
    await q.edit_message_text(
        f"📄 Te mandé la conversación de {nombre} como archivo .txt para "
        "leerla o descargarla.", reply_markup=volver)
    return MENU


async def vistas_por_tipo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v88 — callback 'vio:<user_id>:<tipo>': muestra los NOMBRES de los productos
    de ese tipo que miró la persona. Texto plano: los nombres vienen del catálogo
    y pueden traer *, _, [ que romperían el Markdown.
    """
    q = update.callback_query
    await q.answer()
    partes = q.data.split(":")
    user_id, tipo = int(partes[1]), partes[2]
    with context.bot_data["Session"]() as s:
        items = repo.vistas_usuario_por_tipo(s, user_id, tipo)
        u = s.get(models.Usuario, user_id)
        quien = (u.nombre if u else None) or "esta persona"
    emoji, sing, plur = repo.TIPO_CONTENIDO_LABEL.get(tipo, ("🔹", tipo, tipo))
    titulo = plur if len(items) != 1 else sing
    lineas = [f"{emoji} {titulo.capitalize()} que miró {quien} ({len(items)}):", ""]
    for it in items:
        extra = f"  (×{it['veces']})" if it["veces"] and it["veces"] > 1 else ""
        lineas.append(f"• {it['nombre']}{extra}")
    if not items:
        lineas.append("(nada por aquí)")
    await q.edit_message_text(
        "\n".join(lineas),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a la ficha",
                                 callback_data=f"acli:{user_id}")]]))
    return MENU


async def historial_aprobaciones(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        subs = repo.historial_suscripciones(s)
        lineas = ["📜 *Historial de suscripciones*", ""]
        if not subs:
            lineas.append("Todavía no hay suscripciones resueltas.")
        for sub in subs:
            plan = repo.get_plan(s, sub.plan_id) if sub.plan_id else None
            pn = plan.nombre if plan else "?"
            icono = {"activa": "✅", "rechazada": "❌", "vencida": "⌛"}.get(sub.estado, "•")
            linea = f"{icono} #{sub.id} · {pn} · {sub.estado}"
            if sub.estado == "rechazada" and sub.motivo_rechazo:
                linea += f" ({sub.motivo_rechazo})"
            lineas.append(linea)
    await q.edit_message_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_stats")]]))
    return MENU


# ---------- AJUSTES ----------

async def toggle_proteccion_default(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v65 — que todo lo que se suba nazca protegido, sin tener que acordarse de
    candadear cada archivo. Antes cada subida nacía libre: con un pack de 30
    fotos, candadearlas una por una no lo hace nadie -> quedaban abiertas.
    """
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        nuevo = not repo.proteccion_por_defecto(s)
        repo.set_proteccion_por_defecto(s, nuevo)
    await q.answer(
        "🔒 Listo: todo lo que subas de ahora en más nace protegido.\n\n"
        "(Lo que YA subiste no cambia. Para eso usa 🔓 Proteger TODO dentro de "
        "cada producto.)" if nuevo
        else "🔓 Las subidas nuevas quedarán libres.",
        show_alert=True)
    return await config_menu(update, context)


async def config_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v59 — Ajustes reordenados.

    Antes: 10 botones sueltos, 4 de ellos de IA con nombres crípticos ("API key
    IA — Chat de pago"). Ahora: lo que se toca al empezar arriba, la IA metida
    en su propio cajón, y el gate de edad diciendo en qué está SIN abrirlo.
    """
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        edad_on = repo.gate_edad_activo(s)
        prot_def = repo.proteccion_por_defecto(s)     # v65
        auto_entrega_on = repo.auto_confirmar_entrega_activo(s)
        _tzlbl_cfg = repo.etiqueta_zona(s)            # v75
    permiso_auto_entrega = _permiso(context, "feat_autoconfirmar_entrega")
    _pp = _pais(context)
    _dpais = moneda.info(_pp)
    kb_filas = [
        # v74 — el país define la moneda de TODOS los precios. Editable acá
        # porque siempre hay alguien que lo elige mal en el onboarding.
        [InlineKeyboardButton(
            f"🌎 País y moneda: {_dpais['emoji']} {_dpais['nombre']} "
            f"({_dpais['moneda']})",
            callback_data="a_pais")],
        # v75 — la hora en que el dueño escribe/lee lo programado
        [InlineKeyboardButton(f"🕐 Zona horaria: {_tzlbl_cfg}",
                              callback_data="a_zona")],
        # lo que sí o sí hay que configurar para vender
        [InlineKeyboardButton("💳 Cómo te pagan (transferencia, MP, Flow…)",
                              callback_data="a_metodos")],
        [InlineKeyboardButton("👋 Texto de bienvenida",
                              callback_data="cfg:texto_bienvenida")],
        [InlineKeyboardButton("⌨️ Botones que ve el cliente",
                              callback_data="a_botones")],
        # la puerta de edad: se ve el estado sin tener que entrar
        [InlineKeyboardButton(
            f"🔞 Pedir confirmación de edad (18+) {_estado(edad_on)}",
            callback_data="a_edadgate")],
        # cajón de la IA (antes eran 4 botones sueltos)
        [InlineKeyboardButton("🤖 Inteligencia artificial",
                              callback_data="a_ia")],
        # v65 — que TODO lo que se suba nazca protegido, sin tener que acordarse
        [InlineKeyboardButton(
            "🔒 Subidas nuevas: PROTEGIDAS por defecto"
            if prot_def
            else "🔓 Subidas nuevas: libres por defecto",
            callback_data="a_prot_default")],
    ]
    # v73 — solo aparece si el super admin dio el permiso a este negocio
    if permiso_auto_entrega:
        kb_filas.append([InlineKeyboardButton(
            f"📦 Auto-confirmar entrega física {_estado(auto_entrega_on)}",
            callback_data="a_auto_entrega")])
    kb_filas += [
        # lo raro/avanzado, al fondo
        [InlineKeyboardButton("📝 Instrucciones de pago (texto simple)",
                              callback_data="cfg:instrucciones_pago")],
        [InlineKeyboardButton("💬 Aviso de que un humano puede leer el chat",
                              callback_data="cfg:aviso_intervencion_chat")],
        [InlineKeyboardButton("🏷️ Prefijo de los códigos de acceso",
                              callback_data="a_prefijo")],
        [InlineKeyboardButton("← Volver", callback_data="a_menu")],
    ]
    kb = InlineKeyboardMarkup(kb_filas)
    await q.edit_message_text(
        "⚙️ *Ajustes*\n\nLo de arriba es lo que necesitas para empezar a "
        "vender. Lo de abajo es opcional.",
        parse_mode="Markdown", reply_markup=kb)
    return MENU


async def ia_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v59 — Cajón de la IA. Antes eran 4 botones sueltos en Ajustes con nombres
    que no significaban nada para alguien sin experiencia.

    Se explica en una línea qué son las DOS IA (una atiende clientes en privado,
    la otra publica/responde en el canal) y se muestra si están configuradas.
    """
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        key_chat = bool(repo.get_config(s, "ia_api_key"))
        key_canal = bool(repo.get_config(s, "ia_api_key_canal"))
        mod_chat = repo.get_config(s, "ia_modelo_default") or "por defecto"
        mod_canal = repo.get_config(s, "ia_modelo_canal") or "por defecto"

    def _lista(v):
        return "✅ configurada" if v else "⚪ sin configurar"

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🔑 Clave — atiende clientes ({_lista(key_chat)})",
                              callback_data="cfg:ia_api_key")],
        [InlineKeyboardButton(f"🤖 Modelo — atiende clientes ({mod_chat})",
                              callback_data="cfg:ia_modelo_default")],
        [InlineKeyboardButton(f"🔑 Clave — canal/grupo ({_lista(key_canal)})",
                              callback_data="cfg:ia_api_key_canal")],
        [InlineKeyboardButton(f"🤖 Modelo — canal/grupo ({mod_canal})",
                              callback_data="a_modelos")],
        [InlineKeyboardButton("← Volver", callback_data="a_config")],
    ])
    await q.edit_message_text(
        "🤖 *Inteligencia artificial*\n\n"
        "Son *dos* ayudantes distintos y se configuran por separado:\n\n"
        "• *Atiende clientes* — conversa con el cliente en el chat privado "
        "(solo si le vendiste un plan que lo incluye).\n"
        "• *Canal/grupo* — publica y responde en tu canal o grupo.\n\n"
        "Si no pones la clave, el bot funciona igual: simplemente no usa IA.\n\n"
        "_La clave se guarda tapada y el mensaje donde la pegas se borra solo._",
        parse_mode="Markdown", reply_markup=kb)
    return MENU


async def intervenciones_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lista las conversaciones tomadas por un humano ahora mismo."""
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        uids = repo.conversaciones_intervenidas(s)
        filas = []
        for uid in uids:
            u = s.get(repo.Usuario, uid)
            nombre = (u.nombre if u else None) or str(uid)
            filas.append([InlineKeyboardButton(
                f"🙋 {nombre} (id {uid}) — devolver a IA",
                callback_data=f"ivadm:soltar:{uid}")])
    txt = ("💬 *Conversaciones activas (tomadas por un humano)*\n\n"
           "Cuando un cliente escribe en el chat, te llega su mensaje con el "
           "botón «🙋 Tomar». Al tomarla, tus mensajes le llegan a él y la IA "
           "no responde. Aquí ves las que tienes tomadas ahora.\n\n")
    if not filas:
        txt += "No tienes ninguna conversación tomada en este momento."
    filas.append([InlineKeyboardButton("← Menú admin", callback_data="a_menu")])
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return MENU


async def intervencion_soltar_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Suelta una conversación desde el panel (callback ivadm:soltar:<uid>)."""
    q = update.callback_query
    await q.answer()
    uid = int(q.data.split(":")[2])
    with context.bot_data["Session"]() as s:
        repo.soltar_conversacion(s, uid)
    return await intervenciones_lista(update, context)


async def edadgate_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Enciende/apaga la puerta de mayoría de edad del negocio (ON por defecto).

    v59: usa repo.gate_edad_activo (misma fuente de verdad que el middleware y
    que el control de ingreso a los grupos), y avisa CLARO qué implica apagarlo.
    """
    q = update.callback_query
    with context.bot_data["Session"]() as s:
        prendido = repo.gate_edad_activo(s)
    nuevo = "off" if prendido else "on"
    if nuevo == "on" and (r := await _bloqueado_por_plataforma(
            update, context, "feat_verificacion_edad",
            "Verificación de edad")) is not None:
        return r
    with context.bot_data["Session"]() as s:
        repo.set_config(s, "verificacion_edad", nuevo)
    if nuevo == "on":
        aviso = ("🔞 ENCENDIDA.\n\nA cada cliente se le pide UNA vez que "
                 "confirme ser mayor de 18 antes de usar el bot. También se le "
                 "pide antes de dejarlo entrar a un grupo de pago.")
    else:
        aviso = ("⚠️ APAGADA.\n\nYa NO se le pedirá a nadie confirmar su edad, "
                 "ni para usar el bot ni para entrar a tus grupos de pago.\n\n"
                 "Si vendes contenido para adultos, déjala ENCENDIDA.")
    await q.answer(aviso, show_alert=True)
    return await config_menu(update, context)


async def auto_entrega_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v73 — Switch del DUEÑO para auto-confirmar entrega en pedidos físicos.
    Doble candado: si el super admin no le dio el permiso a este negocio
    (feat_autoconfirmar_entrega), el botón ni aparece en el menú — pero por si
    acaso llega el callback igual (mensaje viejo, doble tap), se revalida acá.

    Solo afecta el paso de "📦 Marcar entregado". La aprobación del pago
    (revisar el comprobante) SIEMPRE es manual, esto no la toca.
    """
    q = update.callback_query
    if (r := await _bloqueado_por_plataforma(
            update, context, "feat_autoconfirmar_entrega",
            "Auto-confirmar entrega física")) is not None:
        return r
    with context.bot_data["Session"]() as s:
        prendido = repo.auto_confirmar_entrega_activo(s)
        nuevo = "off" if prendido else "on"
        repo.set_config(s, "auto_confirmar_entrega", nuevo)
    if nuevo == "on":
        aviso = ("📦 ENCENDIDO.\n\nDe ahora en más, apenas apruebes el pago de "
                 "un pedido con producto físico, el bot lo marca 'entregado' "
                 "solo. Tú sigues gestionando el envío por tu cuenta; el bot "
                 "ya no te va a pedir que toques 'Marcar entregado' a mano.")
    else:
        aviso = ("📦 APAGADO.\n\nVuelves a tener que tocar 'Marcar entregado' "
                 "a mano en cada pedido físico.")
    await q.answer(aviso, show_alert=True)
    return await config_menu(update, context)


# ---------- MÉTODOS DE PAGO (tabla MetodoPago) ----------
# El dueño configura desde aquí las formas de pago que ofrece. El cliente elige
# una en el checkout. Para MP y Flow se guían con instrucciones de dónde sacar
# el link/credencial; las credenciales se guardan enmascaradas (secreto propio
# del dueño, mismo trato que la API key de IA).

# Guías por tipo: qué pegar y de dónde sacarlo (sin tocar código).
_GUIA_METODO = {
    "transferencia": (
        "🏦 *Transferencia bancaria*\n\n"
        "Pega los datos de tu cuenta para que el cliente transfiera:\n"
        "banco, tipo de cuenta, número, nombre y RUT del titular, y tu correo."
    ),
    "mercadopago": (
        "💙 *Mercado Pago*\n\n"
        "Pega tu *link de pago* de Mercado Pago.\n"
        "Cómo obtenerlo: entra a tu cuenta de Mercado Pago → *Cobrar* → "
        "*Link de pago* → crea uno y copia la URL (queda tipo `https://mpago.la/...`).\n\n"
        "El cliente tocará ese link, pagará, y te enviará el comprobante."
    ),
    "flow": (
        "🌊 *Flow*\n\n"
        "Pega tu *link de pago* de Flow.\n"
        "Cómo obtenerlo: entra a tu panel de Flow → *Cobros* / *Link de pago* → "
        "genera uno y copia la URL.\n\n"
        "El cliente tocará ese link, pagará, y te enviará el comprobante."
    ),
    "otro": (
        "💳 *Otro método*\n\n"
        "Pega las instrucciones o el link que quieras mostrar al cliente."
    ),
}


def _kb_metodos(metodos):
    filas = []
    for m in metodos:
        etiqueta = repo.TIPOS_METODO_PAGO.get(m.tipo, "💳")
        estado = "🟢" if m.activo else "⚪"
        filas.append([InlineKeyboardButton(
            f"{estado} {m.nombre}", callback_data=f"mp:ver:{m.id}")])
    filas.append([InlineKeyboardButton("➕ Agregar método", callback_data="mp:nuevo")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_config")])
    return InlineKeyboardMarkup(filas)


async def metodos_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        metodos = repo.listar_metodos_pago(s)
    txt = ("💳 *Métodos de pago*\n\n"
           "Estas son las formas de pago que verá tu cliente al comprar.\n"
           "🟢 activo · ⚪ inactivo\n\n")
    if not metodos:
        txt += "Aún no tienes ninguno. Toca *Agregar método* para empezar."
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=_kb_metodos(metodos))
    return MP_LISTA


async def metodo_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏦 Transferencia", callback_data="mptipo:transferencia")],
        [InlineKeyboardButton("💙 Mercado Pago", callback_data="mptipo:mercadopago")],
        [InlineKeyboardButton("🌊 Flow", callback_data="mptipo:flow")],
        [InlineKeyboardButton("💳 Otro", callback_data="mptipo:otro")],
        [InlineKeyboardButton("← Volver", callback_data="a_metodos")],
    ])
    await q.edit_message_text("¿Qué tipo de método quieres agregar?",
                              reply_markup=kb)
    return MP_LISTA


async def metodo_tipo_elegido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    tipo = q.data.split(":")[1]
    # crear el método vacío con nombre por defecto según el tipo
    nombre_def = repo.TIPOS_METODO_PAGO.get(tipo, "Método").split(" ", 1)[-1]
    with context.bot_data["Session"]() as s:
        m = repo.crear_metodo_pago(s, nombre_def, tipo, datos=None)
        mid = m.id
    context.user_data["mp_id"] = mid
    context.user_data["mp_campo"] = "datos"
    guia = _GUIA_METODO.get(tipo, _GUIA_METODO["otro"])
    await q.edit_message_text(
        f"{guia}\n\nEscribe ahora el texto/link:",
        parse_mode="Markdown")
    return MP_INPUT


async def metodo_ver(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    mid = int(q.data.split(":")[2])
    context.user_data["mp_id"] = mid
    with context.bot_data["Session"]() as s:
        m = repo.get_metodo_pago(s, mid)
        if not m:
            return await metodos_menu(update, context)
        cred_estado = repo.enmascarar_secreto(m.credenciales)
        datos_preview = (m.datos or "(vacío)")[:120]
        tipo_label = repo.TIPOS_METODO_PAGO.get(m.tipo, m.tipo)
    estado = "🟢 activo" if m.activo else "⚪ inactivo"
    # solo MP/Flow ofrecen el campo de credenciales de API (cobro automático)
    filas = [
        [InlineKeyboardButton("✏️ Editar nombre", callback_data="mpedit:nombre")],
        [InlineKeyboardButton("✏️ Editar datos/link", callback_data="mpedit:datos")],
    ]
    if m.tipo in ("mercadopago", "flow"):
        filas.append([InlineKeyboardButton(
            "🔑 Credenciales de API (cobro automático)", callback_data="mpedit:credenciales")])
    filas += [
        [InlineKeyboardButton(
            "⚪ Desactivar" if m.activo else "🟢 Activar", callback_data="mp:toggle")],
        [InlineKeyboardButton("🗑️ Borrar", callback_data="mp:borrar")],
        [InlineKeyboardButton("← Volver", callback_data="a_metodos")],
    ]
    txt = (f"💳 *{m.nombre}*\n"
           f"Tipo: {tipo_label}\n"
           f"Estado: {estado}\n\n"
           f"Datos/link:\n{datos_preview}\n")
    if m.tipo in ("mercadopago", "flow"):
        txt += (f"\n🔑 Credenciales API: `{cred_estado}`\n"
                "_(para cobro automático — Fase futura con servidor propio)_")
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return MP_EDITAR


async def metodo_editar_campo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":")[1]
    context.user_data["mp_campo"] = campo
    mid = context.user_data.get("mp_id")
    with context.bot_data["Session"]() as s:
        m = repo.get_metodo_pago(s, mid)
    if not m:
        return await metodos_menu(update, context)
    if campo == "credenciales":
        await q.edit_message_text(
            "🔑 *Credenciales de API*\n\n"
            "Pega tu *access token* de tu cuenta de "
            f"{'Mercado Pago' if m.tipo == 'mercadopago' else 'Flow'}.\n\n"
            "Lo obtienes en el panel de tu proveedor de pago, en la sección de "
            "credenciales/API de *tu propia cuenta de comercio*.\n\n"
            "🔒 Por seguridad borraré tu mensaje apenas lo guarde, para que no "
            "quede visible en el chat. Se mostrará siempre enmascarado.\n\n"
            "⚠️ El cobro automático necesita un servidor propio (VPS) para "
            "confirmar los pagos; por ahora se guarda para cuando lo tengas.",
            parse_mode="Markdown")
    elif campo == "nombre":
        await q.edit_message_text(f"Nombre actual: {m.nombre}\n\nEscribe el nuevo nombre:")
    else:  # datos
        guia = _GUIA_METODO.get(m.tipo, _GUIA_METODO["otro"])
        await q.edit_message_text(f"{guia}\n\nEscribe el nuevo texto/link:",
                                  parse_mode="Markdown")
    return MP_INPUT


async def metodo_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text
    mid = context.user_data.get("mp_id")
    campo = context.user_data.get("mp_campo", "datos")
    if not mid:
        await update.message.reply_text("Sesión perdida, vuelve a /admin.")
        return ConversationHandler.END
    # las credenciales son secreto: borrar el mensaje del chat al guardar
    if campo == "credenciales":
        with context.bot_data["Session"]() as s:
            repo.editar_metodo_pago(s, mid, credenciales=txt.strip())
        try:
            await update.message.delete()
        except Exception:
            pass
        with context.bot_data["Session"]() as s:
            m = repo.get_metodo_pago(s, mid)
            enmascarado = repo.enmascarar_secreto(m.credenciales)
        await update.message.reply_text(
            f"🔑 Credencial guardada de forma segura: `{enmascarado}`\n"
            "🔒 Borré tu mensaje para que no quedara visible.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data=f"mp:ver:{mid}")]]))
        return MP_EDITAR
    # nombre o datos (texto normal)
    campos = {campo: txt.strip()}
    with context.bot_data["Session"]() as s:
        repo.editar_metodo_pago(s, mid, **campos)
    await update.message.reply_text(
        "✅ Guardado.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data=f"mp:ver:{mid}")]]))
    return MP_EDITAR


async def metodo_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    mid = context.user_data.get("mp_id")
    with context.bot_data["Session"]() as s:
        repo.toggle_metodo_pago(s, mid)
    return await metodo_ver(update, context)


async def metodo_borrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    mid = context.user_data.get("mp_id")
    with context.bot_data["Session"]() as s:
        repo.borrar_metodo_pago(s, mid)
    return await metodos_menu(update, context)


# ---------- ADMINISTRAR CANAL / GRUPO (tablas Canal, MensajeProgramado) ----------
# El bot publica en un canal/grupo donde es admin. Modo programado (cola con
# hora), IA (genera y publica en ventana horaria) o híbrido. Para publicar, el
# dueño primero agrega el bot como administrador del canal y luego lo vincula.

_DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]


def _kb_canales(canales):
    filas = []
    for c in canales:
        estado = "🟢" if c.activo else "⚪"
        nombre = c.nombre or c.chat_id
        filas.append([InlineKeyboardButton(
            f"{estado} {nombre}", callback_data=f"cn:ver:{c.id}")])
    filas.append([InlineKeyboardButton("➕ Vincular canal/grupo", callback_data="cn:nuevo")])
    filas.append([InlineKeyboardButton("← Volver a Mi comunidad", callback_data="a_comunidad")])
    return InlineKeyboardMarkup(filas)


async def canales_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        canales = repo.listar_canales(s)
    txt = ("📢 *Administrar canal/grupo*\n\n"
           "Aquí conectas canales o grupos donde el bot publica contenido "
           "(programado, con IA o híbrido).\n"
           "🟢 activo · ⚪ inactivo\n\n")
    if not canales:
        txt += ("Aún no vinculas ninguno.\n\n"
                "1️⃣ Agrega este bot como *administrador* de tu canal/grupo.\n"
                "2️⃣ Toca *Vincular canal/grupo* aquí.")
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=_kb_canales(canales))
    return CANAL_LISTA


async def canal_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["cn_paso"] = "chat_id"
    await q.edit_message_text(
        "📢 *Vincular canal/grupo*\n\n"
        "Primero asegúrate de que este bot sea *administrador* del canal/grupo.\n\n"
        "Ahora envíame el *ID del canal* (empieza con `-100...`) o *reenvía aquí "
        "cualquier mensaje* de ese canal y lo detecto solo.\n\n"
        "💡 Si no sabes el ID: reenvía un mensaje del canal a @userinfobot y te lo dice.",
        parse_mode="Markdown")
    return CANAL_INPUT


async def canal_ver(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cid = int(q.data.split(":")[2])
    context.user_data["cn_id"] = cid
    with context.bot_data["Session"]() as s:
        c = repo.get_canal(s, cid)
        if not c:
            return await canales_menu(update, context)
        n_cola = len(repo.listar_mensajes_programados(s, cid))
        tipo_lbl = repo.TIPOS_CANAL.get(c.tipo, c.tipo)
        modo_lbl = repo.MODOS_CANAL.get(c.modo, c.modo)
        nombre = c.nombre or c.chat_id
        modo = c.modo
        prompt_preview = (c.ia_prompt or "(sin prompt)")[:80]
        ini, fin = c.ia_hora_inicio, c.ia_hora_fin
        activo = c.activo
        zona = repo.zona_negocio(s)   # v85 — la ventana es hora local, no UTC
    filas = [
        [InlineKeyboardButton("✏️ Nombre", callback_data="cnedit:nombre")],
        [InlineKeyboardButton(f"🔀 Tipo: {tipo_lbl}", callback_data="cn:tipo")],
        [InlineKeyboardButton(f"⚙️ Modo: {modo_lbl}", callback_data="cn:modo")],
    ]
    # v84 — el botón de IA va SIEMPRE. Antes solo se dibujaba si el modo ya era
    # "ia"/"hibrido", pero el modo NACE en "programado": el dueño entraba, no veía
    # ni el prompt ni la ventana, y no tenía forma de deducir que primero había
    # que cambiar el modo. Los ajustes existían y eran INALCANZABLES.
    filas.append([InlineKeyboardButton(
        "🤖 Inteligencia artificial" + ("" if modo in ("ia", "hibrido")
                                        else "  (apagada)"),
        callback_data="cn:ia")])
    if modo in ("programado", "hibrido"):
        filas.append([InlineKeyboardButton("📤 Enviar ahora", callback_data="cn:msgahora")])
        filas.append([InlineKeyboardButton("🗓️ Mensajes programados", callback_data="cn:cola")])
    filas.append([InlineKeyboardButton("🔘 Botones bajo mis posts",
                                       callback_data="cn:botones")])
    filas.append([InlineKeyboardButton("📊 Estadísticas de miembros", callback_data="cn:stats")])
    filas.append([InlineKeyboardButton("🛡️ Vigilancia (antispam)", callback_data="cn:vig")])
    filas += [
        [InlineKeyboardButton("⚪ Desactivar" if activo else "🟢 Activar", callback_data="cn:toggle")],
        [InlineKeyboardButton("🗑️ Borrar", callback_data="cn:borrar")],
        [InlineKeyboardButton("← Volver", callback_data="a_canales")],
    ]
    txt = (f"📢 *{nombre}*\n"
           f"Tipo: {tipo_lbl}\n"
           f"Modo: {modo_lbl}\n"
           f"Estado: {'🟢 activo' if activo else '⚪ inactivo'}\n")
    if modo in ("ia", "hibrido"):
        txt += f"\n🤖 Prompt: {prompt_preview}\n🕐 Ventana IA: {ini:02d}:00–{fin:02d}:00 (hora de {zona})\n"
    if modo in ("programado", "hibrido"):
        txt += f"\n🗓️ Mensajes en cola: {n_cola}\n"
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return CANAL_EDITAR


def _si_no(v):
    return "🟢 SÍ" if v else "⚪ NO"


def _estado(v, prendido="ENCENDIDO", apagado="APAGADO"):
    """
    v59 — El texto entre paréntesis que va DESPUÉS del botón, para que el dueño
    sepa en qué está SIN tener que adivinar.

    Un botón que dice "🔴 Apagar vigilancia" es ambiguo: ¿está prendida y la
    apago, o está apagada? Con esto queda: "🔴 Apagar vigilancia (ahora:
    FUNCIONANDO)". La ACCIÓN va en el verbo, el ESTADO va en el paréntesis.
    """
    return f"(ahora: {prendido if v else apagado})"


def _btn_toggle(etiqueta, valor, cb, prendido="ENCENDIDO", apagado="APAGADO"):
    """
    Devuelve una FILA con un botón de prender/apagar que se explica solo.
    Ej: "🔗 Bloquear enlaces y publicidad (ahora: ENCENDIDO)"
    """
    return [InlineKeyboardButton(
        f"{etiqueta} {_estado(valor, prendido, apagado)}", callback_data=cb)]


def _vig_actual(context):
    """La config de vigilancia del canal que el dueño está editando (o None)."""
    cid = context.user_data.get("cn_id")
    if not cid:
        return None
    with context.bot_data["Session"]() as s:
        return repo.get_vigilancia(s, cid)


async def vig_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Panel de vigilancia de UN canal/grupo. Todo son interruptores: el dueño
    prende y apaga, sin configurar nada raro.
    """
    q = update.callback_query
    await q.answer()
    cid = context.user_data.get("cn_id")
    with context.bot_data["Session"]() as s:
        c = repo.get_canal(s, cid)
        if not c:
            return await canales_menu(update, context)
        v = repo.get_vigilancia(s, cid)
        nombre = c.nombre or c.chat_id
        activa, cerrado = v.activa, v.cerrado
        responder = bool(v.responder_en_grupo)
        solo_com = bool(getattr(v, "solo_comentarios", False))
        avisar_entrar = bool(getattr(v, "avisar_al_entrar", False))   # v76
        aviso_seg = v.aviso_segundos if v.aviso_segundos is not None else 20
        enlaces, reenvios = v.bloquear_enlaces, v.bloquear_reenvios
        palabras = repo.parsear_palabras(v.palabras_prohibidas)
        flood_n, flood_s = v.antiflood_mensajes, v.antiflood_segundos
        accion = v.accion or "advertir"
        tope = v.max_advertencias or 2
        resumen = repo.resumen_moderacion(s, cid, dias=7)
        stats_vig = repo.estadisticas_vigilancia(s, cid)
        canal_activo = bool(c.activo)

    accion_lbl = repo.ACCIONES_VIGILANCIA.get(accion, accion)
    flood_lbl = (f"{flood_n} mensajes en {flood_s}s" if flood_n else "apagado")
    pal_lbl = f"{len(palabras)} palabra(s)" if palabras else "ninguna"
    act_7d = " · ".join(f"{k}: {n}" for k, n in resumen.items()) or "sin acciones"

    aviso_inactivo = ("" if canal_activo else
                      "🚨 *ESTE GRUPO ESTÁ APAGADO EN EL PANEL.*\n"
                      "Mientras esté así, el bot NO cuida NADA acá, aunque "
                      "todo lo demás esté bien. Enciéndelo en el panel del "
                      "grupo (← Volver → 🟢 Encender).\n\n")
    txt = (
        f"🛡️ *Cuidar el grupo — {nombre}*\n\n"
        f"{aviso_inactivo}"
        f"El bot está: {'🟢 CUIDANDO EL GRUPO' if activa else '⚪ SIN HACER NADA'}\n\n"
        f"*Qué está bloqueando ahora:*\n"
        f"🔗 Enlaces y publicidad: {_si_no(enlaces)}\n"
        f"📨 Mensajes reenviados: {_si_no(reenvios)}\n"
        f"🚫 Palabras prohibidas: {pal_lbl}\n"
        f"💦 Anti-spam (muchos mensajes seguidos): {flood_lbl}\n\n"
        f"*Cómo está configurado:*\n"
        f"⚖️ Qué hace con el que infringe: {accion_lbl}\n"
        f"⚠️ Avisos antes de expulsar: {tope}\n"
        f"🔒 Grupo cerrado (no entra nadie): {_si_no(cerrado)}\n"
        f"💬 Solo comentarios: {_si_no(solo_com)}\n"
        f"🤖 El bot atiende aquí: {_si_no(responder)}\n\n"
        f"*Resultados:*\n"
        f"📊 Últimos 7 días: {act_7d}\n"
        f"🚫 Entradas denegadas: {stats_vig['denegados_total']}"
        f" — {stats_vig['denegados_unicos']} persona(s)\n\n"
        "_El bot nunca toca a los administradores ni borra tus propias "
        "publicaciones._\n\n"
        "💬 *Solo comentarios* = deja comentar tus publicaciones, pero borra "
        "todo mensaje suelto (el que no cuelga de un post tuyo). Es lo que "
        "quieres en el grupo de comentarios de un canal.\n\n"
        "⚠️ *No mezcles* 🔒 Grupo cerrado con 💬 Solo comentarios. En Telegram, "
        "comentar un post y ser miembro del grupo son LA MISMA cosa: si cierras "
        "el grupo, tus suscriptores tampoco podrán comentar.\n\n"
        "⚙️ Para que funcione, el bot debe ser *administrador* del grupo con "
        "permiso de *borrar mensajes* y *bloquear usuarios*, y tener el "
        "*modo privacidad apagado* en @BotFather."
    )
    filas = [
        # 1) EL INTERRUPTOR GRANDE. Lo primero que se ve, y dice en qué está.
        [InlineKeyboardButton(
            ("🔴 Apagar — dejar de cuidar el grupo (ahora: FUNCIONANDO)"
             if activa else
             "🟢 Encender — que el bot cuide el grupo (ahora: APAGADO)"),
            callback_data="vig:t:activa")],

        # 2) LO QUE BLOQUEA (lo que más se toca en el día a día)
        _btn_toggle("🔗 Bloquear enlaces y publicidad", enlaces,
                    "vig:t:bloquear_enlaces"),
        _btn_toggle("📨 Bloquear mensajes reenviados", reenvios,
                    "vig:t:bloquear_reenvios"),
        [InlineKeyboardButton(f"🚫 Palabras prohibidas ({pal_lbl})",
                              callback_data="vig:ask:palabras")],
        [InlineKeyboardButton(f"💦 Anti-spam ({flood_lbl})",
                              callback_data="vig:ask:flood")],

        # 3) CÓMO CASTIGA
        [InlineKeyboardButton(f"⚖️ Qué hace con el que infringe: {accion_lbl}",
                              callback_data="vig:accion")],
        [InlineKeyboardButton(f"⚠️ Avisos antes de expulsar: {tope}",
                              callback_data="vig:ask:avisos")],

        # 4) MODOS DEL GRUPO (se configuran una vez y no se tocan más)
        _btn_toggle("🔒 Grupo cerrado (no entra nadie)", cerrado,
                    "vig:t:cerrado", "SÍ", "NO"),
        _btn_toggle("💬 Solo comentarios", solo_com,
                    "vig:t:solo_comentarios", "SÍ", "NO"),
        # v76 — avisar apenas entra, sin esperar a que meta la pata
        _btn_toggle("👋 Avisar la regla al que entra", avisar_entrar,
                    "vig:t:avisar_al_entrar", "SÍ", "NO"),
        _btn_toggle("🤖 El bot atiende aquí", responder,
                    "vig:t:responder_en_grupo", "SÍ", "NO"),
        [InlineKeyboardButton("✏️ Editar el aviso que manda el bot",
                              callback_data="vig:ask:aviso")],
        [InlineKeyboardButton(
            f"⏱️ El aviso se borra solo (ahora: {aviso_seg}s)" if aviso_seg
            else "⏱️ El aviso se borra solo (ahora: NUNCA)",
            callback_data="vig:ask:avisoseg")],

        # 5) VER QUÉ PASÓ
        [InlineKeyboardButton("📊 ¿A cuántos frené?", callback_data="vig:stats")],
        [InlineKeyboardButton("📜 Ver qué hizo el bot", callback_data="vig:log")],
        [InlineKeyboardButton("🔍 No me funciona — revisar",
                              callback_data="vig:diag")],
        [InlineKeyboardButton("🕊️ Perdonar a todos (borrar los avisos)",
                              callback_data="vig:perdonar")],
        [InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{cid}")],
    ]
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return VIG_MENU


async def vig_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Toggles, submenús y acciones del panel de vigilancia."""
    q = update.callback_query
    await q.answer()
    partes = q.data.split(":")
    sub = partes[1]
    cid = context.user_data.get("cn_id")

    if sub == "t":            # toggle de un booleano
        campo = partes[2]
        with context.bot_data["Session"]() as s:
            repo.toggle_vigilancia(s, cid, campo)
            v = repo.get_vigilancia(s, cid)
            # SALVAGUARDA (v48): "Grupo cerrado" y "Solo comentarios" son
            # incompatibles. Cerrar el grupo expulsa a quien se una, y en
            # Telegram unirse al grupo es LO MISMO que poder comentar el canal:
            # con los dos encendidos, nadie podría comentar. Al encender uno,
            # se apaga el otro y se explica por qué.
            aviso = None
            if campo == "solo_comentarios" and v.solo_comentarios and v.cerrado:
                repo.set_vigilancia(s, cid, cerrado=False)
                aviso = ("💬 Solo comentarios ENCENDIDO.\n\n"
                         "Apagué 🔒 Grupo cerrado: con los dos activos, tus "
                         "suscriptores no podrían comentar tus publicaciones "
                         "(en Telegram, comentar = ser miembro del grupo).")
            elif campo == "cerrado" and v.cerrado and v.solo_comentarios:
                repo.set_vigilancia(s, cid, solo_comentarios=False)
                aviso = ("🔒 Grupo cerrado ENCENDIDO.\n\n"
                         "Apagué 💬 Solo comentarios. Ojo: con el grupo cerrado, "
                         "NADIE podrá comentar tus publicaciones del canal.")
            # v76 — avisar al entrar solo tiene sentido si el grupo ES de solo
            # comentarios: es esa regla la que se le avisa al que llega. Sin
            # ella, el bot saludaría a todos con una regla que no existe.
            elif (campo == "avisar_al_entrar" and v.avisar_al_entrar
                  and not v.solo_comentarios):
                repo.set_vigilancia(s, cid, solo_comentarios=True)
                aviso = ("👋 Aviso al entrar ENCENDIDO.\n\n"
                         "Encendí también 💬 Solo comentarios: el aviso le "
                         "explica justamente esa regla al que llega. Sin ella "
                         "no habría nada que avisar.")
            elif campo == "avisar_al_entrar" and v.avisar_al_entrar:
                aviso = ("👋 Listo. Apenas alguien entre al grupo, el bot le "
                         "explica la regla — sin esperar a que escriba algo "
                         "suelto y se lo tengan que borrar.\n\n"
                         "El aviso va EN EL GRUPO (no por privado: al que "
                         "recién llega, el bot no puede escribirle primero) y "
                         "se autoborra solo.")
        if aviso:
            await q.answer(aviso, show_alert=True)
        return await vig_menu(update, context)

    if sub == "perdonar":     # limpiar todos los strikes del grupo
        with context.bot_data["Session"]() as s:
            n = repo.limpiar_advertencias(s, cid)
        await q.answer(f"🕊️ Se borraron los avisos de {n} usuario(s).",
                       show_alert=True)
        return await vig_menu(update, context)

    if sub == "accion":       # elegir el castigo
        filas = [[InlineKeyboardButton(lbl, callback_data=f"vigset:{k}")]
                 for k, lbl in repo.ACCIONES_VIGILANCIA.items()]
        filas.append([InlineKeyboardButton("← Volver", callback_data="cn:vig")])
        await q.edit_message_text(
            "⚖️ *¿Qué hace el bot cuando alguien infringe?*\n\n"
            "Lo recomendado es *Borrar + advertir*: da una segunda oportunidad "
            "y expulsa al que insiste.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(filas))
        return VIG_MENU

    if sub == "stats":        # 📊 ¿a cuántos le he negado la entrada? (v47)
        with context.bot_data["Session"]() as s:
            c = repo.get_canal(s, cid)
            if not c:
                return await canales_menu(update, context)
            nombre = c.nombre or c.chat_id
            e = repo.estadisticas_vigilancia(s, cid)

        lineas = [f"📊 *Estadísticas de vigilancia — {nombre}*", ""]

        # lo que Alvaro preguntó: cuántas entradas se bloquearon
        total = e["denegados_total"]
        if total:
            lineas.append(f"🚫 *Entradas denegadas: {total}*")
            lineas.append(f"   • Personas distintas: {e['denegados_unicos']}")
            lineas.append(f"   • Últimos 7 días: {e['denegados_7d']}")
            lineas.append(f"   • Últimos 30 días: {e['denegados_30d']}")
            if e["primera"]:
                lineas.append(
                    f"   • Primera: {e['primera'].strftime('%d/%m/%Y %H:%M')} UTC")
            if e["ultima"]:
                lineas.append(
                    f"   • Última: {e['ultima'].strftime('%d/%m/%Y %H:%M')} UTC")
        else:
            lineas.append("🚫 *Entradas denegadas: 0*")
            lineas.append("   (nadie ha intentado entrar, o 'Grupo cerrado' "
                          "está en NO)")

        if e["top_insistentes"]:
            lineas.append("")
            lineas.append("🔁 *Los más porfiados:*")
            for quien, veces in e["top_insistentes"]:
                lineas.append(f"   • {quien} — {veces} intento(s)")

        if e["por_motivo"]:
            lineas.append("")
            lineas.append("📋 *Todo lo que ha frenado el bot (histórico):*")
            etiquetas = {
                "cerrado": "🔒 Intentos de entrar",
                "enlace": "🔗 Enlaces / publicidad",
                "reenvio": "📨 Reenvíos",
                "palabra": "🚫 Palabras prohibidas",
                "flood": "💦 Spam (muchos mensajes)",
            }
            for motivo, n in sorted(e["por_motivo"].items(),
                                    key=lambda x: -x[1]):
                lineas.append(f"   • {etiquetas.get(motivo, motivo)}: {n}")

        if e["por_accion"]:
            lineas.append("")
            acciones = " · ".join(f"{a}: {n}"
                                  for a, n in e["por_accion"].items())
            lineas.append(f"⚖️ Acciones: {acciones}")

        await q.edit_message_text(
            "\n".join(lineas)[:3900], parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📜 Ver el detalle", callback_data="vig:log")],
                [InlineKeyboardButton("← Volver", callback_data="cn:vig")],
            ]))
        return VIG_MENU

    if sub == "log":          # ver el registro de moderación
        with context.bot_data["Session"]() as s:
            logs = repo.listar_moderacion(s, cid, limite=20)
        lineas = ["📜 *Registro de moderación*", ""]
        if not logs:
            lineas.append("(el bot aún no ha tenido que actuar)")
        for l in logs:
            fecha = l.created_at.strftime("%d/%m %H:%M") if l.created_at else ""
            quien = l.nombre_usuario or l.user_id or "—"
            lineas.append(f"• [{fecha}] {l.accion} a {quien} ({l.motivo or '—'})")
        await q.edit_message_text(
            "\n".join(lineas)[:3900], parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="cn:vig")]]))
        return VIG_MENU

    if sub == "diag":         # autoexamen: ¿por qué no funciona?
        with context.bot_data["Session"]() as s:
            c = repo.get_canal(s, cid)
            if not c:
                return await canales_menu(update, context)
            nombre = c.nombre or c.chat_id
        # el bot se revisa a sí mismo contra Telegram
        d = await vigilancia.diagnosticar(context, c)
        problemas = vigilancia.interpretar_diagnostico(d)

        iconos = {"error": "❌", "aviso": "⚠️", "ok": "✅"}
        lineas = [f"🔍 *Diagnóstico — {nombre}*", ""]
        # hechos concretos primero
        def _sn(v):
            return "sí" if v is True else ("no" if v is False else "?")
        lineas.append(f"• ¿El bot ve el grupo?: {_sn(d['chat_encontrado'])}")
        lineas.append(f"• ¿Es administrador?: {_sn(d['es_admin'])}")
        lineas.append(f"• ¿Puede bloquear usuarios?: {_sn(d['puede_banear'])}")
        lineas.append(f"• ¿Puede borrar mensajes?: {_sn(d['puede_borrar'])}")
        lineas.append(f"• ID guardado: `{d['chat_id_guardado']}`")
        if d["chat_id_real"]:
            lineas.append(f"• ID real: `{d['chat_id_real']}`")
        lineas.append(f"• Vigilancia encendida: {_sn(d['vig_activa'])}")
        lineas.append(f"• Grupo cerrado: {_sn(d['vig_cerrado'])}")
        lineas.append("")
        lineas.append("*Resultado:*")
        for p in problemas:
            lineas.append(f"{iconos.get(p['nivel'], '•')} {p['texto']}")
        lineas.append("")
        lineas.append(
            "_Nota: el bot nunca expulsa a los administradores ni a ti. "
            "Si te estás probando con tu propia cuenta o con una cuenta admin, "
            "no pasará nada aunque todo esté bien configurado._")
        lineas.append(
            "_Recuerda además apagar el *modo privacidad* en @BotFather "
            "(/setprivacy → Disable) para que pueda leer y filtrar mensajes._")

        await q.edit_message_text(
            "\n".join(lineas)[:3900], parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="cn:vig")]]))
        return VIG_MENU

    if sub == "ask":          # pedir un valor por texto
        campo = partes[2]
        context.user_data["vig_campo"] = campo
        prompts = {
            "palabras": (
                "🚫 *Palabras prohibidas*\n\n"
                "Escríbelas separadas por comas. Si el mensaje de alguien "
                "contiene alguna, se aplica el castigo.\n\n"
                "Ej: `promo, gratis, inversión, casino`\n\n"
                "Escribe un punto (`.`) para dejar la lista vacía."),
            "flood": (
                "💦 *Anti-spam*\n\n"
                "Frena al que llena el grupo mandando muchos mensajes seguidos.\n\n"
                "¿Cuántos mensajes en cuántos segundos son demasiados?\n"
                "Escríbelo así: `5 10` (5 mensajes en 10 segundos).\n\n"
                "Escribe `0` para apagarlo."),
            "avisos": (
                "⚠️ *Avisos antes de expulsar*\n\n"
                "¿Cuántas advertencias aguanta alguien antes de que el bot lo "
                "saque? Escribe un número (ej: `2`)."),
            "aviso": (
                "✏️ *Aviso de 'solo comentarios'*\n\n"
                "Es lo que el bot responde cuando alguien escribe en el grupo "
                "sin estar comentando una publicación.\n\n"
                "Aviso actual:\n"
                f"_{repo.texto_aviso_solo_comentarios(_vig_actual(context))}_\n\n"
                "Escribe el texto nuevo, o un punto (`.`) para volver al "
                "aviso por defecto."),
            "avisoseg": (
                "⏱️ *¿Cuánto dura el aviso?*\n\n"
                "El bot borra su propio aviso después de N segundos, para no "
                "llenar el grupo de mensajes suyos.\n\n"
                "Escribe los segundos (ej: `20`).\n"
                "Escribe `0` si prefieres que el aviso se quede fijo."),
        }
        await q.edit_message_text(prompts.get(campo, "Escribe el valor:"),
                                  parse_mode="Markdown")
        return VIG_INPUT

    return VIG_MENU


async def vig_set_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Guarda el castigo elegido."""
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    cid = context.user_data.get("cn_id")
    if accion in repo.ACCIONES_VIGILANCIA:
        with context.bot_data["Session"]() as s:
            repo.set_vigilancia(s, cid, accion=accion)
    return await vig_menu(update, context)


async def vig_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el texto para palabras / anti-spam / avisos."""
    txt = (update.message.text or "").strip()
    campo = context.user_data.get("vig_campo")
    cid = context.user_data.get("cn_id")
    if not campo or not cid:
        await update.message.reply_text("Sesión perdida. Vuelve con /admin.")
        return MENU

    with context.bot_data["Session"]() as s:
        if campo == "aviso":
            if txt == ".":
                repo.set_vigilancia(s, cid, aviso_solo_comentarios=None)
                msg = ("✅ Aviso restaurado al texto por defecto:\n\n"
                       f"_{repo.AVISO_SOLO_COMENTARIOS}_")
            elif len(txt) > 500:
                await update.message.reply_text(
                    "Ese aviso es muy largo (máx. 500 caracteres). "
                    "Escríbelo más corto:")
                return VIG_INPUT
            else:
                repo.set_vigilancia(s, cid, aviso_solo_comentarios=txt)
                msg = f"✅ Aviso guardado:\n\n_{txt}_"

        elif campo == "avisoseg":
            if not txt.isdigit():
                await update.message.reply_text(
                    "Escribe un número de segundos (ej: `20`), o `0` para que "
                    "el aviso se quede fijo:", parse_mode="Markdown")
                return VIG_INPUT
            seg = int(txt)
            if seg > 3600:
                await update.message.reply_text(
                    "Máximo 3600 segundos (1 hora). Escribe menos:")
                return VIG_INPUT
            repo.set_vigilancia(s, cid, aviso_segundos=seg)
            msg = (f"✅ El aviso se borrará solo a los {seg} segundos."
                   if seg else "✅ El aviso quedará fijo (no se autoborra).")

        elif campo == "palabras":
            valor = "" if txt == "." else txt
            repo.set_vigilancia(s, cid, palabras_prohibidas=valor)
            n = len(repo.parsear_palabras(valor))
            msg = (f"✅ Lista guardada: {n} palabra(s)." if n
                   else "✅ Lista de palabras vaciada.")

        elif campo == "flood":
            partes = txt.replace(",", " ").split()
            if partes and partes[0] == "0":
                repo.set_vigilancia(s, cid, antiflood_mensajes=0)
                msg = "✅ Anti-spam apagado."
            elif len(partes) >= 2 and partes[0].isdigit() and partes[1].isdigit():
                n_msg, seg = int(partes[0]), int(partes[1])
                if n_msg < 2 or seg < 1:
                    await update.message.reply_text(
                        "Tiene que ser al menos 2 mensajes y 1 segundo. "
                        "Ej: `5 10`. Inténtalo de nuevo:", parse_mode="Markdown")
                    return VIG_INPUT
                repo.set_vigilancia(s, cid, antiflood_mensajes=n_msg,
                                    antiflood_segundos=seg)
                msg = f"✅ Anti-spam: {n_msg} mensajes en {seg} segundos."
            else:
                await update.message.reply_text(
                    "Formato no válido. Escribe dos números: `5 10` "
                    "(5 mensajes en 10 segundos), o `0` para apagarlo:",
                    parse_mode="Markdown")
                return VIG_INPUT

        elif campo == "avisos":
            if not txt.isdigit() or int(txt) < 1:
                await update.message.reply_text(
                    "Escribe un número mayor que 0 (ej: 2):")
                return VIG_INPUT
            repo.set_vigilancia(s, cid, max_advertencias=int(txt))
            msg = f"✅ Se expulsará tras {txt} aviso(s)."
        else:
            msg = "Nada que guardar."

    await update.message.reply_text(
        msg, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a vigilancia", callback_data="cn:vig")]]))
    return VIG_MENU


async def canal_tipo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Difusión (solo publicar)", callback_data="cntipo:difusion")],
        [InlineKeyboardButton("💬 Conversación (grupo con IA)", callback_data="cntipo:conversacion")],
        [InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{context.user_data.get('cn_id')}")],
    ])
    await q.edit_message_text(
        "¿Este canal/grupo es de *difusión* (el bot solo publica) o de "
        "*conversación* (grupo donde el bot puede responder)?\n\n"
        "⚠️ Para que el bot pueda leer y responder en un grupo, tienes que "
        "apagarle el *modo privacidad* en @BotFather "
        "(escríbele `/setprivacy` → elige tu bot → *Disable*).",
        parse_mode="Markdown", reply_markup=kb)
    return CANAL_EDITAR


async def canal_set_tipo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    tipo = q.data.split(":")[1]
    with context.bot_data["Session"]() as s:
        repo.editar_canal(s, context.user_data["cn_id"], tipo=tipo)
    return await canal_ver(update, context)


async def canal_modo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🗓️ Programado", callback_data="cnmodo:programado")],
        [InlineKeyboardButton("🤖 IA", callback_data="cnmodo:ia")],
        [InlineKeyboardButton("🔀 Híbrido", callback_data="cnmodo:hibrido")],
        [InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{context.user_data.get('cn_id')}")],
    ])
    await q.edit_message_text(
        "¿Cómo se administra este canal?\n\n"
        "🗓️ *Programado*: tú dejas los mensajes con día y hora.\n"
        "🤖 *IA*: la IA genera y publica sola, en la ventana horaria que definas.\n"
        "🔀 *Híbrido*: las dos cosas juntas.",
        parse_mode="Markdown", reply_markup=kb)
    return CANAL_EDITAR


async def canal_set_modo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    modo = q.data.split(":")[1]
    with context.bot_data["Session"]() as s:
        repo.editar_canal(s, context.user_data["cn_id"], modo=modo)
    return await canal_ver(update, context)


async def canal_editar_campo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":")[1]
    context.user_data["cn_campo"] = campo
    if campo == "nombre":
        await q.edit_message_text("Escribe el nombre para identificar este canal:")
    elif campo == "ia_prompt":
        await q.edit_message_text(
            "🤖 Escribe el *prompt* de la IA para este canal: qué tono, tema y tipo "
            "de contenido debe publicar.\n\n"
            "Ej: «Publica un dato curioso y motivador sobre tecnología, breve y con "
            "un emoji, en tono cercano.»", parse_mode="Markdown")
    elif campo == "ventana":
        await q.edit_message_text(
            "🕐 Escribe la ventana horaria en que la IA puede publicar, formato "
            "`HH-HH` (24h, *tu hora local*).\n\n"
            "Ej: `9-22` (de 9:00 a 22:00). Para toda la noche: `22-6`.",
            parse_mode="Markdown")
    return CANAL_INPUT


async def _probar_escritura_canal(bot, chat_id):
    """v85 — Prueba REAL de que el bot puede publicar en el canal/grupo.

    Manda un mensaje de prueba y lo borra enseguida. Así, si el bot todavía no
    es administrador (o no tiene permiso para publicar), el dueño se entera al
    toque al vincular, en vez de descubrirlo días después leyendo logs.

    Devuelve (ok: bool, motivo: str). motivo == "" cuando ok.
    """
    try:
        m = await bot.send_message(
            chat_id,
            "✅ Prueba de conexión de tu bot. Este mensaje se borra solo.")
    except Exception as e:
        return False, str(e)
    try:
        await bot.delete_message(chat_id, m.message_id)
    except Exception:
        pass  # borrar es secundario: lo que importa es que pudo ESCRIBIR
    return True, ""


async def canal_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.message.text or "").strip()
    paso = context.user_data.get("cn_paso")
    # paso 1: vincular por ID o por mensaje reenviado
    if paso == "chat_id":
        chat_id = None
        fwd = update.message.forward_origin
        if fwd is not None:
            chat = getattr(fwd, "chat", None)
            if chat is not None:
                chat_id = chat.id
        if chat_id is None:
            if txt.lstrip("-").isdigit():
                chat_id = txt
            else:
                await update.message.reply_text(
                    "No pude leer el ID. Envía el ID numérico (ej: -1001234567890) "
                    "o reenvía un mensaje del canal.")
                return CANAL_INPUT
        context.user_data.pop("cn_paso", None)
        # v85 — verificación real: probamos que el bot pueda publicar ANTES de
        # dar por bueno el vínculo. Normalizamos a int si es un ID numérico.
        chat_id_envio = (int(chat_id)
                         if str(chat_id).lstrip("-").isdigit() else chat_id)
        ok_escribe, motivo = await _probar_escritura_canal(
            context.bot, chat_id_envio)
        with context.bot_data["Session"]() as s:
            c = repo.crear_canal(s, chat_id, nombre=str(chat_id))
            cid = c.id
        context.user_data["cn_id"] = cid
        boton = InlineKeyboardMarkup([[
            InlineKeyboardButton("⚙️ Configurar", callback_data=f"cn:ver:{cid}")]])
        if ok_escribe:
            await update.message.reply_text(
                "✅ Canal vinculado y *probado*: el bot pudo publicar un mensaje "
                "de prueba (y lo borró). Ahora configúralo (tipo, modo, etc.).",
                parse_mode="Markdown", reply_markup=boton)
        else:
            # Sin parse_mode: el motivo técnico puede traer caracteres que
            # romperían el Markdown de Telegram.
            await update.message.reply_text(
                "⚠️ Vinculé el canal, pero el bot NO pudo publicar un mensaje "
                "de prueba.\n\n"
                f"Motivo: {motivo}\n\n"
                "Casi siempre es porque el bot todavía no es administrador del "
                "canal/grupo (o no tiene permiso para publicar). Agregalo como "
                "admin y volvé a intentar.",
                reply_markup=boton)
        return CANAL_EDITAR
    # edición de campos de texto
    campo = context.user_data.get("cn_campo")
    cid = context.user_data.get("cn_id")
    if not cid:
        await update.message.reply_text("Sesión perdida, vuelve a /admin.")
        return ConversationHandler.END
    if campo == "ventana":
        try:
            ini, fin = txt.replace(" ", "").split("-")
            ini, fin = int(ini), int(fin)
            assert 0 <= ini <= 23 and 0 <= fin <= 23
        except Exception:
            await update.message.reply_text(
                "Formato inválido. Usa HH-HH, ej: 9-22 (horas 0 a 23).")
            return CANAL_INPUT
        with context.bot_data["Session"]() as s:
            repo.editar_canal(s, cid, ia_hora_inicio=ini, ia_hora_fin=fin)
            zona = repo.zona_negocio(s)   # v85 — hora local del dueño, no UTC
        aviso = f"✅ Ventana IA: {ini:02d}:00–{fin:02d}:00 (hora de {zona})."
    else:
        with context.bot_data["Session"]() as s:
            repo.editar_canal(s, cid, **{campo: txt})
        aviso = "✅ Guardado."
    await update.message.reply_text(
        aviso, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{cid}")]]))
    return CANAL_EDITAR


async def canal_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        repo.toggle_canal(s, context.user_data["cn_id"])
    return await canal_ver(update, context)


async def canal_borrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        repo.borrar_canal(s, context.user_data["cn_id"])
    return await canales_menu(update, context)


# ---- cola de mensajes programados (vista por semana) ----

async def canal_cola(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cid = context.user_data.get("cn_id")
    with context.bot_data["Session"]() as s:
        msgs = repo.listar_mensajes_programados(s, cid)
        _off = repo.offset_zona(s)          # v75
        _tzlbl = repo.etiqueta_zona(s)
        # se guarda en UTC pero se MUESTRA en la hora del dueño: si no, él ve
        # "13:00" para un mensaje que va a salir a las 9 de su mañana.
        items = [(m.id, repo.utc_a_local(m.fecha_hora, _off), m.dia_semana,
                  m.media_tipo, (m.contenido or "")[:40]) for m in msgs]
    txt = f"🗓️ *Mensajes programados*\n🕐 Horas en {_md(_tzlbl)}\n\n"
    if not items:
        txt += "No hay mensajes en cola. Toca *Agregar mensaje*."
    else:
        # agrupar por día de la semana
        por_dia = {}
        for mid, fh, dia, mtipo, prev in items:
            por_dia.setdefault(dia if dia is not None else 0, []).append(
                (mid, fh, mtipo, prev))
        for dia in sorted(por_dia):
            txt += f"*{_DIAS[dia]}*\n"
            for mid, fh, mtipo, prev in por_dia[dia]:
                icono = {"foto": "🖼️", "video": "🎬"}.get(mtipo, "📝")
                hora = fh.strftime("%d/%m %H:%M")
                txt += f"  {icono} {hora} — {prev}\n"
            txt += "\n"
    filas = [
        [InlineKeyboardButton("➕ Agregar mensaje", callback_data="cn:msgadd")],
        [InlineKeyboardButton("📤 Enviar ahora", callback_data="cn:msgahora")],
    ]
    # botones para borrar cada mensaje
    for mid, fh, dia, mtipo, prev in items[:10]:
        filas.append([InlineKeyboardButton(
            f"🗑️ {fh.strftime('%d/%m %H:%M')}", callback_data=f"cn:msgdel:{mid}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{cid}")])
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return CANAL_EDITAR


async def canal_msg_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["cn_msg_paso"] = "fecha"
    # v75 — decirle explícitamente en qué reloj está escribiendo, y de paso
    # mostrarle la hora que el bot cree que es AHORA en su zona: si no
    # coincide con su reloj, sabe al toque que tiene mal la zona horaria.
    from datetime import datetime, timezone as _tz
    with context.bot_data["Session"]() as s:
        _off = repo.offset_zona(s)
        _tzlbl = repo.etiqueta_zona(s)
    _ahora_local = repo.utc_a_local(datetime.now(_tz.utc), _off)
    await q.edit_message_text(
        "🗓️ *Nuevo mensaje programado*\n\n"
        "Primero, ¿cuándo se publica? Escribe la fecha y hora en formato "
        "`DD/MM HH:MM`\n\n"
        "Ej: `25/12 09:30`\n\n"
        f"🕐 Escribe la hora de *tu* reloj — {_md(_tzlbl)}\n"
        f"Para el bot, ahora mismo son las *{_ahora_local.strftime('%H:%M')}*. "
        "Si no coincide con tu reloj, cambia la zona en Ajustes.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🕐 Cambiar zona horaria",
                                 callback_data="a_zona")]]))
    return CANAL_MSG_INPUT


async def canal_msg_ahora(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Envío INMEDIATO: publica en el canal al instante, sin pasar por la cola de
    programados. Reusa el mismo estado de captura (CANAL_MSG_INPUT), pero con el
    paso 'ahora', que salta la fecha y publica directo con el bot (a nombre del
    canal, igual que el runner). Contenido admitido: texto, foto o video, igual
    que el flujo programado, para ser consistente.
    """
    q = update.callback_query
    await q.answer()
    context.user_data["cn_msg_paso"] = "ahora"
    await q.edit_message_text(
        "📤 *Enviar ahora*\n\n"
        "Envíame el *contenido* que quieres publicar de inmediato: un texto, o "
        "una foto/video (con o sin descripción).\n\n"
        "Saldrá publicado a nombre del canal al toque.",
        parse_mode="Markdown")
    return CANAL_MSG_INPUT


def _extraer_contenido_canal(message):
    """
    Extrae (contenido, media_file_id, media_tipo) de un mensaje de Telegram,
    con las mismas reglas que usa el flujo programado. Centralizado para que el
    envío inmediato y el programado se comporten idéntico.
    """
    contenido = message.caption or message.text
    media_file_id, media_tipo = None, None
    if message.photo:
        media_file_id = message.photo[-1].file_id
        media_tipo = "foto"
    elif message.video:
        media_file_id = message.video.file_id
        media_tipo = "video"
    elif message.document and (message.document.mime_type or "").startswith("video"):
        media_file_id = message.document.file_id
        media_tipo = "video"
    return contenido, media_file_id, media_tipo


async def _publicar_en_canal(bot, chat_id, contenido, media_file_id, media_tipo,
                             reply_markup=None):
    """
    Publica un mensaje en el canal usando el MISMO método que el runner para los
    programados, así el envío inmediato y el diferido salen idénticos (a nombre
    del canal). Devuelve True si publicó, False si falló.

    v49: `reply_markup` lleva los botones del negocio pegados bajo la publicación
    (si el canal los tiene encendidos).
    """
    try:
        if media_tipo == "foto" and media_file_id:
            await bot.send_photo(chat_id=chat_id, photo=media_file_id,
                                 caption=contenido or None,
                                 reply_markup=reply_markup)
        elif media_tipo == "video" and media_file_id:
            await bot.send_video(chat_id=chat_id, video=media_file_id,
                                 caption=contenido or None,
                                 reply_markup=reply_markup)
        else:
            await bot.send_message(chat_id=chat_id, text=contenido or "",
                                   reply_markup=reply_markup)
        return True
    except Exception as e:
        log.warning(f"envío inmediato falló en canal {chat_id}: {e}")
        return False


async def _kb_canal_admin(context, canal_id):
    """Los botones inline que van bajo el post (v49). None si están apagados."""
    try:
        with context.bot_data["Session"]() as s:
            canal = repo.get_canal(s, canal_id)
            botones = repo.botones_del_canal(s, canal)
        if not botones:
            return None
        filas = repo.teclado_inline_canal(
            botones, getattr(context.bot, "username", None))
        if not filas:
            return None
        return InlineKeyboardMarkup([
            [InlineKeyboardButton(t, url=u) for t, u in fila] for fila in filas])
    except Exception as e:
        log.warning(f"no se pudo armar el teclado del canal {canal_id}: {e}")
        return None


async def canal_msg_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from datetime import datetime, timezone
    paso = context.user_data.get("cn_msg_paso")
    cid = context.user_data.get("cn_id")
    # paso especial: envío INMEDIATO (sin fecha)
    if paso == "ahora":
        contenido, media_file_id, media_tipo = _extraer_contenido_canal(update.message)
        if not contenido and not media_file_id:
            await update.message.reply_text(
                "Envía un texto, o una foto/video. Intenta de nuevo.")
            return CANAL_MSG_INPUT
        with context.bot_data["Session"]() as s:
            canal = repo.get_canal(s, cid)
            chat_id = canal.chat_id if canal else None
        context.user_data.pop("cn_msg_paso", None)
        if not chat_id:
            await update.message.reply_text(
                "No encontré el canal vinculado. Vuelve a 📢 Administrar canal.")
            return CANAL_EDITAR
        kb_post = await _kb_canal_admin(context, cid)   # v49: botones bajo el post
        ok = await _publicar_en_canal(
            context.bot, chat_id, contenido, media_file_id, media_tipo,
            reply_markup=kb_post)
        if ok:
            await update.message.reply_text(
                "✅ Publicado en el canal.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🗓️ Ver cola", callback_data="cn:cola")]]))
            return CANAL_EDITAR
        await update.message.reply_text(
            "⚠️ No se pudo publicar. Revisa que el bot siga siendo administrador "
            "del canal y vuelve a intentar.")
        return CANAL_EDITAR
    # paso 1: fecha/hora
    if paso == "fecha":
        txt = (update.message.text or "").strip()
        # v75 — el dueño escribe la hora de SU reloj, no en UTC. Antes esto
        # interpretaba lo que escribía como UTC directo: en Chile (UTC-4),
        # programar "09:30" hacía que el mensaje saliera a las 05:30 de la
        # mañana. Ahora se convierte con la zona horaria del negocio.
        with context.bot_data["Session"]() as s:
            offset = repo.offset_zona(s)
            etiqueta_tz = repo.etiqueta_zona(s)
        try:
            fecha_str, hora_str = txt.split()
            dia, mes = map(int, fecha_str.split("/"))
            hh, mm = map(int, hora_str.split(":"))
            ahora = datetime.now(timezone.utc)
            # armamos la fecha tal cual la escribió (hora local, sin tz)...
            local = datetime(ahora.year, mes, dia, hh, mm)
            # ...y recién ahí la pasamos a UTC para guardarla
            fh = repo.local_a_utc(local, offset)
            if fh < ahora:  # si ya pasó este año, asume el próximo
                fh = repo.local_a_utc(local.replace(year=ahora.year + 1), offset)
        except Exception:
            await update.message.reply_text(
                "Formato inválido. Usa DD/MM HH:MM, ej: 25/12 09:30")
            return CANAL_MSG_INPUT
        context.user_data["cn_msg_fecha"] = fh.isoformat()
        context.user_data["cn_msg_paso"] = "contenido"
        await update.message.reply_text(
            "Ahora envía el *contenido*: un texto, o una foto/video "
            "(con o sin descripción).", parse_mode="Markdown")
        return CANAL_MSG_INPUT
    # paso 2: contenido (texto, foto o video)
    if paso == "contenido":
        fecha_iso = context.user_data.get("cn_msg_fecha")
        if not fecha_iso:
            # se perdió la fecha (ej: mandó un sticker en el paso anterior)
            context.user_data.pop("cn_msg_paso", None)
            await update.message.reply_text(
                "Se perdió la fecha del mensaje. Vuelve a 🗓️ Agregar mensaje.")
            return CANAL_EDITAR
        contenido = update.message.caption or update.message.text
        media_file_id, media_tipo = None, None
        if update.message.photo:
            media_file_id = update.message.photo[-1].file_id
            media_tipo = "foto"
        elif update.message.video:
            media_file_id = update.message.video.file_id
            media_tipo = "video"
        elif update.message.document and (update.message.document.mime_type or "").startswith("video"):
            media_file_id = update.message.document.file_id
            media_tipo = "video"
        if not contenido and not media_file_id:
            await update.message.reply_text(
                "Envía un texto, o una foto/video. Intenta de nuevo.")
            return CANAL_MSG_INPUT
        fh = datetime.fromisoformat(fecha_iso)
        context.user_data.pop("cn_msg_fecha", None)
        with context.bot_data["Session"]() as s:
            repo.crear_mensaje_programado(
                s, cid, fh, contenido=contenido,
                media_file_id=media_file_id, media_tipo=media_tipo)
        context.user_data.pop("cn_msg_paso", None)
        # v75 — se confirma en la hora del DUEÑO (antes decía "UTC" y él tenía
        # que hacer la resta mental para saber si estaba bien)
        with context.bot_data["Session"]() as s:
            _off = repo.offset_zona(s)
            _tzlbl = repo.etiqueta_zona(s)
        _local = repo.utc_a_local(fh, _off)
        await update.message.reply_text(
            f"✅ Programado para {_local.strftime('%d/%m %H:%M')}\n"
            f"🕐 Tu hora: {_tzlbl}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🗓️ Ver cola", callback_data="cn:cola")]]))
        return CANAL_EDITAR
    return CANAL_EDITAR


async def canal_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Muestra las métricas de crecimiento del canal/grupo en tres ventanas
    (24h, semana, mes) + total. Según el tipo:
      - grupo (conversacion): altas y bajas reales, contadas por evento.
      - canal (difusion): variación NETA de suscriptores (Telegram no da el
        desglose alta/baja de canales).
    """
    q = update.callback_query
    await q.answer()
    cid = context.user_data.get("cn_id")
    with context.bot_data["Session"]() as s:
        c = repo.get_canal(s, cid)
        if not c:
            return await canales_menu(update, context)
        nombre = c.nombre or c.chat_id
        es_grupo = (c.tipo == "conversacion")
        if es_grupo:
            m = repo.metricas_grupo(s, cid)
        else:
            m = repo.metricas_canal(s, cid)

    if es_grupo:
        def _linea(d):
            return (f"  📥 Entraron: {d['altas']}   📤 Salieron: {d['bajas']}   "
                    f"⚖️ Neto: {d['neto']:+d}")
        txt = (f"📊 *Estadísticas — {nombre}* (grupo)\n\n"
               f"*Últimas 24 h*\n{_linea(m['dia'])}\n\n"
               f"*Última semana*\n{_linea(m['semana'])}\n\n"
               f"*Último mes*\n{_linea(m['mes'])}\n\n"
               f"*Histórico total*\n{_linea(m['total'])}")
    else:
        actual = m["actual"]
        cab = (f"👥 Suscriptores actuales: *{actual}*\n\n" if actual is not None
               else "_Aún no hay conteo de suscriptores. Se registra "
                    "automáticamente cada pocas horas._\n\n")
        txt = (f"📊 *Estadísticas — {nombre}* (canal)\n\n" + cab +
               "Variación neta de suscriptores:\n"
               f"  • Últimas 24 h: {m['dia']:+d}\n"
               f"  • Última semana: {m['semana']:+d}\n"
               f"  • Último mes: {m['mes']:+d}\n"
               f"  • Histórico: {m['total']:+d}\n\n"
               "_En canales, Telegram no informa quién entra o sale, así que se "
               "muestra solo el crecimiento neto (no el desglose)._")

    filas = [[InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{cid}")]]
    await q.edit_message_text(txt, parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return CANAL_EDITAR


async def canal_msg_del(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    mid = int(q.data.split(":")[2])
    with context.bot_data["Session"]() as s:
        repo.borrar_mensaje_programado(s, mid)
    return await canal_cola(update, context)

# Etiqueta legible de cada acción.
_ACCION_LABEL = {
    "abrir_menu": "🏠 Abrir menú principal",
    "ver_carrito": "🛒 Ver carrito",
    "mi_pedido": "📋 Mi pedido",
    "asesor": "💬 Hablar con asesor",
    "suscripciones": "⭐ Ver suscripciones",
    "abrir_categoria": "📁 Abrir una categoría",
    "abrir_url": "🔗 Abrir un enlace",
}


def _validar_url(texto):
    """
    Valida y normaliza una URL para botón inline de Telegram.
    Devuelve (url_ok, mensaje_error). Si url_ok es None, hay error.

    Telegram acepta en botones inline: http(s):// y tg://
    wa.me se normaliza a https://wa.me/...
    """
    u = (texto or "").strip()
    if not u:
        return None, "El enlace está vacío."
    # normalizaciones amables
    if u.lower().startswith("wa.me/") or u.lower().startswith("www.wa.me/"):
        u = "https://" + u.lstrip("/")
    if u.lower().startswith(("https://", "http://", "tg://")):
        return u, None
    return None, (
        "Ese enlace no va a funcionar en un botón de Telegram.\n\n"
        "Usa uno de estos formatos:\n"
        "• Web:  https://tupagina.cl\n"
        "• Instagram:  https://instagram.com/abby.nova.of\n"
        "• WhatsApp:  https://wa.me/56912345678\n"
        "• Telegram:  tg://resolve?domain=usuario\n\n"
        "Recuerda incluir https:// al inicio."
    )


async def botones_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lista los botones que el cliente ve en la barra. 0..N, totalmente libres."""
    q = update.callback_query
    await q.answer()
    filas = []
    with context.bot_data["Session"]() as s:
        botones = repo.listar_botones(s, solo_activos=False)
        for b in botones:
            marca = "" if b.activo else " ⛔"
            filas.append([InlineKeyboardButton(
                f"{b.texto}{marca}", callback_data=f"btn:{b.id}")])
    filas.append([InlineKeyboardButton("➕ Crear botón", callback_data="btn_nuevo")])
    filas.append([InlineKeyboardButton("← Volver a Ajustes", callback_data="a_config")])
    txt = ("⌨️ Botones de la barra del cliente.\n"
           "Puedes crear los que quieras, o ninguno (la barra queda vacía).\n"
           "Toca uno para editarlo:")
    await q.edit_message_text(txt, reply_markup=InlineKeyboardMarkup(filas))
    return BTN_LISTA


async def boton_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["nuevo_boton"] = {}
    context.user_data["btn_input_target"] = "nuevo_texto"
    await q.edit_message_text(
        "Escribe el texto del botón (con emoji si quieres). Ej: 📁 Agendas")
    return BTN_INPUT


async def boton_editar(update: Update, context: ContextTypes.DEFAULT_TYPE,
                       boton_id: int | None = None):
    """v80 — `boton_id` explícito (ver la nota de `prod_editar`: `q.data` es
    de solo lectura en PTB 21.6, asignarlo tira AttributeError)."""
    q = update.callback_query
    await q.answer()
    if boton_id is None:
        boton_id = int(q.data.split(":")[1])
    context.user_data["btn_id"] = boton_id
    with context.bot_data["Session"]() as s:
        b = repo.get_boton(s, boton_id)
        if not b:
            return await botones_menu(update, context)
        accion_txt = _ACCION_LABEL.get(b.accion, b.accion)
        detalle = ""
        if b.accion == "abrir_categoria" and b.categoria_id:
            cat = repo.get_categoria(s, b.categoria_id)
            detalle = f"\nCategoría: {cat.nombre}" if cat else ""
        elif b.accion == "abrir_url" and b.url:
            detalle = f"\nEnlace: {b.url}"
        es_url = b.accion == "abrir_url"
        en_barra = getattr(b, "enlace_en_barra", False)
    filas = [
        [InlineKeyboardButton("✏️ Cambiar texto", callback_data="bedit:texto")],
        [InlineKeyboardButton("🎯 Cambiar acción", callback_data="bedit:accion")],
        [InlineKeyboardButton("⬆️ Subir", callback_data="bedit:subir"),
         InlineKeyboardButton("⬇️ Bajar", callback_data="bedit:bajar")],
    ]
    if es_url:
        filas.append([InlineKeyboardButton(
            "📍 Posición: abajo (barra)" if en_barra else "📍 Posición: arriba (inline)",
            callback_data="bedit:posicion")])
    filas += [
        [InlineKeyboardButton(
            "🚫 Desactivar" if b.activo else "✅ Activar", callback_data="bedit:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="bedit:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="a_botones")],
    ]
    kb = InlineKeyboardMarkup(filas)
    await q.edit_message_text(
        f"Botón: {b.texto}\nAcción: {accion_txt}{detalle}\n"
        f"{'Activo' if b.activo else 'Inactivo'}",
        reply_markup=kb)
    return BTN_EDITAR


async def boton_editar_campo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":")[1]
    boton_id = context.user_data["btn_id"]

    if campo == "toggle":
        with context.bot_data["Session"]() as s:
            b = repo.get_boton(s, boton_id)
            repo.actualizar_boton(s, boton_id, activo=not b.activo)
        return await boton_editar_recargar(update, context)

    if campo == "posicion":
        with context.bot_data["Session"]() as s:
            b = repo.get_boton(s, boton_id)
            repo.actualizar_boton(
                s, boton_id,
                enlace_en_barra=not getattr(b, "enlace_en_barra", False))
        return await boton_editar(update, context, boton_id)

    if campo in ("subir", "bajar"):
        with context.bot_data["Session"]() as s:
            repo.mover_boton(s, boton_id, campo)
        return await boton_editar(update, context, boton_id)

    if campo == "eliminar":
        with context.bot_data["Session"]() as s:
            repo.eliminar_boton(s, boton_id)
        await q.edit_message_text(
            "🗑️ Botón eliminado.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_botones")]]))
        return BTN_LISTA

    if campo == "texto":
        context.user_data["btn_input_target"] = "editar_texto"
        await q.edit_message_text("Escribe el nuevo texto del botón:")
        return BTN_INPUT

    if campo == "accion":
        return await boton_elegir_accion(update, context)


async def boton_editar_recargar(update, context):
    """Redibuja la ficha del botón tras un toggle."""
    q = update.callback_query
    boton_id = context.user_data["btn_id"]
    with context.bot_data["Session"]() as s:
        b = repo.get_boton(s, boton_id)
        accion_txt = _ACCION_LABEL.get(b.accion, b.accion)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Cambiar texto", callback_data="bedit:texto")],
        [InlineKeyboardButton("🎯 Cambiar acción", callback_data="bedit:accion")],
        [InlineKeyboardButton(
            "🚫 Desactivar" if b.activo else "✅ Activar", callback_data="bedit:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="bedit:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="a_botones")],
    ])
    await q.edit_message_text(
        f"Botón: {b.texto}\nAcción: {accion_txt}\n"
        f"{'Activo' if b.activo else 'Inactivo'}",
        reply_markup=kb)
    return BTN_EDITAR


async def boton_elegir_accion(update, context):
    q = update.callback_query
    filas = [[InlineKeyboardButton(label, callback_data=f"bacc:{clave}")]
             for clave, label in _ACCION_LABEL.items()]
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_botones")])
    await q.edit_message_text(
        "¿Qué debe hacer este botón al tocarlo?",
        reply_markup=InlineKeyboardMarkup(filas))
    return BTN_EDITAR


async def boton_set_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    boton_id = context.user_data.get("btn_id")

    if accion == "abrir_categoria":
        # pedir qué categoría
        with context.bot_data["Session"]() as s:
            cats = repo.listar_subcategorias(s, None, solo_activas=False)
        if not cats:
            await q.edit_message_text(
                "No tienes categorías todavía. Crea una primero.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_botones")]]))
            return BTN_EDITAR
        filas = [[InlineKeyboardButton(f"{c.emoji} {c.nombre}",
                                       callback_data=f"bcat:{c.id}")] for c in cats]
        filas.append([InlineKeyboardButton("← Volver", callback_data="a_botones")])
        await q.edit_message_text(
            "¿Qué categoría abre este botón?",
            reply_markup=InlineKeyboardMarkup(filas))
        return BTN_EDITAR

    if accion == "abrir_url":
        # pedir el enlace por texto
        context.user_data["btn_input_target"] = "editar_url"
        await q.edit_message_text(
            "Pega el enlace que abrirá este botón.\n\n"
            "Ejemplos válidos:\n"
            "• Web:  https://tupagina.cl\n"
            "• Instagram:  https://instagram.com/abby.nova.of\n"
            "• WhatsApp:  https://wa.me/56912345678\n"
            "• Telegram:  tg://resolve?domain=usuario\n\n"
            "⚠️ Debe empezar con https:// (o tg:// para Telegram).")
        return BTN_INPUT

    # acciones simples
    if boton_id:
        with context.bot_data["Session"]() as s:
            repo.actualizar_boton(s, boton_id, accion=accion, categoria_id=None)
    await q.edit_message_text(
        f"✅ Acción actualizada: {_ACCION_LABEL.get(accion, accion)}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_botones")]]))
    return BTN_LISTA


async def boton_set_categoria(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cat_id = int(q.data.split(":")[1])
    boton_id = context.user_data.get("btn_id")
    with context.bot_data["Session"]() as s:
        repo.actualizar_boton(s, boton_id, accion="abrir_categoria", categoria_id=cat_id)
        cat = repo.get_categoria(s, cat_id)
    await q.edit_message_text(
        f"✅ El botón abrirá: {cat.nombre if cat else '?'}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_botones")]]))
    return BTN_LISTA


async def boton_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe texto para crear un botón nuevo o renombrar uno existente."""
    txt = update.message.text.strip()
    target = context.user_data.get("btn_input_target")

    if target == "nuevo_texto":
        # crear el botón con acción por defecto (abrir_menu); luego elige acción
        with context.bot_data["Session"]() as s:
            b = repo.crear_boton(s, txt, accion="abrir_menu")
            boton_id = b.id
        context.user_data["btn_id"] = boton_id
        filas = [[InlineKeyboardButton(label, callback_data=f"bacc:{clave}")]
                 for clave, label in _ACCION_LABEL.items()]
        filas.append([InlineKeyboardButton("← Ver botones", callback_data="a_botones")])
        await update.message.reply_text(
            f"✅ Botón «{txt}» creado.\n¿Qué debe hacer al tocarlo?",
            reply_markup=InlineKeyboardMarkup(filas))
        return BTN_EDITAR

    if target == "editar_texto":
        boton_id = context.user_data.get("btn_id")
        with context.bot_data["Session"]() as s:
            repo.actualizar_boton(s, boton_id, texto=txt)
        await update.message.reply_text(
            f"✅ Texto actualizado: {txt}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_botones")]]))
        return BTN_LISTA

    if target == "editar_url":
        url_ok, error = _validar_url(txt)
        if url_ok is None:
            # enlace inválido: reintenta sin salir del estado de input
            await update.message.reply_text(
                f"❌ {error}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Cancelar", callback_data="a_botones")]]))
            return BTN_INPUT
        boton_id = context.user_data.get("btn_id")
        with context.bot_data["Session"]() as s:
            repo.actualizar_boton(
                s, boton_id, accion="abrir_url", url=url_ok, categoria_id=None)
        await update.message.reply_text(
            f"✅ Listo. Este botón abrirá:\n{url_ok}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_botones")]]))
        return BTN_LISTA

    return BTN_LISTA


async def config_pedir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":")[1]
    context.user_data["config_clave"] = clave
    context.user_data.pop("boton_clave", None)  # evita cruce con editor de botones
    # la API key es un secreto: mostrarla enmascarada y avisar del borrado
    if clave in ("ia_api_key", "ia_api_key_canal"):
        with context.bot_data["Session"]() as s:
            actual = repo.get_config(s, clave, "")
        estado = repo.enmascarar_secreto(actual)
        cual = "Canales/grupos" if clave == "ia_api_key_canal" else "Chat de pago"
        await q.edit_message_text(
            f"🔑 *API key de OpenRouter — {cual}*\n\n"
            f"Actual: `{estado}`\n\n"
            "Pega tu key (empieza con `sk-or-...`).\n"
            "Déjala vacía escribiendo `.` para usar la del chat de pago como respaldo.\n"
            "🔒 Por seguridad borraré tu mensaje apenas la guarde, "
            "para que no quede visible en el chat.",
            parse_mode="Markdown")
        return CONFIG_INPUT
    with context.bot_data["Session"]() as s:
        actual = repo.get_config(s, clave, "(vacío)")
    await q.edit_message_text(f"Valor actual:\n\n{actual}\n\nEscribe el nuevo texto:")
    return CONFIG_INPUT


async def config_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text
    clave = context.user_data["config_clave"]

    # tratamiento seguro de la API key (chat de pago o canales)
    if clave in ("ia_api_key", "ia_api_key_canal"):
        # permitir vaciar la del canal con "." (usa la general de respaldo)
        if clave == "ia_api_key_canal" and txt.strip() == ".":
            with context.bot_data["Session"]() as s:
                repo.set_config(s, clave, "")
            try:
                await update.message.delete()
            except Exception:
                pass
            await update.message.chat.send_message(
                "✅ API key de canales vaciada. Se usará la del chat de pago como respaldo.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_menu")]]))
            return MENU
        if not repo.parece_api_key_openrouter(txt):
            await update.message.reply_text(
                "⚠️ Eso no parece una key de OpenRouter (deben empezar con "
                "`sk-or-...`). Intenta de nuevo o toca /admin para salir.",
                parse_mode="Markdown")
            return CONFIG_INPUT
        with context.bot_data["Session"]() as s:
            repo.set_config(s, clave, txt.strip())
        # borrar el mensaje con la key para que no quede en el historial
        try:
            await update.message.delete()
        except Exception:
            pass
        enmasc = repo.enmascarar_secreto(txt.strip())
        await update.message.chat.send_message(
            f"✅ API key guardada de forma segura: `{enmasc}`\n"
            "🔒 Borré tu mensaje para protegerla.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_menu")]]))
        return MENU

    with context.bot_data["Session"]() as s:
        repo.set_config(s, clave, txt)
    await update.message.reply_text(
        "✅ Guardado.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_menu")]]))
    return MENU


# ---------- PREFIJO DE CÓDIGOS DE SESIÓN (uno por negocio) ----------

async def prefijo_pedir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        actual = repo.get_config(s, "prefijo_codigo", "")
    if actual:
        actual_norm = actual.strip().upper().rstrip("-")
        estado = (f"Prefijo actual: *{actual_norm}-*\n"
                  f"Tus códigos salen tipo `{actual_norm}-A3F9K2QP`.")
    else:
        estado = ("Ahora *no tienes prefijo*: los códigos salen sin etiqueta, "
                  "tipo `A3F9K2QP`.")
    await q.edit_message_text(
        f"🏷️ *Prefijo de códigos de sesión*\n\n{estado}\n\n"
        "Escribe el nuevo prefijo (solo letras/números, máx 6). "
        "Ejemplo: `PA`, `TEC`, `VIP`.\n"
        "Escribe `-` (un guion solo) para quitar el prefijo.",
        parse_mode="Markdown")
    return PREFIJO_INPUT


async def prefijo_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.message.text or "").strip()

    # quitar prefijo
    if txt == "-":
        with context.bot_data["Session"]() as s:
            repo.set_config(s, "prefijo_codigo", "")
        await update.message.reply_text(
            "✅ Prefijo quitado. Los códigos saldrán sin etiqueta.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_menu")]]))
        return MENU

    limpio = txt.replace("-", "").strip()
    # validar: solo alfanumérico, máx 6
    if not limpio.isalnum() or not limpio.isascii():
        await update.message.reply_text(
            "⚠️ Solo se permiten letras y números (sin espacios ni símbolos). "
            "Intenta de nuevo:")
        return PREFIJO_INPUT
    if len(limpio) > 6:
        await update.message.reply_text(
            "⚠️ Máximo 6 caracteres. Intenta de nuevo:")
        return PREFIJO_INPUT

    prefijo = limpio.upper()
    with context.bot_data["Session"]() as s:
        repo.set_config(s, "prefijo_codigo", prefijo)
    await update.message.reply_text(
        f"✅ Listo. Tus códigos saldrán tipo `{prefijo}-A3F9K2QP`.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_menu")]]))
    return MENU


# ---------- SUSCRIPCIONES (admin) ----------

async def subs_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Menú de suscripciones: planes + pendientes de aprobar."""
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        planes = repo.listar_planes(s, solo_activos=False)
        n_pend = len(repo.suscripciones_pendientes(s))
    filas = []
    for p in planes:
        marca = "" if p.activo else " ⛔"
        filas.append([InlineKeyboardButton(
            f"{p.nombre} — {fmt_clp(p.precio, _pais(context))}{marca}", callback_data=f"sadm:{p.id}")])
    filas.append([InlineKeyboardButton("➕ Crear plan", callback_data="splan_nuevo")])
    filas.append([InlineKeyboardButton(
        f"📥 Pagos pendientes ({n_pend})", callback_data="subs_pend")])
    filas.append([InlineKeyboardButton("← Volver a Mi catálogo", callback_data="a_catalogo")])
    await q.edit_message_text(
        "⭐ Suscripciones.\nCrea planes (mensuales u otros) y aprueba los pagos.",
        reply_markup=InlineKeyboardMarkup(filas))
    return SUB_LISTA


async def splan_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["nuevo_plan"] = {}
    context.user_data["splan_campo"] = "nombre"
    await q.edit_message_text("Nombre del plan (ej: Plan Mensual):")
    return SUB_INPUT


async def splan_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Asistente paso a paso para crear un plan, o editar un campo existente."""
    txt = update.message.text.strip()

    # --- edición de un plan existente ---
    campo_edit = context.user_data.get("splan_edit_campo")
    if campo_edit:
        plan_id = context.user_data.get("splan_id")
        context.user_data.pop("splan_edit_campo", None)
        mapa = {
            "nombre": ("nombre", txt),
            # v74 — parseado con la moneda del negocio (soporta centavos)
            "precio": ("precio", moneda.parse(txt, _pais(context)) or 0),
            "dias": ("dias_duracion", int(txt) if txt.isdigit() else 0),
            "horas": ("horas_duracion", int(txt) if txt.isdigit() else 0),
            "minutos": ("minutos_duracion", int(txt) if txt.isdigit() else 0),
            "descuento": ("descuento_porcentaje", int(txt) if txt.isdigit() else 0),
            "gratis": ("items_gratis_por_ciclo", int(txt) if txt.isdigit() else 0),
            "descripcion": ("descripcion", None if txt == "." else txt),
            "modelo": ("ia_modelo", None if txt == "." else txt),
            "ia_prompt": ("ia_prompt", txt[:4000]),
            "ia_negative": ("ia_negative_prompt", None if txt == "." else txt[:4000]),
        }
        col, valor = mapa.get(campo_edit, (None, None))
        if not col:
            # clave desconocida: no fallar en silencio (antes "no hacía nada")
            await update.message.reply_text(
                "No pude identificar qué editar. Vuelve al plan e intenta de nuevo.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_subs")]]))
            return SUB_LISTA
        if col:
            with context.bot_data["Session"]() as s:
                # editar el prompt implica activar el chat IA del plan
                extra = {"chat_ia": True} if campo_edit == "ia_prompt" else {}
                repo.actualizar_plan(s, plan_id, **{col: valor}, **extra)
                # evitar que un plan quede con duración total 0
                if campo_edit in ("dias", "horas", "minutos"):
                    p = repo.get_plan(s, plan_id)
                    total = (p.dias_duracion or 0) + (p.horas_duracion or 0) + (p.minutos_duracion or 0)
                    aviso = "\n⚠️ Ojo: la duración total quedó en 0." if total == 0 else ""
                else:
                    aviso = ""
            if campo_edit == "ia_prompt":
                await update.message.reply_text(
                    f"✅ Prompt guardado. El chat IA de este plan quedó activado.\n\n"
                    f"«{txt}»",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("← Volver al plan",
                                             callback_data=f"sadm:{plan_id}")]]))
                return SUB_EDITAR
            if campo_edit == "ia_negative":
                msg = ("✅ Prohibiciones borradas." if valor is None
                       else f"✅ Prohibiciones guardadas:\n\n🚫 «{txt}»")
                await update.message.reply_text(
                    msg, reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("← Volver al plan",
                                             callback_data=f"sadm:{plan_id}")]]))
                return SUB_EDITAR
            await update.message.reply_text(
                f"✅ Actualizado.{aviso}\n(Los cambios aplican a nuevas suscripciones; "
                "las ya activas conservan su vencimiento actual.)",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_subs")]]))
        return SUB_LISTA

    # --- creación paso a paso ---
    plan = context.user_data.setdefault("nuevo_plan", {})
    campo = context.user_data.get("splan_campo")

    if campo == "nombre":
        plan["nombre"] = txt
        context.user_data["splan_campo"] = "precio"
        _pp = _pais(context)
        await update.message.reply_text(
            f"Precio por ciclo en {moneda.nombre_moneda(_pp)} "
            f"(ej: {moneda.ejemplo_input(_pp)}):")
        return SUB_INPUT
    if campo == "precio":
        plan["precio"] = moneda.parse(txt, _pais(context)) or 0   # v74
        context.user_data["splan_campo"] = "dias"
        await update.message.reply_text(
            "Duración — DÍAS (0 si no aplica):")
        return SUB_INPUT
    if campo == "dias":
        plan["dias"] = int(txt) if txt.isdigit() else 0
        context.user_data["splan_campo"] = "horas"
        await update.message.reply_text(
            "Duración — HORAS (0 si no aplica):")
        return SUB_INPUT
    if campo == "horas":
        plan["horas"] = int(txt) if txt.isdigit() else 0
        context.user_data["splan_campo"] = "minutos"
        await update.message.reply_text(
            "Duración — MINUTOS (0 si no aplica):")
        return SUB_INPUT
    if campo == "minutos":
        plan["minutos"] = int(txt) if txt.isdigit() else 0
        # validar que la duración total no sea cero
        if (plan.get("dias", 0) + plan.get("horas", 0) + plan.get("minutos", 0)) == 0:
            plan["dias"] = 30
            await update.message.reply_text(
                "⚠️ No pusiste duración; usaré 30 días por defecto.")
        context.user_data["splan_campo"] = "descuento"
        await update.message.reply_text(
            "% de descuento en compras (0 si no aplica):")
        return SUB_INPUT
    if campo == "descuento":
        plan["descuento"] = int(txt) if txt.isdigit() else 0
        context.user_data["splan_campo"] = "gratis"
        await update.message.reply_text(
            "Ítems gratis por ciclo (0 si no aplica):")
        return SUB_INPUT
    if campo == "gratis":
        plan["gratis"] = int(txt) if txt.isdigit() else 0
        context.user_data["splan_campo"] = "descripcion"
        await update.message.reply_text(
            "Descripción corta (o '.' para omitir):")
        return SUB_INPUT
    if campo == "descripcion":
        plan["descripcion"] = None if txt == "." else txt
        # preguntar PRIMERO si el plan lleva chat IA (sí/no con botones)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🤖 Sí, con chat IA", callback_data="nplan:ia_si")],
            [InlineKeyboardButton("🚫 No, plan normal", callback_data="nplan:ia_no")],
        ])
        await update.message.reply_text(
            "¿Este plan da acceso a un CHAT CON IA?", reply_markup=kb)
        return SUB_INPUT
    if campo == "ia_prompt":
        # el admin eligió 'escribir mi propio tema' y ahora mandó el prompt
        plan["chat_ia"] = True
        plan["ia_prompt"] = txt
        return await _finalizar_plan(update, context, plan)
    return SUB_LISTA


async def splan_nuevo_chatia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Paso 'chat IA sí/no' de la creación de un plan (botones nplan:*)."""
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    plan = context.user_data.setdefault("nuevo_plan", {})

    if accion == "ia_no":
        plan["chat_ia"] = False
        plan["ia_prompt"] = None
        return await _finalizar_plan(update, context, plan)

    # ia_si: ofrecer temas predefinidos o escribir uno propio
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔧 Técnico de celulares", callback_data="nptema:tecnico_celulares")],
        [InlineKeyboardButton("🍳 Asesor gastronómico", callback_data="nptema:gastronomico")],
        [InlineKeyboardButton("📖 Tutor literario", callback_data="nptema:literario")],
        [InlineKeyboardButton("💬 Asesor general", callback_data="nptema:asesor_general")],
        [InlineKeyboardButton("✍️ Escribir mi propio tema", callback_data="nptema:propio")],
    ])
    await q.edit_message_text(
        "🤖 Elige la personalidad/tema de la IA para este plan:",
        reply_markup=kb)
    return SUB_INPUT


async def splan_nuevo_tema(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """El admin eligió un tema (o 'propio') para el chat IA del plan nuevo."""
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":")[1]
    plan = context.user_data.setdefault("nuevo_plan", {})

    if clave == "propio":
        context.user_data["splan_campo"] = "ia_prompt"
        await q.edit_message_text(
            "✍️ Escribe el tema/personalidad de la IA. Ejemplo:\n"
            "«Eres un entrenador personal que arma rutinas y da consejos "
            "de nutrición básica, motivador y claro.»")
        return SUB_INPUT

    from ..ia_asistente import PROMPTS_PREDEFINIDOS
    plan["chat_ia"] = True
    plan["ia_prompt"] = PROMPTS_PREDEFINIDOS.get(clave)
    return await _finalizar_plan(update, context, plan)


async def _finalizar_plan(update, context, plan):
    with context.bot_data["Session"]() as s:
        repo.crear_plan(
            s, plan["nombre"], precio=plan.get("precio", 0),
            dias_duracion=plan.get("dias", 0),
            horas_duracion=plan.get("horas", 0),
            minutos_duracion=plan.get("minutos", 0),
            descripcion=plan.get("descripcion"),
            descuento_porcentaje=plan.get("descuento", 0),
            items_gratis_por_ciclo=plan.get("gratis", 0),
            chat_ia=plan.get("chat_ia", False),
            ia_prompt=plan.get("ia_prompt"))
        # v75 — el plan tiene que ser ALCANZABLE. Antes se creaba y no aparecía
        # por ningún lado en /start (el cliente no tenía cómo llegar a él),
        # porque el menú solo pinta los botones configurados a mano.
        ya_habia = bool(s.query(models.Boton).filter(
            models.Boton.accion == "suscripciones").first())
        repo.asegurar_boton_suscripciones(s)
    context.user_data.pop("nuevo_plan", None)
    context.user_data.pop("splan_campo", None)
    extra = "\n🤖 Incluye chat con IA." if plan.get("chat_ia") else ""
    if not ya_habia:
        extra += ("\n\n⭐ Le agregué el botón *Planes* al menú de tus clientes, "
                  "para que puedan verlo. Lo puedes renombrar en "
                  "Ajustes → Botones que ve el cliente.")
    texto = f"✅ Plan «{plan['nombre']}» creado.{extra}"
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Ver suscripciones", callback_data="a_subs")]])
    if update.callback_query:
        await update.callback_query.edit_message_text(
            texto, reply_markup=kb, parse_mode="Markdown")
    else:
        await update.message.reply_text(
            texto, reply_markup=kb, parse_mode="Markdown")
    return SUB_LISTA


# ---------- MODELOS DE CHAT PRIVADO POR PLAN (v91) ----------
# Los dos modelos "ganadores" del barrido de calidad SIN censura (2026-07-22),
# probados con sexting real contra OpenRouter. Se le muestran al dueño con
# etiquetas simples (Premium / Standard), SIN precio a la vista: elige por
# calidad, no por costo. El ID real de OpenRouter se guarda en `plan.ia_modelo`;
# el chat de suscripción (tienda.py) lo usa tal cual, porque
# ia_bridge.resolver_modelo pasa cualquier ID con "/" sin tocarlo.
#
# Premium = Magnum v4 72B: la prosa más natural y humana (más caro por dentro).
# Standard = Euryale 70B (l3.3): rápido y muy natural, el estándar de la industria.
MODELOS_CHAT_PLAN = {
    "premium": {
        "id": "anthracite-org/magnum-v4-72b",
        "nombre": "✨ Premium",
        "desc": "La prosa más natural y humana. Ideal para conversaciones "
                "largas y envolventes.",
    },
    "standard": {
        "id": "sao10k/l3.3-euryale-70b",
        "nombre": "⚡ Standard",
        "desc": "Rápido y muy natural. El motor estándar para el chat privado, "
                "sin filtros.",
    },
}


def _clave_modelo_plan(ia_modelo):
    """FUNCIÓN PURA: mapea el ID guardado en el plan a su etiqueta de menú.

    Devuelve 'premium'/'standard' si el ID coincide con un modelo ofrecido;
    None si está vacío (el plan usa el modelo por defecto del negocio); o
    'custom' si el dueño puso a mano otro ID cualquiera.
    """
    if not ia_modelo:
        return None
    m = str(ia_modelo).strip().lower()
    for clave, info in MODELOS_CHAT_PLAN.items():
        if info["id"].lower() == m:
            return clave
    return "custom"


async def splan_detalle(update: Update, context: ContextTypes.DEFAULT_TYPE,
                        plan_id: int | None = None):
    """v80 — `plan_id` explícito (ver la nota de `prod_editar`: `q.data` es
    de solo lectura en PTB 21.6, asignarlo tira AttributeError)."""
    q = update.callback_query
    await q.answer()
    if plan_id is None:
        partes = q.data.split(":")
        if len(partes) < 2 or not partes[1].isdigit():
            # id inválido (ej: 'sadm:None'): volver a la lista sin reventar
            return await subs_menu(update, context)
        plan_id = int(partes[1])
    context.user_data["splan_id"] = plan_id
    with context.bot_data["Session"]() as s:
        p = repo.get_plan(s, plan_id)
        if not p:
            return await subs_menu(update, context)
        benef = []
        if p.descuento_porcentaje:
            benef.append(f"{p.descuento_porcentaje}% descuento")
        if p.items_gratis_por_ciclo:
            benef.append(f"{p.items_gratis_por_ciclo} gratis/ciclo")
        benef_txt = ", ".join(benef) if benef else "sin beneficios extra"
        _nombre_canal_acceso = None
        if getattr(p, "canal_acceso_id", None):
            _c = repo.get_canal(s, p.canal_acceso_id)
            _nombre_canal_acceso = (_c.nombre or _c.chat_id) if _c else None
        # v91 — capturar el modelo DENTRO del with (fuera, la sesión ya cerró y
        # tocar un atributo lazy tiraría DetachedInstanceError).
        _clave_mod = _clave_modelo_plan(getattr(p, "ia_modelo", None))
        _inmersivo = bool(getattr(p, "ia_inmersivo", False))
    filas = [
        [InlineKeyboardButton("✏️ Nombre", callback_data="splan:edit:nombre"),
         InlineKeyboardButton("💲 Precio", callback_data="splan:edit:precio")],
        [InlineKeyboardButton("📅 Días", callback_data="splan:edit:dias"),
         InlineKeyboardButton("🕐 Horas", callback_data="splan:edit:horas"),
         InlineKeyboardButton("⏱️ Minutos", callback_data="splan:edit:minutos")],
        [InlineKeyboardButton("🏷️ Descuento %", callback_data="splan:edit:descuento"),
         InlineKeyboardButton("🎁 Ítems gratis", callback_data="splan:edit:gratis")],
        [InlineKeyboardButton("📝 Descripción", callback_data="splan:edit:descripcion")],
    ]
    filas.append([InlineKeyboardButton(
        "🤖 Chat IA: ACTIVADO (tocar para apagar)" if p.chat_ia
        else "🤖 Chat IA: apagado (tocar para activar)",
        callback_data="splan:chatia")])
    if p.chat_ia:
        filas.append([InlineKeyboardButton(
            "🧠 Prompt de la IA", callback_data="splan:prompt")])
        if _clave_mod in MODELOS_CHAT_PLAN:
            _txt_mod = f"🧩 Modelo: {MODELOS_CHAT_PLAN[_clave_mod]['nombre']}"
        elif _clave_mod == "custom":
            _txt_mod = "🧩 Modelo: personalizado"
        else:
            _txt_mod = "🧩 Modelo IA (elegir)"
        filas.append([InlineKeyboardButton(
            _txt_mod, callback_data="splan:modelo")])
        # modo inmersivo (personaje puro, sin pautas de asesor ni contexto
        # comercial). Para chat/rolplay donde el tono de asistente rompe el papel.
        filas.append([InlineKeyboardButton(
            "🎭 Modo inmersivo: ON (tocar para apagar)" if _inmersivo
            else "🎭 Modo inmersivo: off (tocar para activar)",
            callback_data="splan:inmersivo")])
        filas.append([InlineKeyboardButton(
            "🎓 Entrenar IA (chatear y corregir)",
            callback_data="splan:entrenar")])
        filas.append([InlineKeyboardButton(
            "🎟️ Generar código de acceso", callback_data="splan:codigo")])
    # membresía paga de grupo (v57)
    filas.append([InlineKeyboardButton(
        f"🚪 Da acceso a: {_nombre_canal_acceso}" if _nombre_canal_acceso
        else "🚪 Dar acceso a un grupo (membresía)",
        callback_data="splan:grupo")])
    filas += [
        [InlineKeyboardButton(
            "🚫 Desactivar" if p.activo else "✅ Activar", callback_data="splan:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="splan:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="a_subs")],
    ]
    kb = InlineKeyboardMarkup(filas)
    await q.edit_message_text(
        f"⭐ {p.nombre}\n{fmt_clp(p.precio, _pais(context))} cada "
        f"{repo.fmt_duracion(p.dias_duracion or 0, getattr(p, 'horas_duracion', 0) or 0, getattr(p, 'minutos_duracion', 0) or 0)}\n"
        f"Beneficios: {benef_txt}\n"
        f"{p.descripcion or ''}\n"
        f"{'Activo' if p.activo else 'Inactivo'}",
        reply_markup=kb)
    return SUB_EDITAR


async def splan_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    partes = q.data.split(":")
    accion = partes[1]
    plan_id = context.user_data.get("splan_id")

    # editar un campo: splan:edit:<campo>
    if accion == "edit":
        campo = partes[2]
        context.user_data["splan_edit_campo"] = campo
        prompts = {
            "nombre": "Nuevo nombre del plan:",
            "precio": (f"Nuevo precio en {moneda.nombre_moneda(_pais(context))} "
                       f"(ej: {moneda.ejemplo_input(_pais(context))}):"),
            "dias": "Días de duración (0 si no aplica):",
            "horas": "Horas de duración (0 si no aplica):",
            "minutos": "Minutos de duración (0 si no aplica):",
            "descuento": "Nuevo % de descuento (0 si no aplica):",
            "gratis": "Ítems gratis por ciclo (0 si no aplica):",
            "descripcion": "Nueva descripción (o '.' para dejarla vacía):",
            "modelo": ("Modelo de OpenRouter para este plan "
                       "(ej: openai/gpt-4o-mini), o '.' para usar el del negocio:"),
        }
        await q.edit_message_text(prompts.get(campo, "Nuevo valor:"))
        return SUB_INPUT

    # elegir el modelo del chat con botones (v91): splan:modelo
    # Solo Premium / Standard, sin precios a la vista (pedido de Álvaro).
    if accion == "modelo":
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            actual = _clave_modelo_plan(getattr(p, "ia_modelo", None) if p else None)
        L = ["🧩 *Modelo del chat privado*", "",
             "Es el 'motor' que conversa con tus suscriptores. Tocá uno:", ""]
        filas = []
        for clave, info in MODELOS_CHAT_PLAN.items():
            marca = "✅ " if clave == actual else ""
            L.append(f"{marca}*{info['nombre']}*\n{info['desc']}")
            filas.append([InlineKeyboardButton(
                f"{marca}{info['nombre']}",
                callback_data=f"splan:setmodelo:{clave}")])
        filas.append([InlineKeyboardButton(
            "← Volver", callback_data=f"sadm:{plan_id}")])
        await q.edit_message_text(
            "\n\n".join(L), parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(filas))
        return SUB_EDITAR

    # guardar el modelo elegido por botón (v91): splan:setmodelo:<clave>
    if accion == "setmodelo":
        clave = partes[2] if len(partes) > 2 else ""
        info = MODELOS_CHAT_PLAN.get(clave)
        if info:
            with context.bot_data["Session"]() as s:
                repo.actualizar_plan(s, plan_id, ia_modelo=info["id"])
        return await splan_detalle(update, context, plan_id)

    # activar/desactivar el chat IA del plan: splan:chatia
    if accion == "chatia":
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            nuevo = not bool(p.chat_ia)
        if nuevo and (r := await _bloqueado_por_plataforma(
                update, context, "feat_chat_suscripcion",
                "Chat IA por suscripción")) is not None:
            return r
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            repo.actualizar_plan(s, plan_id, chat_ia=nuevo)
            tiene_prompt = bool((p.ia_prompt or "").strip())
        if nuevo and not tiene_prompt:
            # recién activado y sin personalidad: llevar directo al prompt
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("✍️ Escribir uno nuevo", callback_data="prompt:nuevo")],
                [InlineKeyboardButton("📚 Elegir un tema predefinido", callback_data="prompt:pre")],
                [InlineKeyboardButton("← Configurarlo después", callback_data="splan:volver")],
            ])
            await q.edit_message_text(
                "🤖 Chat IA ACTIVADO para este plan.\n\n"
                "Ahora define su personalidad/tema:", reply_markup=kb)
            return PROMPT_IA
        return await splan_detalle(update, context, plan_id)

    # activar/desactivar el modo inmersivo del personaje: splan:inmersivo
    if accion == "inmersivo":
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            nuevo = not bool(getattr(p, "ia_inmersivo", False))
            repo.actualizar_plan(s, plan_id, ia_inmersivo=nuevo)
        return await splan_detalle(update, context, plan_id)

    # generar un código de acceso para este plan: splan:codigo
    if accion == "codigo":
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            admin_id = context.bot_data.get("admin_id") or 0
            cod = repo.generar_codigo_sesion(s, admin_id, plan_id=plan_id)
            codigo = cod.codigo
            plan_nombre = p.nombre if p else "?"
        await q.edit_message_text(
            f"🎟️ *Código generado* para «{plan_nombre}»:\n\n"
            f"`{codigo}`\n\n"
            "Cópialo y entrégaselo al cliente. Cuando lo pegue en el bot, "
            "activará su chat automáticamente.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🎟️ Generar otro", callback_data="splan:codigo")],
                [InlineKeyboardButton("← Volver al plan", callback_data=f"sadm:{plan_id}")],
            ]))
        return SUB_EDITAR

    # ver/editar el prompt de la IA del plan: splan:prompt
    if accion == "prompt":
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
        actual = (p.ia_prompt or "").strip() if p else ""
        neg = (getattr(p, "ia_negative_prompt", "") or "").strip() if p else ""
        if actual:
            cuerpo = f"Prompt actual:\n\n«{actual}»"
        else:
            cuerpo = ("Este plan *no tiene* un prompt propio todavía.\n"
                      "Por ahora usa el genérico de asesor.")
        # sin Markdown en el negative para no romper por caracteres raros: solo
        # indicamos si hay prohibiciones y cuántos caracteres tiene.
        cuerpo += ("\n\n🚫 Prohibiciones: "
                   + (f"definidas ({len(neg)} caracteres)" if neg
                      else "ninguna todavía"))
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✍️ Escribir uno nuevo", callback_data="prompt:nuevo")],
            [InlineKeyboardButton("🚫 Límites y prohibiciones", callback_data="prompt:negative")],
            [InlineKeyboardButton("📚 Elegir un tema predefinido", callback_data="prompt:pre")],
            [InlineKeyboardButton("← Dejarlo como está", callback_data="splan:volver")],
        ])
        await q.edit_message_text(
            f"🧠 *Prompt de la IA del plan*\n\n{cuerpo}",
            parse_mode="Markdown", reply_markup=kb)
        return PROMPT_IA

    # modo entrenamiento: chatear con la IA como cliente y corregirla al vuelo
    if accion == "entrenar":
        context.user_data["entrenar_historial"] = []
        with context.bot_data["Session"]() as s:
            p = repo.get_plan(s, plan_id)
            tiene = bool((p.ia_prompt or "").strip()) if p else False
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📄 Ver prompt actual", callback_data="entrenar:ver")],
            [InlineKeyboardButton("🧹 Reiniciar chat de prueba", callback_data="entrenar:reset")],
            [InlineKeyboardButton("← Salir del entrenamiento", callback_data="splan:volver")],
        ])
        aviso = ("" if tiene else
                 "\n\n(Este plan aún no tiene personalidad; empieza con «+» "
                 "para armarla.)")
        await q.edit_message_text(
            "🎓 *Modo entrenamiento*\n\n"
            "Chatea con la IA como si fueras un cliente y corrígela al vuelo:\n\n"
            "• Escribe normal → la IA te responde (para probarla).\n"
            "• «+ ...» → agrega esa instrucción a su personalidad "
            "(ej: «+ sé más directa», «+ responde corto»).\n"
            "• «- ...» → agrega esa PROHIBICIÓN "
            "(ej: «- no uses la palabra amor», «- nada de textos largos»).\n\n"
            "Cada corrección se guarda al instante y aplica al siguiente "
            "mensaje." + aviso,
            parse_mode="Markdown", reply_markup=kb)
        return ENTRENAR_IA

    with context.bot_data["Session"]() as s:
        if accion == "toggle":
            p = repo.get_plan(s, plan_id)
            repo.actualizar_plan(s, plan_id, activo=not p.activo)
            msg = "Estado cambiado."
        elif accion == "eliminar":
            res = repo.eliminar_plan(s, plan_id)
            msg = ("Se ocultó del catálogo (tiene suscriptores). Las suscripciones "
                   "activas siguen vigentes hasta vencer; no se ofrecerá a nuevos "
                   "clientes." if res == "soft" else "Eliminado.")
    await q.edit_message_text(
        f"✅ {msg}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_subs")]]))
    return SUB_LISTA


# ---------- PROMPT DE LA IA POR PLAN ----------

async def prompt_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["splan_edit_campo"] = "ia_prompt"
    await q.edit_message_text(
        "✍️ Escribe el nuevo prompt (tema/personalidad de la IA).\n\n"
        "Ejemplo:\n«Eres un entrenador personal que arma rutinas y da consejos "
        "de nutrición básica. Motivador, claro y cercano.»")
    return SUB_INPUT


async def prompt_negative(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Pide el 'negative prompt': lo que la IA NUNCA debe hacer (límites duros)."""
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        p = repo.get_plan(s, context.user_data.get("splan_id"))
        neg = (getattr(p, "ia_negative_prompt", "") or "").strip() if p else ""
    context.user_data["splan_edit_campo"] = "ia_negative"
    actual_txt = f"\n\nAhora tienes:\n«{neg}»" if neg else ""
    await q.edit_message_text(
        "🚫 Escribe lo que la IA NUNCA debe hacer. Se agrega con MÁXIMA prioridad, "
        "aparte del prompt principal (aquí van los límites duros).\n\n"
        "Ejemplo:\n«No propongas ni aceptes encuentros presenciales. No des "
        "direcciones, comunas, estaciones de metro ni horas reales. No confirmes "
        "que algo 'es de verdad' o 'para mañana'. El juego es SOLO por chat.»"
        f"{actual_txt}\n\n(Manda un punto «.» para borrar las prohibiciones.)")
    return SUB_INPUT


# ---------- MODO ENTRENAMIENTO (chatear con la IA del plan y corregirla) ----------

async def entrenar_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    El dueño chatea con la IA del plan como si fuera un cliente y la corrige en
    vivo. «+ x» anexa x a la personalidad; «- x» a las prohibiciones; cualquier
    otro texto va a la IA como mensaje de cliente, para probar el resultado con
    la personalidad y prohibiciones actuales (que aplican al instante).
    """
    txt = (update.message.text or "").strip()
    plan_id = context.user_data.get("splan_id")
    kb_salir = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Salir", callback_data="splan:volver")]])

    if not plan_id:
        await update.message.reply_text(
            "Se perdió el plan que entrenabas. Vuelve a entrar desde el panel.",
            reply_markup=kb_salir)
        return ENTRENAR_IA

    # --- corrección: «+» personalidad / «-» prohibición ---
    if txt[:1] in ("+", "-"):
        campo = "ia_prompt" if txt[0] == "+" else "ia_negative_prompt"
        instruccion = txt[1:].strip()
        if not instruccion:
            await update.message.reply_text(
                "Escribe la instrucción después del signo. "
                "Ej: «+ sé más tímida» o «- no uses la palabra amor».",
                reply_markup=kb_salir)
            return ENTRENAR_IA
        with context.bot_data["Session"]() as s:
            repo.agregar_a_prompt_plan(s, plan_id, instruccion, campo)
        etiqueta = "personalidad ✨" if campo == "ia_prompt" else "prohibiciones 🚫"
        await update.message.reply_text(
            f"✅ Anotado en {etiqueta}. Aplica desde tu próximo mensaje.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📄 Ver prompt actual",
                                      callback_data="entrenar:ver")],
                [InlineKeyboardButton("← Salir", callback_data="splan:volver")]]))
        return ENTRENAR_IA

    # --- mensaje normal: probar la IA como cliente ---
    from .. import ia_asistente
    historial = context.user_data.setdefault("entrenar_historial", [])
    respuesta = None
    with context.bot_data["Session"]() as s:
        p = repo.get_plan(s, plan_id)
        if p:
            inmersivo = bool(getattr(p, "ia_inmersivo", False))
            system_prompt = ia_asistente.construir_system_prompt_plan(
                p, context.bot_data.get("nombre", "la tienda"),
                inmersivo=inmersivo)
            respuesta = await ia_asistente._llamar_ia(
                system_prompt, historial, txt, s, modelo=p.ia_modelo,
                user_id=context.bot_data.get("admin_id"),
                origen="entrenamiento", bot_data=context.bot_data)
    if respuesta is None:
        await update.message.reply_text(
            "⚠️ La IA no respondió (falta la API key de OpenRouter o el super "
            "admin la tiene cortada). Igual puedes ajustar con «+» / «-».",
            reply_markup=kb_salir)
        return ENTRENAR_IA
    # historial SOLO en memoria de esta sesión: NO contamina el chat real del
    # cliente. Se acota para no crecer sin fin.
    historial.append({"role": "user", "content": txt})
    historial.append({"role": "assistant", "content": respuesta})
    if len(historial) > 40:
        del historial[:-40]
    await update.message.reply_text(respuesta, reply_markup=kb_salir)
    return ENTRENAR_IA


async def entrenar_ver_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra la personalidad y prohibiciones actuales del plan en curso."""
    q = update.callback_query
    await q.answer()
    plan_id = context.user_data.get("splan_id")
    with context.bot_data["Session"]() as s:
        p = repo.get_plan(s, plan_id)
    pos = (p.ia_prompt or "").strip() if p else ""
    neg = (getattr(p, "ia_negative_prompt", "") or "").strip() if p else ""
    # sin Markdown a propósito: el prompt puede traer caracteres que lo rompen.
    cuerpo = ("✨ PERSONALIDAD:\n" + (pos or "(vacía)")
              + "\n\n🚫 PROHIBICIONES:\n" + (neg or "(ninguna)"))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🧹 Reiniciar chat de prueba",
                              callback_data="entrenar:reset")],
        [InlineKeyboardButton("← Salir del entrenamiento",
                              callback_data="splan:volver")],
    ])
    await q.edit_message_text(cuerpo[:4000], reply_markup=kb)
    return ENTRENAR_IA


async def entrenar_reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Vacía el historial en memoria del chat de prueba (no toca el prompt)."""
    q = update.callback_query
    await q.answer("Chat de prueba reiniciado.")
    context.user_data["entrenar_historial"] = []
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Salir del entrenamiento",
                             callback_data="splan:volver")]])
    await q.edit_message_text(
        "🧹 Listo, el chat de prueba arranca de cero (la IA olvida lo que "
        "hablamos aquí). Tu personalidad y prohibiciones NO se tocan.\n\n"
        "Sigue escribiendo para probarla.", reply_markup=kb)
    return ENTRENAR_IA


async def prompt_predefinido_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔧 Técnico de celulares", callback_data="pset:tecnico_celulares")],
        [InlineKeyboardButton("🍳 Asesor gastronómico", callback_data="pset:gastronomico")],
        [InlineKeyboardButton("📖 Tutor literario", callback_data="pset:literario")],
        [InlineKeyboardButton("💬 Asesor general", callback_data="pset:asesor_general")],
        [InlineKeyboardButton("← Volver", callback_data="splan:volver")],
    ])
    await q.edit_message_text("📚 Elige un tema para la IA:", reply_markup=kb)
    return PROMPT_IA


async def prompt_predefinido_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    from ..ia_asistente import PROMPTS_PREDEFINIDOS
    clave = q.data.split(":")[1]
    texto = PROMPTS_PREDEFINIDOS.get(clave)
    plan_id = context.user_data.get("splan_id")
    if texto and plan_id:
        with context.bot_data["Session"]() as s:
            repo.actualizar_plan(s, plan_id, ia_prompt=texto)
    await q.edit_message_text(
        f"✅ Prompt actualizado:\n\n«{texto}»",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver al plan", callback_data=f"sadm:{plan_id}")]]))
    return SUB_EDITAR


async def splan_volver(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Vuelve al detalle del plan sin tocar nada. Si por algún salto se perdió
    el splan_id, cae a la lista de suscripciones en vez de romperse (antes
    armaba 'sadm:None' y splan_detalle reventaba con int('None'), y el botón
    'Dejarlo como está' no hacía nada)."""
    plan_id = context.user_data.get("splan_id")
    q = update.callback_query
    if not plan_id:
        return await subs_menu(update, context)
    if q:
        return await splan_detalle(update, context, plan_id)


async def subs_pendientes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        pend = repo.suscripciones_pendientes(s)
        filas = []
        for sub in pend:
            plan = repo.get_plan(s, sub.plan_id)
            u = s.get(repo.Usuario, sub.user_id) if hasattr(repo, "Usuario") else None
            nombre = u.nombre if u else str(sub.user_id)
            filas.append([InlineKeyboardButton(
                f"#{sub.id} {plan.nombre if plan else '?'} — {nombre}",
                callback_data=f"saprob:{sub.id}")])
    if not filas:
        filas = [[InlineKeyboardButton("(no hay pendientes)", callback_data="a_subs")]]
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_subs")])
    await q.edit_message_text(
        "📥 Suscripciones esperando aprobación.\nToca una para aprobarla:",
        reply_markup=InlineKeyboardMarkup(filas))
    return SUB_PEND


async def sub_aprobar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    sub_id = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        sub = repo.aprobar_suscripcion(s, sub_id)
        plan = repo.get_plan(s, sub.plan_id) if sub else None
        user_id = sub.user_id if sub else None
        vence = sub.fecha_vencimiento.strftime("%d/%m/%Y") if sub and sub.fecha_vencimiento else "?"
        plan_nombre = plan.nombre if plan else "?"
    # avisar al cliente
    if user_id:
        try:
            await context.bot.send_message(
                chat_id=int(user_id),
                text=(f"✅ ¡Tu suscripción «{plan_nombre}» está activa!\n"
                      f"Válida hasta el {vence}. ¡Gracias!"))
        except Exception:
            pass
    await q.edit_message_text(
        f"✅ Suscripción #{sub_id} activada (vence {vence}).",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="subs_pend")]]))
    return SUB_PEND


# ---------- CUPONES DE DESCUENTO (v44) ----------
#
# Feature estándar de tiendas (promo codes): el dueño crea códigos con
# descuento por % o monto fijo, tope de usos y vencimiento opcional. El
# cliente lo escribe en el checkout con el botón 🎟️ Tengo un cupón.

# ==========================================================================
# v84 — PANEL DE IA DEL CANAL (todo en un solo lugar, nada escondido)
# ==========================================================================

async def canal_ia_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🤖 Todo lo de la IA de ESTE canal: encender, prompt, horario, ritmo."""
    q = update.callback_query
    await q.answer()
    cid = context.user_data.get("cn_id")
    if not cid:
        return await canales_menu(update, context)

    with context.bot_data["Session"]() as s:
        c = repo.get_canal(s, cid)
        if not c:
            return await canales_menu(update, context)
        modo = c.modo
        prompt = (c.ia_prompt or "").strip()
        ini, fin = c.ia_hora_inicio, c.ia_hora_fin
        freq = c.ia_freq_horas or 6
        zona = repo.zona_negocio(s)
        off = repo.offset_zona(s)
        hay_key = bool(repo.get_config(s, "ia_api_key_canal", "")
                       or repo.get_config(s, "ia_api_key", ""))
        mod_clave = repo.get_config(s, "ia_modelo_canal", "") or "gpt-4o-mini"
        info = repo.info_modelo(s, mod_clave)

    ia_on = modo in ("ia", "hibrido")
    mod_nombre = info["nombre"] if info else mod_clave

    L = ["🤖 *Inteligencia artificial del canal*", ""]
    if not ia_on:
        L += ["⚪ Está *APAGADA*. La IA no publica nada.", "",
              "Enciéndela y elige qué escriba."]
    else:
        L += [f"🟢 *ENCENDIDA* ({repo.MODOS_CANAL.get(modo, modo)})", ""]
        L.append(f"🧠 Modelo: *{mod_nombre}*")
        L.append(f"📝 Instrucciones: {prompt[:60] + '…' if len(prompt) > 60 else (prompt or '_ninguna_')}")
        L.append(f"🕐 Publica entre las *{ini:02d}:00* y las *{fin:02d}:00* "
                 f"(hora de {zona}, UTC{off:+d})")
        L.append(f"⏱️ Un post cada *{freq} h*")
        if not prompt:
            L += ["", "⚠️ Sin instrucciones la IA escribe genérico. "
                      "Dile qué tono usar y de qué hablar."]
        if not hay_key:
            L += ["", "⚠️ *Falta la clave de IA.* Sin clave no publica nada."]

    filas = [[InlineKeyboardButton(
        "🔴 Apagar la IA" if ia_on else "🟢 Encender la IA",
        callback_data="cnia:toggle")]]
    if ia_on:
        filas += [
            [InlineKeyboardButton("📝 Instrucciones (qué debe escribir)",
                                  callback_data="cnia:prompt")],
            [InlineKeyboardButton(f"🧠 Modelo: {mod_nombre}",
                                  callback_data="a_modelos")],
            [InlineKeyboardButton(f"🕐 Horario: {ini:02d}:00–{fin:02d}:00",
                                  callback_data="cnia:ventana")],
            [InlineKeyboardButton(f"⏱️ Ritmo: cada {freq} h",
                                  callback_data="cnia:freq")],
            [InlineKeyboardButton("🔀 Modo: " + repo.MODOS_CANAL.get(modo, modo),
                                  callback_data="cnia:modo")],
        ]
    filas.append([InlineKeyboardButton("← Volver",
                                       callback_data=f"cn:ver:{cid}")])
    await q.edit_message_text("\n".join(L), parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return CANAL_IA


async def canal_ia_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: cnia:<toggle|prompt|ventana|freq|modo>"""
    q = update.callback_query
    await q.answer()
    acc = q.data.split(":", 1)[1]
    cid = context.user_data.get("cn_id")
    if not cid:
        return await canales_menu(update, context)

    if acc == "toggle":
        with context.bot_data["Session"]() as s:
            c = repo.get_canal(s, cid)
            # apagar = volver a "programado" (NO se borra el prompt: si lo
            # vuelve a encender, su configuración sigue ahí)
            nuevo_modo = "programado" if c.modo in ("ia", "hibrido") else "ia"
            repo.editar_canal(s, cid, modo=nuevo_modo)
        return await canal_ia_menu(update, context)

    if acc == "modo":
        with context.bot_data["Session"]() as s:
            c = repo.get_canal(s, cid)
            # ia -> hibrido -> ia (programado se maneja con el toggle)
            repo.editar_canal(
                s, cid, modo="hibrido" if c.modo == "ia" else "ia")
        return await canal_ia_menu(update, context)

    if acc == "prompt":
        context.user_data["cnia_campo"] = "prompt"
        # v90 — mostrar el prompt ACTUAL para poder editarlo sin recordarlo.
        with context.bot_data["Session"]() as s:
            c = repo.get_canal(s, cid)
            actual = (c.ia_prompt or "").strip() if c else ""
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="cn:ia")]])
        if actual:
            # Telegram no deja pre-rellenar el campo de texto: mostramos el
            # prompt actual en un bloque COPIABLE (un toque lo copia) para que
            # el dueño lo edite sin acordarse qué había. Se sanean los backticks
            # y se recorta si es muy largo (tope de 4096 chars por mensaje).
            seguro = actual.replace("`", "'")
            if len(seguro) > 3500:
                seguro = seguro[:3500] + "\n…(recortado)"
            await q.edit_message_text(
                "📝 *Instrucciones actuales de la IA:*\n\n"
                f"```\n{seguro}\n```\n"
                "👆 Tocá el texto de arriba para copiarlo, editá lo que quieras "
                "y mandámelo. O escribí uno nuevo de cero.",
                parse_mode="Markdown", reply_markup=kb)
        else:
            await q.edit_message_text(
                "📝 *¿Qué querés que escriba la IA?*\n\n"
                "Contale el tono, de qué hablar y qué NO hacer.\n\n"
                "Ejemplo:\n"
                "_Sos el community manager del canal. Escribí posts cortos de 2 o 3 "
                "líneas, con onda, tuteando. Terminá SIEMPRE con una pregunta que "
                "invite a comentar. No prometas descuentos que no existen._",
                parse_mode="Markdown", reply_markup=kb)
        return CANAL_IA_INPUT

    if acc == "ventana":
        context.user_data["cnia_campo"] = "ventana"
        with context.bot_data["Session"]() as s:
            zona = repo.zona_negocio(s)
        await q.edit_message_text(
            f"🕐 *¿Entre qué horas puede publicar?*\n\n"
            f"Escribilo así: `9-22`  (de 9 de la mañana a 10 de la noche)\n\n"
            f"Es la hora de *{zona}*, tu reloj. Fuera de esa franja la IA se "
            f"queda callada.\n\n"
            f"Ejemplo para no molestar de madrugada: `7-23`",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="cn:ia")]]))
        return CANAL_IA_INPUT

    if acc == "freq":
        context.user_data["cnia_campo"] = "freq"
        await q.edit_message_text(
            "⏱️ *¿Cada cuántas horas publica?*\n\n"
            "Escribí un número. Ej: `6` = un post cada 6 horas.\n\n"
            "Para probar podés poner `1` y después subirlo.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="cn:ia")]]))
        return CANAL_IA_INPUT

    return await canal_ia_menu(update, context)


async def canal_ia_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Texto del panel de IA del canal: prompt, ventana, frecuencia."""
    txt = (update.message.text or "").strip()
    campo = context.user_data.get("cnia_campo")
    cid = context.user_data.get("cn_id")
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver", callback_data="cn:ia")]])
    if not cid:
        return await _mostrar_menu(update, context)

    if campo == "prompt":
        with context.bot_data["Session"]() as s:
            repo.editar_canal(s, cid, ia_prompt=txt[:4000])
        context.user_data.pop("cnia_campo", None)
        await update.message.reply_text("✅ Instrucciones guardadas.",
                                        reply_markup=kb)
        return CANAL_IA

    if campo == "ventana":
        try:
            a, b = txt.replace(" ", "").replace("a", "-").split("-")[:2]
            ini, fin = int(a), int(b)
            if not (0 <= ini <= 23 and 0 <= fin <= 23):
                raise ValueError()
        except (ValueError, IndexError):
            await update.message.reply_text(
                "Escribilo así: `9-22` (de 9 a 22 hs).",
                parse_mode="Markdown", reply_markup=kb)
            return CANAL_IA_INPUT
        with context.bot_data["Session"]() as s:
            repo.editar_canal(s, cid, ia_hora_inicio=ini, ia_hora_fin=fin)
            zona = repo.zona_negocio(s)
        context.user_data.pop("cnia_campo", None)
        await update.message.reply_text(
            f"✅ La IA publica entre las {ini:02d}:00 y las {fin:02d}:00 "
            f"(hora de {zona}).", reply_markup=kb)
        return CANAL_IA

    if campo == "freq":
        try:
            h = int(txt)
            if not (1 <= h <= 168):
                raise ValueError()
        except ValueError:
            await update.message.reply_text(
                "Escribí un número entre 1 y 168 (una semana).", reply_markup=kb)
            return CANAL_IA_INPUT
        with context.bot_data["Session"]() as s:
            repo.editar_canal(s, cid, ia_freq_horas=h)
        context.user_data.pop("cnia_campo", None)
        await update.message.reply_text(f"✅ Un post cada {h} h.",
                                        reply_markup=kb)
        return CANAL_IA

    return CANAL_IA_INPUT


# ==========================================================================
# v84 — SELECTOR DE MODELOS (botones, no escribir a ciegas)
# ==========================================================================

async def modelos_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🧠 Elegir el modelo de IA. Con botones y explicado."""
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        cat = repo.catalogo_modelos(s)
        actual = repo.get_config(s, "ia_modelo_canal", "") or "gpt-4o-mini"
        # v84 — el SUPERADMIN manda: si apagó "el dueño ve los costos", no se
        # muestran, sin importar lo que diga la config del propio negocio.
        ver_costos = (_permiso(context, "feat_ver_costos_ia")
                      and repo.costos_visibles(s))

    L = ["🧠 *Modelo de IA*", "",
         "Es el 'motor' que escribe. Tocá uno para usarlo.", ""]
    filas = []
    for clave, m in cat.items():
        marca = "✅ " if clave == actual else ""
        etiquetas = []
        if m.get("vision"):
            etiquetas.append("👁️ ve fotos")
        if m.get("sin_censura"):
            etiquetas.append("🔓 sin censura")
        if ver_costos and m.get("costo") is not None:
            etiquetas.append("gratis" if m["costo"] == 0
                             else f"US${m['costo']:.2f}/M")
        et = ("  ·  " + " · ".join(etiquetas)) if etiquetas else ""
        L.append(f"{marca}*{m['nombre']}*{et}\n   {m['desc']}")
        filas.append([InlineKeyboardButton(f"{marca}{m['nombre']}",
                                           callback_data=f"mdl:{clave}")])

    filas.append([InlineKeyboardButton("➕ Agregar otro modelo",
                                       callback_data="mdl_nuevo")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="cn:ia")])
    await q.edit_message_text("\n\n".join(L), parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return MODELO_MENU


async def modelo_elegir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: mdl:<clave>"""
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":", 1)[1]
    with context.bot_data["Session"]() as s:
        info = repo.info_modelo(s, clave)
        if not info:
            return await modelos_menu(update, context)
        repo.set_config(s, "ia_modelo_canal", clave)
    return await modelos_menu(update, context)


async def modelo_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["input_target"] = "modelo_nuevo"
    await q.edit_message_text(
        "➕ *Agregar un modelo*\n\n"
        "Andá a openrouter.ai, buscá el modelo y copiá su ID completo "
        "(el que lleva una barra).\n\n"
        "Pegalo acá tal cual. Ejemplo:\n"
        "`mistralai/mistral-large`\n\n"
        "Queda guardado para siempre y lo vas a ver en la lista.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_modelos")]]))
    return MODELO_INPUT


async def modelo_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.message.text or "").strip()
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver", callback_data="a_modelos")]])
    if "/" not in txt:
        await update.message.reply_text(
            "Un ID de OpenRouter siempre lleva una barra.\n"
            "Ej: `mistralai/mistral-large`",
            parse_mode="Markdown", reply_markup=kb)
        return MODELO_INPUT

    clave = txt.split("/")[-1].split(":")[0].lower()
    from ..ia_asistente import modelo_ve_imagenes
    with context.bot_data["Session"]() as s:
        m = repo.agregar_modelo_custom(
            s, clave, txt,
            desc="Modelo que agregaste vos.",
            vision=modelo_ve_imagenes(txt))
        if not m:
            await update.message.reply_text(
                "No pude guardarlo (¿ya existe con ese nombre?).",
                reply_markup=kb)
            return MODELO_INPUT
        repo.set_config(s, "ia_modelo_canal", clave)
    context.user_data.pop("input_target", None)
    ve = "Sí" if m["vision"] else "No"
    await update.message.reply_text(
        f"✅ Guardado *{clave}* y activado.\n"
        f"¿Ve fotos?: {ve}\n\n"
        "Si el modelo no existe en OpenRouter, la IA no va a responder: "
        "revisá el ID.",
        parse_mode="Markdown", reply_markup=kb)
    return MODELO_MENU


# ==========================================================================
# v83 — BANCO DE FOTOS: el dueño carga, la IA publica de a poco
# ==========================================================================

def _kb_etiquetas_foto(prefijo, con_libre=True):
    """v92 — Filas de botones con los momentos predefinidos (repo.ETIQUETAS_FOTO).
    Cada botón manda `{prefijo}:{clave}`. Con `con_libre`, suma 'escribir otra'
    (clave '__libre__'). Reutilizable por el etiquetado manual y el card de IA."""
    filas, fila = [], []
    for clave, label, _ in repo.ETIQUETAS_FOTO:
        fila.append(InlineKeyboardButton(label, callback_data=f"{prefijo}:{clave}"))
        if len(fila) == 2:
            filas.append(fila)
            fila = []
    if fila:
        filas.append(fila)
    if con_libre:
        filas.append([InlineKeyboardButton(
            "✍️ Escribir otra", callback_data=f"{prefijo}:__libre__")])
    return filas


async def banco_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🖼️ Banco de fotos. La IA publica lo que el dueño cargó, nunca inventa."""
    q = update.callback_query
    await q.answer()
    if (r := await _bloqueado_por_plataforma(
            update, context, "feat_canales", "Canales")) is not None:
        return r
    with context.bot_data["Session"]() as s:
        total, pend = repo.contar_fotos_banco(s)
        activo = repo.get_config(s, "foto_banco_activo", "0") == "1"
        horas = repo.get_config(s, "foto_banco_horas", "6")
        dias = repo.get_config(s, "foto_banco_dias", "0")   # v92
        reciclar = repo.get_config(s, "foto_banco_reciclar", "1") == "1"
        alternar = repo.get_config(s, "alternar_formato", "0") == "1"   # v92
        hay_key = bool(repo.get_config(s, "ia_api_key_canal", "")
                       or repo.get_config(s, "ia_api_key", ""))
        sin_etiqueta = len(repo.fotos_sin_etiqueta(s))   # v92

    # v92 — la cadencia se muestra en días si el dueño la puso en días
    try:
        _dias_n = int(dias or 0)
    except (TypeError, ValueError):
        _dias_n = 0
    cadencia_txt = (f"cada {_dias_n} día(s)" if _dias_n > 0 else f"cada {horas} h")

    lineas = [
        "🖼️ *Banco de fotos*", "",
        "Tú cargas las fotos. La IA las va publicando de a poco y le escribe "
        "a cada una un texto que le pegue, mirándola.",
        "",
        f"📸 Fotos cargadas: *{total}*  (sin publicar: {pend})",
        f"⚙️ Publicación automática: *{'ENCENDIDA' if activo else 'apagada'}*",
        f"⏱️ Una publicación: *{cadencia_txt}*",
        f"🔀 Alternar foto y texto: *{'SÍ' if alternar else 'no'}*",
        f"♻️ Volver a empezar al terminar: *{'sí' if reciclar else 'no'}*",
    ]
    if alternar:
        lineas.append("   _(va turnando: una vez foto, la otra texto; y la foto "
                      "calza con la hora del día)_")
    if not hay_key:
        lineas += ["", "⚠️ No tienes API key de IA configurada. Las fotos se "
                       "publicarán SIN texto (o con el que escribas tú a mano)."]
    if activo and total == 0:
        lineas += ["", "⚠️ Está encendida pero el banco está vacío: no va a "
                       "publicar nada hasta que cargues fotos."]

    filas = [
        [InlineKeyboardButton("➕ Cargar fotos", callback_data="banco:subir")],
        [InlineKeyboardButton("📋 Ver las fotos", callback_data="banco:lista")],
    ]
    # v92 — clasificar con IA (solo si hay fotos sin momento y hay motor de IA)
    if sin_etiqueta and hay_key:
        filas.append([InlineKeyboardButton(
            f"🤖 Que la IA les ponga momento ({sin_etiqueta} sin etiquetar)",
            callback_data="banco:clasificar")])
    filas += [
        [InlineKeyboardButton(
            "🔴 Apagar la publicación automática" if activo
            else "🟢 Encender la publicación automática",
            callback_data="banco:toggle")],
        [InlineKeyboardButton("⏱️ Cada cuántas horas",
                              callback_data="banco:horas"),
         InlineKeyboardButton("📅 O cada cuántos días",
                              callback_data="banco:dias")],
        [InlineKeyboardButton(
            "🔀 Alternar foto/texto: SÍ (tocar para separar)" if alternar
            else "🔀 Alternar foto/texto: no (tocar para activar)",
            callback_data="banco:alternar")],
        [InlineKeyboardButton(
            "♻️ Reciclar: SÍ (tocar para no repetir)" if reciclar
            else "♻️ Reciclar: NO (tocar para repetir el banco)",
            callback_data="banco:reciclar")],
        [InlineKeyboardButton("← Volver", callback_data="a_comunidad")],
    ]
    await q.edit_message_text("\n".join(lineas), parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return BANCO_MENU


async def banco_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: banco:<subir|lista|toggle|horas|reciclar>"""
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]

    if accion == "toggle":
        with context.bot_data["Session"]() as s:
            actual = repo.get_config(s, "foto_banco_activo", "0") == "1"
            repo.set_config(s, "foto_banco_activo", "0" if actual else "1")
        return await banco_menu(update, context)

    if accion == "reciclar":
        with context.bot_data["Session"]() as s:
            actual = repo.get_config(s, "foto_banco_reciclar", "1") == "1"
            repo.set_config(s, "foto_banco_reciclar", "0" if actual else "1")
        return await banco_menu(update, context)

    if accion == "alternar":   # v92
        with context.bot_data["Session"]() as s:
            actual = repo.get_config(s, "alternar_formato", "0") == "1"
            repo.set_config(s, "alternar_formato", "0" if actual else "1")
        return await banco_menu(update, context)

    if accion == "horas":
        context.user_data["input_target"] = "banco_horas"
        await q.edit_message_text(
            "⏱️ ¿Cada cuántas horas publico?\n\n"
            "Escribe un número (ej: 6 = una publicación cada 6 horas).\n"
            "_(Esto pone la cadencia en horas y borra la de días.)_",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_banco")]]))
        return BANCO_INPUT

    if accion == "dias":   # v92 — cadencia en días ("un par de veces por semana")
        context.user_data["input_target"] = "banco_dias"
        await q.edit_message_text(
            "📅 ¿Cada cuántos días publico?\n\n"
            "Escribe un número (ej: 3 = una publicación cada 3 días).\n"
            "Escribe 0 para volver a medir en horas.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_banco")]]))
        return BANCO_INPUT

    if accion == "clasificar":
        return await _clas_iniciar(update, context)

    if accion == "subir":
        context.user_data["banco_subiendo"] = True
        await q.edit_message_text(
            "📸 Mándame las fotos ahora. Puedes mandar varias de una.\n\n"
            "Si le pones *texto al pie* a una foto, eso le sirve a la IA como "
            "contexto (ej: «agenda 2026 tapa dura, ideal regalo»). Es opcional, "
            "pero es lo que hace que el texto salga bueno en vez de genérico.\n\n"
            "Cuando termines, toca ✅ Listo.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Listo", callback_data="a_banco")],
            ]))
        return BANCO_SUBIR

    if accion == "lista":
        with context.bot_data["Session"]() as s:
            fotos = repo.listar_fotos_banco(s)
        if not fotos:
            await q.edit_message_text(
                "El banco está vacío. Carga fotos primero.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("← Volver", callback_data="a_banco")]]))
            return BANCO_MENU
        filas = []
        for f in fotos[:30]:
            marca = "✅" if f.publicada else "🕓"
            ctx_txt = (f.contexto or "sin contexto")[:28]
            filas.append([InlineKeyboardButton(
                f"{marca} #{f.id} {ctx_txt}", callback_data=f"bfoto:{f.id}")])
        filas.append([InlineKeyboardButton("← Volver", callback_data="a_banco")])
        await q.edit_message_text(
            f"📋 Fotos del banco ({len(fotos)}):\n"
            "🕓 = sin publicar   ✅ = ya salió\n\n"
            "Toca una para verla o quitarla.",
            reply_markup=InlineKeyboardMarkup(filas))
        return BANCO_MENU

    return await banco_menu(update, context)


async def banco_foto_ver(update: Update, context: ContextTypes.DEFAULT_TYPE,
                         foto_id: int | None = None):
    """cb: bfoto:<id> — la ficha de una foto del banco. `foto_id` explícito
    permite re-mostrar la ficha tras guardar (sin depender de q.data)."""
    q = update.callback_query
    await q.answer()
    if foto_id is None:
        foto_id = int(q.data.split(":")[1])
    context.user_data["banco_foto_id"] = foto_id
    with context.bot_data["Session"]() as s:
        f = repo.get_foto_banco(s, foto_id)
        if not f:
            return await banco_menu(update, context)
        datos = {"contexto": f.contexto, "caption_fijo": f.caption_fijo,
                 "caption_generado": f.caption_generado,
                 "veces": f.veces_publicada or 0, "tipo": f.tipo,
                 "etiqueta": f.etiqueta}
    lineas = [f"🖼️ Foto #{foto_id}", ""]
    # v92 — momento/etiqueta de la foto (para alternar y calzar con la hora)
    lineas.append(f"🏷️ Momento: {repo.etiqueta_foto_label(datos['etiqueta'])}")
    lineas.append(f"Contexto: {datos['contexto'] or '(ninguno)'}")
    if datos["caption_fijo"]:
        lineas.append(f"Texto fijo: {datos['caption_fijo']}")
    if datos["caption_generado"]:
        lineas.append(f"Último texto de la IA: {datos['caption_generado']}")
    lineas.append(f"Veces publicada: {datos['veces']}")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏷️ Cambiar el momento",
                              callback_data="bfedit:etiqueta")],
        [InlineKeyboardButton("✏️ Cambiar el contexto",
                              callback_data="bfedit:contexto")],
        [InlineKeyboardButton("📝 Escribir el texto yo (la IA no lo toca)",
                              callback_data="bfedit:caption")],
        [InlineKeyboardButton("🗑️ Quitar del banco",
                              callback_data="bfedit:borrar")],
        [InlineKeyboardButton("← Volver", callback_data="a_banco")],
    ])
    await q.edit_message_text("\n".join(lineas), reply_markup=kb)
    return BANCO_MENU


async def banco_foto_editar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: bfedit:<contexto|caption|borrar>"""
    q = update.callback_query
    await q.answer()
    campo = q.data.split(":", 1)[1]
    foto_id = context.user_data.get("banco_foto_id")
    if not foto_id:
        return await banco_menu(update, context)

    if campo == "borrar":
        with context.bot_data["Session"]() as s:
            repo.borrar_foto_banco(s, foto_id)
        context.user_data.pop("banco_foto_id", None)
        return await banco_menu(update, context)

    # v92 — cambiar el momento/etiqueta: selector de botones (o escribir la mía)
    if campo == "etiqueta":
        filas = _kb_etiquetas_foto("bfetiq")
        filas.append([InlineKeyboardButton("← Volver", callback_data="a_banco")])
        await q.edit_message_text(
            "🏷️ ¿Qué momento es esta foto?\n"
            "Elige uno o escribe el tuyo:",
            reply_markup=InlineKeyboardMarkup(filas))
        return BANCO_MENU

    context.user_data["input_target"] = f"banco_{campo}"
    pregunta = ("✏️ Escribe el contexto de esta foto (qué es, para qué sirve, "
                "qué querés que la IA destaque):"
                if campo == "contexto" else
                "📝 Escribe el texto EXACTO que quieres que salga con esta foto.\n"
                "Si lo defines, la IA no le escribe nada.")
    await q.edit_message_text(
        pregunta,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_banco")]]))
    return BANCO_INPUT


async def banco_etiqueta_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: bfetiq:<clave> — guarda el momento de la foto actual, o pide texto
    libre si se eligió 'escribir otra'."""
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":", 1)[1]
    foto_id = context.user_data.get("banco_foto_id")
    if not foto_id:
        return await banco_menu(update, context)
    if clave == "__libre__":
        context.user_data["input_target"] = "banco_etiqueta"
        await q.edit_message_text(
            "✍️ Escribe el nombre del momento (ej: gym, playa, cumpleaños):",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="a_banco")]]))
        return BANCO_INPUT
    with context.bot_data["Session"]() as s:
        repo.actualizar_foto_banco(s, foto_id, etiqueta=clave)
    return await banco_foto_ver(update, context, foto_id)


# ---------- v92: CLASIFICAR FOTOS CON IA (la IA propone, el dueño revisa) ----------

async def _clas_iniciar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Arma la cola de fotos sin momento y arranca el card de revisión."""
    q = update.callback_query
    with context.bot_data["Session"]() as s:
        cola = repo.fotos_sin_etiqueta(s)
    if not cola:
        return await banco_menu(update, context)
    context.user_data["clas_cola"] = cola
    context.user_data["clas_hechas"] = 0
    await q.edit_message_text(
        f"🤖 Voy a mirar {len(cola)} foto(s) y proponerte un momento para cada "
        "una. Tú confirmas o corriges.\n\nAnalizando la primera…")
    return await _clas_mostrar_siguiente(q, context)


async def _clas_mostrar_siguiente(q, context: ContextTypes.DEFAULT_TYPE):
    """Toma la próxima foto de la cola, la clasifica con IA y muestra el card
    (la foto real + lo que ve la IA + el momento propuesto + botones)."""
    cola = context.user_data.get("clas_cola") or []
    if not cola:
        hechas = context.user_data.get("clas_hechas", 0)
        context.user_data.pop("clas_actual", None)
        await q.message.reply_text(
            f"✅ Listo. Le puse momento a {hechas} foto(s).",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver al banco", callback_data="a_banco")]]))
        return BANCO_MENU

    foto_id = cola.pop(0)
    context.user_data["clas_cola"] = cola
    with context.bot_data["Session"]() as s:
        f = repo.get_foto_banco(s, foto_id)
        if not f or not f.activa:
            return await _clas_mostrar_siguiente(q, context)  # saltar borradas
        file_id, tipo = f.file_id, f.tipo
        api_key = (repo.get_config(s, "ia_api_key_canal", "")
                   or repo.get_config(s, "ia_api_key", ""))
        modelo = repo.modelo_id_real(
            s, (repo.get_config(s, "ia_modelo_canal", "")
                or repo.get_config(s, "ia_modelo_default", "")))
        nombre = repo.get_config(s, "nombre_negocio", "el negocio")

    from ..ia_asistente import clasificar_foto_banco
    desc, etiqueta, uso = await clasificar_foto_banco(
        context.bot, file_id, api_key, modelo, nombre)
    if uso:
        with context.bot_data["Session"]() as s:
            repo.registrar_consumo_ia(
                s, None, uso.get("modelo") or modelo,
                prompt_tokens=uso.get("prompt_tokens", 0),
                completion_tokens=uso.get("completion_tokens", 0),
                costo_usd=uso.get("cost", 0.0), origen="clasificar_foto")
    etiqueta = etiqueta or "casual"
    context.user_data["clas_actual"] = {"foto_id": foto_id, "prop": etiqueta}
    quedan = len(context.user_data.get("clas_cola") or [])
    cap = (f"🖼️ Foto #{foto_id}\n\n"
           f"📸 La IA ve:\n{desc or '(no pudo describirla)'}\n\n"
           f"🏷️ Propuesta: {repo.etiqueta_foto_label(etiqueta)}\n\n"
           f"{'Quedan ' + str(quedan) + ' después de esta.' if quedan else 'Es la última.'}")
    botones = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar", callback_data="bclas:ok")],
        [InlineKeyboardButton("✏️ Editar", callback_data="bclas:edit"),
         InlineKeyboardButton("⏭️ Saltar", callback_data="bclas:skip")],
        [InlineKeyboardButton("🛑 Terminar", callback_data="bclas:stop")],
    ])
    try:
        if tipo == "video":
            await q.message.reply_video(file_id, caption=cap, reply_markup=botones)
        else:
            await q.message.reply_photo(file_id, caption=cap, reply_markup=botones)
    except Exception:
        # si el file_id no se pudo re-enviar, igual mostramos el card en texto
        await q.message.reply_text(cap, reply_markup=botones)
    return BANCO_MENU


async def banco_clas_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: bclas:<ok|edit|skip|stop|next> — botones del card de clasificación."""
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]
    actual = context.user_data.get("clas_actual") or {}
    foto_id = actual.get("foto_id")

    if accion == "stop":
        context.user_data.pop("clas_cola", None)
        context.user_data.pop("clas_actual", None)
        hechas = context.user_data.get("clas_hechas", 0)
        await q.message.reply_text(
            f"🛑 Frené. Alcancé a etiquetar {hechas} foto(s).",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver al banco", callback_data="a_banco")]]))
        return BANCO_MENU

    if accion == "ok" and foto_id:
        with context.bot_data["Session"]() as s:
            repo.actualizar_foto_banco(s, foto_id, etiqueta=actual.get("prop"))
        context.user_data["clas_hechas"] = context.user_data.get("clas_hechas", 0) + 1
        return await _clas_mostrar_siguiente(q, context)

    if accion == "skip":
        return await _clas_mostrar_siguiente(q, context)

    if accion == "next":
        return await _clas_mostrar_siguiente(q, context)

    if accion == "edit":
        filas = _kb_etiquetas_foto("bclset")
        await q.message.reply_text(
            "🏷️ Elige el momento correcto para esta foto:",
            reply_markup=InlineKeyboardMarkup(filas))
        return BANCO_MENU

    return await _clas_mostrar_siguiente(q, context)


async def banco_clas_etiqueta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """cb: bclset:<clave> — el dueño corrigió el momento propuesto por la IA."""
    q = update.callback_query
    await q.answer()
    clave = q.data.split(":", 1)[1]
    actual = context.user_data.get("clas_actual") or {}
    foto_id = actual.get("foto_id")
    if clave == "__libre__":
        context.user_data["input_target"] = "clas_libre"
        await q.edit_message_text(
            "✍️ Escribe el momento (ej: gym, playa, cumpleaños):")
        return BANCO_INPUT
    if foto_id:
        with context.bot_data["Session"]() as s:
            repo.actualizar_foto_banco(s, foto_id, etiqueta=clave)
        context.user_data["clas_hechas"] = context.user_data.get("clas_hechas", 0) + 1
    return await _clas_mostrar_siguiente(q, context)


async def banco_recibir_foto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe las fotos que el dueño manda al banco."""
    msg = update.message
    if not context.user_data.get("banco_subiendo"):
        return BANCO_SUBIR

    file_id = None
    tipo = "foto"
    if msg.photo:
        file_id = msg.photo[-1].file_id     # la mejor resolución
    elif msg.video:
        file_id = msg.video.file_id
        tipo = "video"
    elif msg.document:
        file_id = msg.document.file_id
    if not file_id:
        await msg.reply_text("Mándame una foto o un video.")
        return BANCO_SUBIR

    contexto = (msg.caption or "").strip() or None
    with context.bot_data["Session"]() as s:
        repo.agregar_foto_banco(s, file_id, tipo=tipo, contexto=contexto)
        total, pend = repo.contar_fotos_banco(s)

    await msg.reply_text(
        f"✅ Guardada. El banco tiene {total} (sin publicar: {pend}).",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Listo", callback_data="a_banco")]]))
    return BANCO_SUBIR


async def banco_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Texto del panel del banco: horas, contexto, caption fijo."""
    txt = update.message.text.strip()
    target = context.user_data.get("input_target")
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver", callback_data="a_banco")]])

    if target == "banco_horas":
        try:
            horas = int(txt)
            if not (1 <= horas <= 168):
                raise ValueError()
        except ValueError:
            await update.message.reply_text(
                "Escribe un número entre 1 y 168 (una semana).", reply_markup=kb)
            return BANCO_INPUT
        with context.bot_data["Session"]() as s:
            repo.set_config(s, "foto_banco_horas", str(horas))
            repo.set_config(s, "foto_banco_dias", "0")   # v92 — horas manda
        context.user_data.pop("input_target", None)
        await update.message.reply_text(
            f"✅ Listo: una publicación cada {horas} h.", reply_markup=kb)
        return BANCO_MENU

    if target == "banco_dias":   # v92 — cadencia en días
        try:
            d = int(txt)
            if not (0 <= d <= 30):
                raise ValueError()
        except ValueError:
            await update.message.reply_text(
                "Escribe un número entre 0 y 30 (0 = volver a horas).",
                reply_markup=kb)
            return BANCO_INPUT
        with context.bot_data["Session"]() as s:
            repo.set_config(s, "foto_banco_dias", str(d))
        context.user_data.pop("input_target", None)
        msg = (f"✅ Listo: una publicación cada {d} día(s)." if d > 0
               else "✅ Listo: vuelvo a medir la cadencia en horas.")
        await update.message.reply_text(msg, reply_markup=kb)
        return BANCO_MENU

    foto_id = context.user_data.get("banco_foto_id")
    if target in ("banco_contexto", "banco_caption") and foto_id:
        campo = ("contexto" if target == "banco_contexto" else "caption_fijo")
        with context.bot_data["Session"]() as s:
            repo.actualizar_foto_banco(s, foto_id, **{campo: txt})
        context.user_data.pop("input_target", None)
        await update.message.reply_text("✅ Guardado.", reply_markup=kb)
        return BANCO_MENU

    # v92 — momento/etiqueta escrito a mano (texto libre)
    if target == "banco_etiqueta" and foto_id:
        with context.bot_data["Session"]() as s:
            repo.actualizar_foto_banco(s, foto_id, etiqueta=(txt[:40] or None))
        context.user_data.pop("input_target", None)
        await update.message.reply_text("✅ Momento guardado.", reply_markup=kb)
        return BANCO_MENU

    # v92 — momento libre dentro del flujo de clasificación con IA
    if target == "clas_libre":
        actual = context.user_data.get("clas_actual") or {}
        clas_foto = actual.get("foto_id")
        if clas_foto:
            with context.bot_data["Session"]() as s:
                repo.actualizar_foto_banco(
                    s, clas_foto, etiqueta=(txt[:40] or None))
            context.user_data["clas_hechas"] = \
                context.user_data.get("clas_hechas", 0) + 1
        context.user_data.pop("input_target", None)
        await update.message.reply_text(
            "✅ Guardado.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("▶️ Seguir", callback_data="bclas:next"),
                InlineKeyboardButton("← Terminar", callback_data="a_banco")]]))
        return BANCO_MENU

    return BANCO_INPUT


# ==========================================================================
# v83 — FECHAS CLAVE (lo que hace la IA multirubro de verdad)
# ==========================================================================

async def fechas_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """📅 Fechas clave: Día del Padre, Navidad, lo que le importe al negocio."""
    q = update.callback_query
    await q.answer()
    with context.bot_data["Session"]() as s:
        fechas = repo.listar_fechas_clave(s)
        cercanas = repo.fechas_clave_cercanas(s)

    lineas = [
        "📅 *Fechas clave*", "",
        "La IA no sabe sola qué fechas le importan a TU negocio. Acá se las "
        "dices, y cuando se acercan, empuja lo que le pediste.", "",
    ]
    if cercanas:
        lineas.append("🔥 *Se vienen:*")
        for nombre, dias, _e in cercanas:
            cuando = ("HOY" if dias == 0 else
                      "mañana" if dias == 1 else f"en {dias} días")
            lineas.append(f"  • {nombre} — {cuando}")
        lineas.append("")
    if fechas:
        lineas.append("Tus fechas:")
        for f in fechas:
            lineas.append(f"  • {f.nombre} — {f.dia:02d}/{f.mes:02d}")
    else:
        lineas.append("Aún no cargas ninguna.")

    filas = [[InlineKeyboardButton("➕ Agregar una fecha",
                                   callback_data="fecha:nueva")]]
    for f in fechas[:15]:
        filas.append([InlineKeyboardButton(
            f"🗑️ {f.nombre} ({f.dia:02d}/{f.mes:02d})",
            callback_data=f"fechadel:{f.id}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="a_comunidad")])

    await q.edit_message_text("\n".join(lineas), parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return FECHAS_MENU


async def fecha_nueva(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["input_target"] = "fecha_nueva"
    await q.edit_message_text(
        "📅 Escribe la fecha en UNA línea:\n\n"
        "`nombre | día/mes | qué empujar`\n\n"
        "Ejemplos:\n"
        "`Día del Padre | 15/6 | las agendas de tapa dura, ideal para regalo`\n"
        "`Navidad | 25/12 | los packs de regalo`",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="a_fechas")]]))
    return FECHAS_INPUT


async def fecha_borrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    fid = int(q.data.split(":")[1])
    with context.bot_data["Session"]() as s:
        repo.borrar_fecha_clave(s, fid)
    return await fechas_menu(update, context)


async def fecha_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver", callback_data="a_fechas")]])
    partes = [p.strip() for p in txt.split("|")]
    if len(partes) < 2:
        await update.message.reply_text(
            "Formato: `nombre | día/mes | qué empujar`\n"
            "Ej: `Día del Padre | 15/6 | las agendas de regalo`",
            parse_mode="Markdown", reply_markup=kb)
        return FECHAS_INPUT
    nombre = partes[0]
    try:
        d, m = partes[1].replace("-", "/").split("/")[:2]
        dia, mes = int(d), int(m)
        if not (1 <= dia <= 31 and 1 <= mes <= 12):
            raise ValueError()
    except ValueError:
        await update.message.reply_text(
            "La fecha va como día/mes. Ej: `15/6`",
            parse_mode="Markdown", reply_markup=kb)
        return FECHAS_INPUT
    enfasis = partes[2] if len(partes) > 2 else None

    with context.bot_data["Session"]() as s:
        fc = repo.crear_fecha_clave(s, nombre, dia, mes, enfasis=enfasis)
    context.user_data.pop("input_target", None)
    if not fc:
        await update.message.reply_text("No pude guardarla. Revisa la fecha.",
                                        reply_markup=kb)
        return FECHAS_INPUT
    await update.message.reply_text(
        f"✅ Guardada: *{fc.nombre}* — {fc.dia:02d}/{fc.mes:02d}\n"
        f"La IA la va a tener en cuenta desde {fc.dias_antes} días antes.",
        parse_mode="Markdown", reply_markup=kb)
    return FECHAS_MENU


async def cupones_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if (r := await _bloqueado_por_plataforma(
            update, context, "feat_cupones", "Cupones de descuento")) is not None:
        return r
    with context.bot_data["Session"]() as s:
        cupones = repo.listar_cupones(s)
    lineas = ["🎟️ Cupones de descuento", ""]
    filas = []
    for c in cupones[:20]:
        estado = "🟢" if c.activo else "🔴"
        det = f"{c.valor}%" if c.tipo == "porcentaje" else fmt_clp(c.valor, _pais(context))
        usos = f"{c.usos or 0}/{c.usos_max}" if c.usos_max else f"{c.usos or 0}"
        filas.append([InlineKeyboardButton(
            f"{estado} {c.codigo} — {det} (usos {usos})",
            callback_data=f"cup:ver:{c.id}")])
    if not cupones:
        lineas.append("Aún no tienes cupones. Crea el primero:")
    filas.append([InlineKeyboardButton("➕ Nuevo cupón", callback_data="cup:nuevo")])
    filas.append([InlineKeyboardButton("← Volver a Mi catálogo", callback_data="a_catalogo")])
    await q.edit_message_text("\n".join(lineas),
                              reply_markup=InlineKeyboardMarkup(filas))
    return CUP_LISTA


async def cupon_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v82 — wizard: CÓDIGO → TIPO → VALOR → USOS → DÍAS (sin memorizar formato).

    Antes era una línea de texto con síntax rígida. Un error y vuelta a empezar.
    Ahora cada paso es un botón o texto libre, sin confusión.
    """
    q = update.callback_query
    await q.answer()
    context.user_data["wizard_cupon"] = {}
    context.user_data["prod_campo"] = "cup_codigo"
    await q.edit_message_text("¿Cuál es el código del cupón? (ej: PROMO10)")
    return CUP_INPUT


async def cupon_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v82 — wizard paso a paso: código → tipo → valor → usos → días."""
    from datetime import datetime, timezone, timedelta
    txt = update.message.text.strip()
    wiz = context.user_data.get("wizard_cupon", {})
    campo = context.user_data.get("prod_campo")
    kb_volver = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Cancelar", callback_data="a_cupones")]])

    # paso 1: código
    if campo == "cup_codigo":
        codigo = txt.upper()
        if not codigo or len(codigo) > 30:
            await update.message.reply_text(
                "El código debe tener 1-30 caracteres.", reply_markup=kb_volver)
            return CUP_INPUT
        with context.bot_data["Session"]() as s:
            existe = repo.get_cupon_por_codigo(s, codigo)
        if existe:
            await update.message.reply_text(
                f"⚠️ El código *{codigo}* ya existe. Elige otro.",
                parse_mode="Markdown", reply_markup=kb_volver)
            return CUP_INPUT
        wiz["codigo"] = codigo
        context.user_data["prod_campo"] = "cup_tipo"
        await update.message.reply_text(
            f"✅ Código: *{codigo}*\n\n¿Qué tipo de descuento?",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📊 Porcentaje (%)",
                                      callback_data="ctipo:%")],
                [InlineKeyboardButton("💵 Monto fijo ($)",
                                      callback_data="ctipo:$")],
            ]))
        return CUP_TIPO

    # paso 2: tipo → se maneja como callback (ver cupon_tipo_elegir)

    # paso 3: valor
    if campo == "cup_valor":
        tipo = wiz.get("tipo")
        _pp = _pais(context)
        try:
            if tipo == "porcentaje":
                valor = int(txt)
                if not (1 <= valor <= 100):
                    raise ValueError("1-100")
            else:  # monto
                valor = moneda.parse(txt, _pp)
                if valor is None or valor <= 0:
                    raise ValueError("monto positivo")
        except ValueError:
            msg = ("El porcentaje va de 1 a 100" if tipo == "porcentaje"
                   else f"Escribe un monto positivo (ej: {moneda.ejemplo_input(_pp)})")
            await update.message.reply_text(msg, reply_markup=kb_volver)
            return CUP_INPUT
        wiz["valor"] = valor
        context.user_data["prod_campo"] = "cup_usos"
        det = f"{valor}%" if tipo == "porcentaje" else fmt_clp(valor, _pp)
        # v82 — OJO: acá NO se puede decir "déjalo vacío". Telegram no deja
        # mandar un mensaje vacío: el admin quedaría trabado sin forma de
        # decir "ilimitado". Va un botón.
        await update.message.reply_text(
            f"✅ Valor: {det}\n\n"
            "🔢 ¿Cuántas veces se puede usar en total?\n"
            "Escribe un número, o toca el botón.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("♾️ Usos ilimitados",
                                      callback_data="cupsalta:usos")],
                [InlineKeyboardButton("← Cancelar", callback_data="a_cupones")],
            ]))
        return CUP_INPUT

    # paso 4: usos
    if campo == "cup_usos":
        if txt.strip().lower() in ("", "ilimitado", "sin límite"):
            usos_max = None
        else:
            try:
                usos_max = int(txt)
                if usos_max <= 0:
                    raise ValueError()
            except ValueError:
                await update.message.reply_text(
                    "Escribe un número positivo o déjalo vacío.",
                    reply_markup=kb_volver)
                return CUP_INPUT
        wiz["usos_max"] = usos_max
        context.user_data["prod_campo"] = "cup_dias"
        usos_txt = f"{usos_max} usos" if usos_max else "ilimitados"
        await update.message.reply_text(
            f"✅ Usos: {usos_txt}\n\n"
            "📅 ¿En cuántos días vence?\n"
            "Escribe un número, o toca el botón.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("♾️ No vence nunca",
                                      callback_data="cupsalta:dias")],
                [InlineKeyboardButton("← Cancelar", callback_data="a_cupones")],
            ]))
        return CUP_INPUT

    # paso 5: días
    if campo == "cup_dias":
        if txt.strip().lower() in ("", "nunca", "no vence"):
            dias = None
            vence = None
        else:
            try:
                dias = int(txt)
                if dias <= 0:
                    raise ValueError()
                vence = datetime.now(timezone.utc) + timedelta(days=dias)
            except ValueError:
                await update.message.reply_text(
                    "Escribe un número positivo o déjalo vacío.",
                    reply_markup=kb_volver)
                return CUP_INPUT
        wiz["dias"] = dias
        return await _crear_cupon_final(update, context, wiz)

    return CUP_INPUT


async def _crear_cupon_final(update, context, wiz):
    """v82 — cierra el wizard: crea el cupón y muestra el resumen.

    Vive aparte porque se llega acá por DOS caminos: escribiendo los días, o
    tocando "♾️ No vence nunca" (que es un callback, no un mensaje).
    """
    from datetime import datetime, timezone, timedelta
    kb_volver = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver a cupones", callback_data="a_cupones")]])

    codigo = wiz["codigo"]
    tipo = wiz["tipo"]          # ya viene normalizado desde cupon_tipo_elegir
    valor = wiz["valor"]
    usos_max = wiz.get("usos_max")
    dias = wiz.get("dias")
    vence = (datetime.now(timezone.utc) + timedelta(days=dias)) if dias else None

    with context.bot_data["Session"]() as s:
        c = repo.crear_cupon(s, codigo, tipo, valor, usos_max, vence)
    if not c:
        _msg = "⚠️ Ese código ya existe. Prueba con otro."
        if update.callback_query:
            await update.callback_query.edit_message_text(
                _msg, reply_markup=kb_volver)
        else:
            await update.message.reply_text(_msg, reply_markup=kb_volver)
        return CUP_LISTA

    context.user_data.pop("wizard_cupon", None)
    context.user_data.pop("prod_campo", None)

    det = f"{valor}%" if tipo == "porcentaje" else fmt_clp(valor, _pais(context))
    extra = []
    extra.append(f"máx {usos_max} usos" if usos_max else "usos ilimitados")
    extra.append(f"vence en {dias} día(s)" if dias else "no vence")
    texto = (f"✅ Cupón *{c.codigo}* creado: {det}\n"
             f"({', '.join(extra)})\n\n"
             "Tus clientes lo escriben en el checkout con 🎟️ Tengo un cupón.")
    if update.callback_query:
        await update.callback_query.edit_message_text(
            texto, parse_mode="Markdown", reply_markup=kb_volver)
    else:
        await update.message.reply_text(
            texto, parse_mode="Markdown", reply_markup=kb_volver)
    return CUP_LISTA


async def cupon_saltar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v82 — "♾️ Usos ilimitados" / "♾️ No vence nunca". cb: cupsalta:<usos|dias>

    Existe porque Telegram NO deja mandar un mensaje vacío: sin este botón, el
    admin no tendría forma de decir "sin límite" y quedaría trabado en el paso.
    """
    q = update.callback_query
    await q.answer()
    wiz = context.user_data.get("wizard_cupon")
    if not wiz:
        return await cupones_menu(update, context)
    cual = q.data.split(":")[1]

    if cual == "usos":
        wiz["usos_max"] = None
        context.user_data["prod_campo"] = "cup_dias"
        await q.edit_message_text(
            "✅ Usos: ilimitados\n\n"
            "📅 ¿En cuántos días vence?\n"
            "Escribe un número, o toca el botón.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("♾️ No vence nunca",
                                      callback_data="cupsalta:dias")],
                [InlineKeyboardButton("← Cancelar", callback_data="a_cupones")],
            ]))
        return CUP_INPUT

    # cual == "dias": no vence -> cerrar
    wiz["dias"] = None
    return await _crear_cupon_final(update, context, wiz)


async def cupon_tipo_elegir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """v82 — elegir el tipo de cupón: % o monto fijo."""
    q = update.callback_query
    await q.answer()
    # v82 — se guarda YA NORMALIZADO. Tener "%" acá y comparar contra
    # "porcentaje" más abajo hacía que un % se parseara como MONTO: un cupón
    # de 150% pasaba el control de 1-100 sin chistar.
    tipo = "porcentaje" if q.data.split(":")[1] == "%" else "monto"
    context.user_data["wizard_cupon"]["tipo"] = tipo
    context.user_data["prod_campo"] = "cup_valor"
    _pp = _pais(context)
    if tipo == "porcentaje":
        await q.edit_message_text(
            "✅ Tipo: Porcentaje\n\n¿Cuánto descuento? (1-100)")
    else:
        ej = moneda.ejemplo_input(_pp)
        await q.edit_message_text(
            f"✅ Tipo: Monto fijo\n\n"
            f"¿Cuál es el monto? (ej: {ej})")
    return CUP_INPUT


async def cupon_ver(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cup_id = int(q.data.split(":")[2])
    context.user_data["cupon_id"] = cup_id
    with context.bot_data["Session"]() as s:
        c = repo.get_cupon(s, cup_id)
    if not c:
        return await cupones_menu(update, context)
    det = f"{c.valor}%" if c.tipo == "porcentaje" else fmt_clp(c.valor, _pais(context))
    vence = c.vence.strftime("%d/%m/%Y %H:%M") + " UTC" if c.vence else "no vence"
    usos = f"{c.usos or 0} de {c.usos_max}" if c.usos_max else f"{c.usos or 0} (sin tope)"
    txt = (f"🎟️ Cupón {c.codigo}\n\n"
           f"Descuento: {det}\n"
           f"Usos: {usos}\n"
           f"Vencimiento: {vence}\n"
           f"Estado: {'🟢 activo' if c.activo else '🔴 apagado'}")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔴 Apagar" if c.activo else "🟢 Encender",
                              callback_data="cup:toggle")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="cup:borrar")],
        [InlineKeyboardButton("← Volver", callback_data="a_cupones")],
    ])
    await q.edit_message_text(txt, reply_markup=kb)
    return CUP_LISTA


async def cupon_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    cup_id = context.user_data.get("cupon_id")
    with context.bot_data["Session"]() as s:
        if accion == "toggle" and cup_id:
            repo.toggle_cupon(s, cup_id)
        elif accion == "borrar" and cup_id:
            repo.borrar_cupon(s, cup_id)
            context.user_data.pop("cupon_id", None)
    return await cupones_menu(update, context)


# ---------- DIFUSIÓN A CLIENTES (v44) ----------
#
# El dueño manda UN mensaje a TODOS sus clientes (los user_ids de SU BD,
# aislamiento intacto). Con confirmación previa y envío espaciado para no
# chocar con los límites de Telegram. Feature estándar de bots de tienda.

async def bcast_pedir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if (r := await _bloqueado_por_plataforma(
            update, context, "feat_canales", "Difusión y canales")) is not None:
        return r
    with context.bot_data["Session"]() as s:
        n = len(repo.listar_ids_usuarios(s))
    await q.edit_message_text(
        f"📣 Difusión a tus clientes ({n} registrados).\n\n"
        "Escribe el mensaje que quieres enviarles. Antes de mandarlo te voy a "
        "pedir confirmación.\n\n(Para cancelar, /admin)")
    return BCAST_INPUT


async def bcast_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (update.message.text or "").strip()
    if not texto:
        await update.message.reply_text("El mensaje no puede ir vacío. Escríbelo:")
        return BCAST_INPUT
    context.user_data["bcast_texto"] = texto
    with context.bot_data["Session"]() as s:
        n = len(repo.listar_ids_usuarios(s))
    await update.message.reply_text(
        f"Vas a enviar esto a {n} cliente(s):\n\n———\n{texto}\n———\n\n¿Confirmas?",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Sí, enviar", callback_data="bcast:si")],
            [InlineKeyboardButton("❌ No, cancelar", callback_data="bcast:no")],
        ]))
    return BCAST_INPUT


async def bcast_confirmar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data.split(":")[1] != "si":
        context.user_data.pop("bcast_texto", None)
        await q.edit_message_text("Difusión cancelada.")
        return await _mostrar_menu(update, context)
    texto = context.user_data.pop("bcast_texto", "")
    if not texto:
        await q.edit_message_text("No había mensaje que enviar.")
        return await _mostrar_menu(update, context)
    with context.bot_data["Session"]() as s:
        ids = repo.listar_ids_usuarios(s)
    admin_id = context.bot_data.get("admin_id")
    await q.edit_message_text(f"📤 Enviando a {len(ids)} cliente(s)…")
    ok, mal = 0, 0
    for uid in ids:
        if admin_id and uid == admin_id:
            continue  # el dueño no se auto-spamea
        try:
            await context.bot.send_message(chat_id=uid, text=texto)
            ok += 1
        except Exception:
            mal += 1  # bloqueó al bot / chat borrado: se sigue con el resto
        await asyncio.sleep(0.05)  # espaciado: ~20 msg/s, dentro del límite de TG
    await q.message.reply_text(
        f"📣 Difusión terminada.\n✅ Entregados: {ok}\n"
        f"🚫 No entregados (bloquearon el bot u otro error): {mal}")
    return await _mostrar_menu(update, context)


# ---------- EXPORTAR EXCEL (v44) ----------
#
# Genera un .xlsx con dos hojas (Pedidos y Clientes) y lo manda al chat del
# dueño. Usa openpyxl (ya estaba en requirements para el importador futuro).

def _generar_excel_negocio(s, nombre_negocio, pais=None):
    """Crea el .xlsx en un archivo temporal y devuelve su ruta."""
    import tempfile
    from openpyxl import Workbook

    wb = Workbook()

    ws = wb.active
    ws.title = "Pedidos"
    from .. import moneda as _M
    _mon = _M.nombre_moneda(pais or _M.PAIS_DEFAULT)
    ws.append(["ID", "Fecha (UTC)", "Estado", f"Total {_mon}", "Cliente ID",
               "Cliente", "Items", "Cupón"])
    for p in repo.listar_pedidos_por_estado(s):  # todos los estados
        dc = p.datos_cliente or {}
        items = "; ".join(
            f"{it.get('nombre','?')} x{it.get('cantidad',1)}"
            for it in (p.items_json or []))
        ws.append([p.id,
                   p.created_at.strftime("%Y-%m-%d %H:%M") if p.created_at else "",
                   p.estado, p.precio_total or 0, p.user_id,
                   dc.get("nombre") or "", items, dc.get("cupon") or ""])

    ws2 = wb.create_sheet("Clientes")
    ws2.append(["ID", "Nombre", "Username", "Pedidos pagados",
                f"Total gastado {_mon}"])
    for c in repo.listar_clientes(s, limite=10000):
        ws2.append([c["user_id"], c["nombre"], c["username"] or "",
                    c["n_pedidos"], c["total"]])

    tmp = tempfile.NamedTemporaryFile(
        prefix="export_", suffix=".xlsx", delete=False)
    tmp.close()
    wb.save(tmp.name)
    return tmp.name


async def exportar_excel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import os as _os
    q = update.callback_query
    await q.answer("Generando Excel…")
    nombre = context.bot_data.get("nombre", "negocio")
    try:
        with context.bot_data["Session"]() as s:
            ruta = _generar_excel_negocio(s, nombre, _pais(context))
        with open(ruta, "rb") as f:
            await context.bot.send_document(
                chat_id=q.message.chat_id, document=f,
                filename=f"{nombre}_pedidos_clientes.xlsx",
                caption="📤 Export de pedidos y clientes (Excel).")
        _os.unlink(ruta)
    except Exception as e:
        await q.message.reply_text(f"⚠️ No se pudo generar el Excel: {e}")
    return MENU


# ---------- IMPORTAR PRODUCTOS DESDE EXCEL (v56) ----------
#
# Lo primero que frena a un dueño nuevo: cargar 200 productos a mano. Con esto
# baja una plantilla, la llena en Excel y la sube. Toda la lógica de parseo y
# validación vive en repo.py (funciones puras, probadas en el smoke test);
# acá solo se lee el archivo y se conversa con el dueño.

def _generar_plantilla_import(pais=None):
    """Crea el .xlsx de ejemplo que el dueño descarga, llena y vuelve a subir."""
    import tempfile
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Productos"

    encabezados = ["nombre", "categoria", "precio", "descripcion", "stock",
                   "oculto", "envio"]
    ws.append(encabezados)
    for celda in ws[1]:
        celda.font = Font(bold=True)

    # ejemplos reales: muestran categoría anidada, stock ilimitado y precio 0.
    # v74 — los precios de ejemplo van en la moneda del negocio: a un mexicano
    # mostrarle "15990" como ejemplo de precio no le dice nada.
    from .. import moneda as _M
    _p = pais or _M.PAIS_DEFAULT
    _ej = (15990, 18990, 2990) if _M.decimales(_p) == 0 else (1999, 2499, 499)
    ws.append(["Agenda 2026 A5", "Agendas > 2026", _M.fmt(_ej[0], _p),
               "Tapa dura, 200 hojas", 25, "", "si"])
    ws.append(["Agenda 2026 A4", "Agendas > 2026", _M.fmt(_ej[1], _p),
               "Tapa dura, formato grande", "", "", "si"])
    ws.append(["Sticker pack invierno", "Stickers", _M.fmt(_ej[2], _p),
               "10 stickers troquelados", 100, "", "si"])
    ws.append(["Curso en PDF", "Digitales", _M.fmt(_ej[1], _p),
               "Se entrega solo, no se envía", "", "", ""])
    ws.append(["Producto en preparación", "Stickers", 0,
               "Precio 0 = no lo ven los clientes", "", "si", ""])

    anchos = {"A": 28, "B": 26, "C": 10, "D": 38, "E": 8, "F": 8, "G": 8}
    for col, ancho in anchos.items():
        ws.column_dimensions[col].width = ancho

    ws2 = wb.create_sheet("Instrucciones")
    for linea in [
        ["Cómo llenar esta planilla"],
        [""],
        ["nombre", "OBLIGATORIO. El nombre del producto."],
        ["categoria", "OBLIGATORIO. Usa > para anidar: Agendas > 2026 > A5"],
        ["", f"Se crean solas si no existen. Máximo {repo.MAX_NIVELES} niveles."],
        ["precio", f"OBLIGATORIO. Solo números: "
                   f"{_M.ejemplo_input(_p)}. Precio 0 = producto oculto."],
        ["descripcion", "Opcional. Lo que el cliente lee al abrir el producto."],
        ["stock", "Opcional. Vacío = ilimitado. 0 = agotado."],
        ["oculto", "Opcional. Escribe 'si' para que el cliente no lo vea."],
        ["envio", "Opcional. Escribe 'si' si es un producto FÍSICO que hay que"],
        ["", "despachar. El bot le va a pedir la dirección al cliente."],
        ["", "Vacío = digital (no pide dirección)."],
        [""],
        ["Si vuelves a subir la planilla, los productos que ya existen"],
        ["(mismo nombre, misma categoría) se ACTUALIZAN en vez de duplicarse."],
        ["Sirve para cambiar precios en masa: editas el Excel y lo subes."],
    ]:
        ws2.append(linea)
    ws2.column_dimensions["A"].width = 16
    ws2.column_dimensions["B"].width = 70

    tmp = tempfile.NamedTemporaryFile(
        prefix="plantilla_", suffix=".xlsx", delete=False)
    tmp.close()
    wb.save(tmp.name)
    return tmp.name


def _leer_xlsx(ruta):
    """
    Abre el .xlsx y devuelve (encabezados, filas). Solo lee la PRIMERA hoja.
    read_only + values_only: una planilla grande no se come la memoria.
    """
    from openpyxl import load_workbook
    wb = load_workbook(ruta, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        filas = [list(f) for f in ws.iter_rows(values_only=True)]
    finally:
        wb.close()
    if not filas:
        return [], []
    return filas[0], filas[1:]


def _kb_import():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📄 Descargar plantilla",
                              callback_data="imp:plantilla")],
        [InlineKeyboardButton("← Volver", callback_data="a_menu")],
    ])


async def importar_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data.pop("imp_analisis", None)
    await q.edit_message_text(
        "📥 *Importar productos desde Excel*\n\n"
        "Sirve para cargar (o actualizar) muchos productos de una vez.\n\n"
        "1️⃣ Descarga la plantilla.\n"
        "2️⃣ Llénala en Excel con tus productos.\n"
        "3️⃣ Súbela acá como archivo.\n\n"
        "Los productos que ya existan (mismo nombre y categoría) se "
        "*actualizan*, no se duplican: puedes usar esto para cambiar "
        "precios en masa.",
        reply_markup=_kb_import(), parse_mode="Markdown")
    return IMPORT_ESPERA


async def importar_plantilla(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import os as _os
    q = update.callback_query
    await q.answer("Generando plantilla…")
    try:
        ruta = _generar_plantilla_import(_pais(context))
        with open(ruta, "rb") as f:
            await context.bot.send_document(
                chat_id=q.message.chat_id, document=f,
                filename="plantilla_productos.xlsx",
                caption="📄 Llénala y súbela acá mismo como archivo.")
        _os.unlink(ruta)
    except Exception as e:
        log.warning("no se pudo generar la plantilla: %s", e)
        await q.message.reply_text(f"⚠️ No pude generar la plantilla: {e}")
    return IMPORT_ESPERA


async def importar_archivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el .xlsx, lo analiza y pide confirmación ANTES de escribir nada."""
    import os as _os, tempfile
    msg = update.message
    doc = msg.document if msg else None
    if doc is None:
        await msg.reply_text("Necesito el archivo .xlsx (súbelo como *archivo*, "
                             "no como foto).", parse_mode="Markdown")
        return IMPORT_ESPERA

    nombre = (doc.file_name or "").lower()
    if not nombre.endswith((".xlsx", ".xlsm")):
        await msg.reply_text(
            "Ese archivo no es un Excel (.xlsx). Descarga la plantilla, "
            "llénala y súbela.", reply_markup=_kb_import())
        return IMPORT_ESPERA
    if (doc.file_size or 0) > 5 * 1024 * 1024:
        await msg.reply_text("El archivo pesa más de 5 MB. Deja solo la hoja de "
                             "productos (sin imágenes) y vuelve a subirlo.",
                             reply_markup=_kb_import())
        return IMPORT_ESPERA

    await msg.reply_text("📥 Leyendo tu planilla…")
    tmp = tempfile.NamedTemporaryFile(prefix="import_", suffix=".xlsx",
                                      delete=False)
    tmp.close()
    try:
        f = await context.bot.get_file(doc.file_id)
        await f.download_to_drive(tmp.name)
        encabezados, filas = _leer_xlsx(tmp.name)
    except Exception as e:
        log.warning("no se pudo leer el xlsx: %s", e)
        await msg.reply_text(
            f"⚠️ No pude abrir ese archivo: {e}\n\n"
            "Asegúrate de guardarlo como .xlsx desde Excel.",
            reply_markup=_kb_import())
        return IMPORT_ESPERA
    finally:
        try:
            _os.unlink(tmp.name)
        except OSError:
            pass

    analisis = repo.analizar_planilla(encabezados, filas, _pais(context))

    if analisis["faltantes"]:
        await msg.reply_text(repo.resumen_importacion(analisis),
                             reply_markup=_kb_import(), parse_mode="Markdown")
        return IMPORT_ESPERA

    if not analisis["productos"]:
        texto = repo.resumen_importacion(analisis)
        await msg.reply_text(
            "😕 No encontré ni un producto válido en la planilla.\n\n" + texto,
            reply_markup=_kb_import(), parse_mode="Markdown")
        return IMPORT_ESPERA

    # nada se escribe todavía: el dueño confirma primero
    context.user_data["imp_analisis"] = analisis
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"✅ Importar {len(analisis['productos'])} producto(s)",
            callback_data="imp:confirmar")],
        [InlineKeyboardButton("✖️ Cancelar", callback_data="a_menu")],
    ])
    await msg.reply_text(repo.resumen_importacion(analisis),
                         reply_markup=kb, parse_mode="Markdown")
    return IMPORT_CONFIRMA


async def importar_confirmar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer("Importando…")
    analisis = context.user_data.pop("imp_analisis", None)
    if not analisis or not analisis.get("productos"):
        await q.edit_message_text(
            "Se perdió la planilla. Vuelve a subirla.",
            reply_markup=_kb_import())
        return IMPORT_ESPERA
    try:
        with context.bot_data["Session"]() as s:
            resultado = repo.importar_productos(s, analisis["productos"])
    except Exception as e:
        log.warning("falló la importación: %s", e)
        await q.edit_message_text(f"⚠️ Falló la importación: {e}",
                                  reply_markup=_kb_import())
        return IMPORT_ESPERA

    await q.edit_message_text(
        repo.resumen_importacion(analisis, resultado),
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📦 Ver mis productos", callback_data="a_prods")],
            [InlineKeyboardButton("← Menú", callback_data="a_menu")],
        ]),
        parse_mode="Markdown")
    return MENU


# ---------- MEMBRESÍA PAGA DE GRUPO (v57) ----------
#
# "Paga $10.000 al mes para estar en mi grupo." Se amarra un plan a un grupo:
# quien compra ese plan entra, y al vencer sale solo.

async def splan_grupo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Elegir a qué grupo da acceso este plan."""
    q = update.callback_query
    await q.answer()
    if (r := await _bloqueado_por_plataforma(
            update, context, "feat_membresia_grupo",
            "Membresía paga de grupo/canal")) is not None:
        return r
    plan_id = context.user_data.get("splan_id")
    with context.bot_data["Session"]() as s:
        p = repo.get_plan(s, plan_id)
        if not p:
            return await subs_menu(update, context)
        canales = repo.listar_canales(s)
        actual = getattr(p, "canal_acceso_id", None)
        nombre_actual = None
        if actual:
            c = repo.get_canal(s, actual)
            nombre_actual = (c.nombre or c.chat_id) if c else None
        nombre_plan = p.nombre
        datos = [(c.id, c.nombre or c.chat_id, c.chat_id) for c in canales]

    L = [f"🚪 *Membresía de grupo — {nombre_plan}*", ""]
    if nombre_actual:
        L.append(f"Ahora mismo, quien compre este plan entra a *{nombre_actual}*.")
        L.append("Al vencérsele, el bot lo saca solo.")
    else:
        L.append("Este plan *no* da acceso a ningún grupo todavía.")
        L.append("")
        L.append("Si lo amarras a un grupo, el bot:")
        L.append("• Le manda el enlace de ingreso al que pague.")
        L.append("• Aprueba solo a los que tienen la suscripción al día.")
        L.append("• Lo saca del grupo cuando se le vence.")
        L.append("• Lo deja volver si renueva.")

    if not datos:
        L.append("")
        L.append("⚠️ Primero tienes que dar de alta el grupo en "
                 "*📢 Administrar canal/grupo*.")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📢 Ir a canales/grupos", callback_data="a_canales")],
            [InlineKeyboardButton("← Volver", callback_data=f"sadm:{plan_id}")]])
        await q.edit_message_text("\n".join(L), reply_markup=kb,
                                  parse_mode="Markdown")
        return SUB_EDITAR

    L.append("")
    L.append("Elige el grupo:")
    filas = []
    for cid, nombre, chat_id in datos:
        marca = "✅ " if cid == actual else ""
        filas.append([InlineKeyboardButton(
            f"{marca}{nombre}", callback_data=f"splangrp:{cid}")])
    if actual:
        filas.append([InlineKeyboardButton(
            "🚫 Que no dé acceso a ningún grupo", callback_data="splangrp:0")])
    filas.append([InlineKeyboardButton("← Volver", callback_data=f"sadm:{plan_id}")])

    await q.edit_message_text("\n".join(L),
                             reply_markup=InlineKeyboardMarkup(filas),
                             parse_mode="Markdown")
    return SUB_EDITAR


async def splan_grupo_elegido(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    plan_id = context.user_data.get("splan_id")
    cid = int(q.data.split(":")[1])
    nuevo = None if cid == 0 else cid

    with context.bot_data["Session"]() as s:
        repo.actualizar_plan(s, plan_id, canal_acceso_id=nuevo)
        p = repo.get_plan(s, plan_id)
        nombre_plan = p.nombre if p else "el plan"
        nombre_grupo = None
        if nuevo:
            c = repo.get_canal(s, nuevo)
            nombre_grupo = (c.nombre or c.chat_id) if c else None

    if nuevo is None:
        await q.edit_message_text(
            f"✅ «{nombre_plan}» ya no da acceso a ningún grupo.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver al plan",
                                     callback_data=f"sadm:{plan_id}")]]))
        return SUB_EDITAR

    # Esto es lo que se le olvida a todo el mundo y hace que "no funcione":
    # sin aprobación manual activada, Telegram deja entrar a cualquiera con el
    # enlace y el bot ni se entera.
    L = [f"✅ «{nombre_plan}» ahora da acceso a *{nombre_grupo}*.", "",
         "⚠️ *Falta que hagas 2 cosas en Telegram*, o no va a funcionar:", "",
         "1️⃣ El bot tiene que ser *administrador* de ese grupo, con permiso "
         "de *invitar usuarios* y de *bloquear usuarios*.",
         "",
         "2️⃣ En los ajustes del grupo, activa "
         "*«Aprobar nuevos miembros»* (Solicitudes de ingreso).",
         "",
         "Con eso, el que golpea la puerta queda esperando y el bot lo deja "
         "entrar solo si pagó. Sin eso, entra cualquiera que tenga el enlace."]

    await q.edit_message_text(
        "\n".join(L), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver al plan",
                                 callback_data=f"sadm:{plan_id}")]]))
    return SUB_EDITAR


async def canal_botones(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    🔘 Panel de botones bajo los posts del canal (v49).

    Reutiliza los MISMOS botones que el dueño ya configuró para la barra del
    cliente: no hay que crearlos de nuevo. Acá solo se elige si aparecen bajo
    cada publicación del canal, y cuáles.
    """
    q = update.callback_query
    await q.answer()
    cid = context.user_data.get("cn_id")
    with context.bot_data["Session"]() as s:
        canal = repo.get_canal(s, cid)
        if not canal:
            return await canales_menu(update, context)
        nombre = canal.nombre or canal.chat_id
        activos = bool(getattr(canal, "botones_activos", False))
        elegidos = repo.parsear_ids_botones(getattr(canal, "botones_ids", None))
        todos = repo.listar_botones(s, solo_activos=True)
        preview = repo.teclado_inline_canal(
            repo.botones_del_canal(s, canal),
            getattr(context.bot, "username", None))

    lineas = [f"🔘 *Botones bajo mis posts — {nombre}*", ""]
    lineas.append(f"Estado: {'🟢 SÍ aparecen' if activos else '⚪ NO aparecen'}")
    lineas.append("")

    if not todos:
        lineas.append("⚠️ Aún no tienes botones creados.")
        lineas.append("Créalos en 🔘 *Botones* del menú principal y vuelve acá.")
    else:
        if elegidos:
            lineas.append(f"Mostrando {len(elegidos)} botón(es) elegidos por ti.")
        else:
            lineas.append(f"Mostrando *todos* tus botones activos ({len(todos)}).")
        lineas.append("Toca uno para incluirlo o sacarlo:")

    if activos and preview:
        lineas.append("")
        lineas.append("👀 *Así se verán:*")
        for fila in preview:
            lineas.append("   " + "  |  ".join(t for t, _u in fila))

    lineas.append("")
    lineas.append(
        "_La barra de abajo (la que ve el cliente en privado) no existe en "
        "canales: Telegram no la soporta ahí. Estos botones van pegados bajo "
        "cada publicación, que es lo que sí funciona._")
    lineas.append(
        "_Los que no son enlaces (catálogo, carrito, planes…) abren el chat "
        "privado con el bot, ya posicionado donde el botón promete._")

    filas = [[InlineKeyboardButton(
        "🔴 Apagar (no mostrar botones)" if activos
        else "🟢 Encender (mostrar bajo cada post)",
        callback_data="cn:bt:toggle")]]
    for b in todos:
        # sin selección propia = todos van incluidos
        incluido = (b.id in elegidos) if elegidos else True
        marca = "✅" if incluido else "⬜"
        filas.append([InlineKeyboardButton(
            f"{marca} {b.texto}", callback_data=f"cn:bt:sel:{b.id}")])
    if elegidos:
        filas.append([InlineKeyboardButton(
            "♻️ Volver a mostrarlos todos", callback_data="cn:bt:reset")])
    filas.append([InlineKeyboardButton("← Volver", callback_data=f"cn:ver:{cid}")])

    await q.edit_message_text("\n".join(lineas)[:3900], parse_mode="Markdown",
                              reply_markup=InlineKeyboardMarkup(filas))
    return CANAL_EDITAR


async def canal_botones_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Interruptor y selección de botones del canal (v49)."""
    q = update.callback_query
    await q.answer()
    partes = q.data.split(":")
    accion = partes[2]
    cid = context.user_data.get("cn_id")

    with context.bot_data["Session"]() as s:
        canal = repo.get_canal(s, cid)
        if not canal:
            return await canales_menu(update, context)

        if accion == "toggle":
            repo.editar_canal(s, cid,
                           botones_activos=not bool(canal.botones_activos))

        elif accion == "reset":
            repo.editar_canal(s, cid, botones_ids=None)   # None = todos

        elif accion == "sel" and len(partes) > 3 and partes[3].isdigit():
            bid = int(partes[3])
            todos = [b.id for b in repo.listar_botones(s, solo_activos=True)]
            elegidos = repo.parsear_ids_botones(canal.botones_ids)
            if not elegidos:
                elegidos = list(todos)   # estaban todos: partimos de ahí
            if bid in elegidos:
                elegidos.remove(bid)
            else:
                elegidos.append(bid)
            # si quedaron todos seleccionados, se guarda como "todos" (None)
            if set(elegidos) == set(todos):
                repo.editar_canal(s, cid, botones_ids=None)
            else:
                repo.editar_canal(
                    s, cid,
                    botones_ids=",".join(str(i) for i in elegidos) or None)

    return await canal_botones(update, context)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Panel cerrado.")
    return ConversationHandler.END


# ---------- registro ----------

def build_conversation():
    return ConversationHandler(
        entry_points=[CommandHandler("admin", cmd_admin)],
        states={
            MENU: [
                CallbackQueryHandler(cat_lista_raiz, pattern=r"^a_cats$"),
                CallbackQueryHandler(prod_categorias, pattern=r"^a_prods$"),
                CallbackQueryHandler(pedidos_lista, pattern=r"^a_pedidos$"),
                CallbackQueryHandler(stats, pattern=r"^a_stats$"),
                CallbackQueryHandler(reset_menu, pattern=r"^a_reset$"),
                CallbackQueryHandler(reset_confirmar, pattern=r"^rst:"),
                CallbackQueryHandler(reset_ejecutar, pattern=r"^rstok:"),
                CallbackQueryHandler(clientes_lista, pattern=r"^a_clientes$"),
                CallbackQueryHandler(cliente_ficha, pattern=r"^acli:"),
                CallbackQueryHandler(cliente_chat_ver, pattern=r"^chatver:"),
                CallbackQueryHandler(cliente_chat_borrar, pattern=r"^chatdel:"),
                CallbackQueryHandler(cliente_chat_borrar_ok, pattern=r"^chatdelok:"),
                CallbackQueryHandler(todos_usuarios_lista, pattern=r"^a_todos$"),
                CallbackQueryHandler(todos_usuarios_lista, pattern=r"^atodos:"),
                CallbackQueryHandler(clientes_buscar_pedir, pattern=r"^busca_cli$"),
                CallbackQueryHandler(clientes_buscar_limpiar, pattern=r"^busca_cli_off$"),
                CallbackQueryHandler(vistas_por_tipo, pattern=r"^vio:"),
                CallbackQueryHandler(historial_aprobaciones, pattern=r"^a_historial$"),
                CallbackQueryHandler(config_menu, pattern=r"^a_config$"),
                # v59 — cajones nuevos del menú principal
                CallbackQueryHandler(catalogo_menu, pattern=r"^a_catalogo$"),
                CallbackQueryHandler(comunidad_menu, pattern=r"^a_comunidad$"),
                CallbackQueryHandler(ia_menu, pattern=r"^a_ia$"),
                # v85 — el botón "Modelo — canal/grupo" de Ajustes→IA ahora abre
                # el SELECTOR DE BOTONES (modelos_menu). Antes mandaba a "cfg:" que
                # pedía escribir el id del modelo a mano. El selector solo estaba
                # registrado en los estados de canal; hacía falta engancharlo acá.
                CallbackQueryHandler(modelos_menu, pattern=r"^a_modelos$"),
                CallbackQueryHandler(filtro_pedir, pattern=r"^a_filtro$"),
                CallbackQueryHandler(metodos_menu, pattern=r"^a_metodos$"),
                CallbackQueryHandler(config_pedir, pattern=r"^cfg:"),
                # v65 — proteger por defecto todo lo que se suba
                CallbackQueryHandler(toggle_proteccion_default,
                                     pattern=r"^a_prot_default$"),
                CallbackQueryHandler(prefijo_pedir, pattern=r"^a_prefijo$"),
                CallbackQueryHandler(edadgate_toggle, pattern=r"^a_edadgate$"),
                CallbackQueryHandler(auto_entrega_toggle, pattern=r"^a_auto_entrega$"),
                CallbackQueryHandler(intervenciones_lista, pattern=r"^a_intervenciones$"),
                CallbackQueryHandler(intervencion_soltar_admin, pattern=r"^ivadm:soltar:"),
                CallbackQueryHandler(skip_onboarding, pattern=r"^skip_onboarding$"),
                # v74 — país y moneda
                CallbackQueryHandler(pais_menu, pattern=r"^a_pais$"),
                # v75 — zona horaria
                CallbackQueryHandler(zona_menu, pattern=r"^a_zona$"),
                CallbackQueryHandler(zona_elegida, pattern=r"^zona:"),
                CallbackQueryHandler(pais_confirmar, pattern=r"^pais_ok$"),
                CallbackQueryHandler(pais_elegido, pattern=r"^pais:[A-Z]{2}$"),
                CallbackQueryHandler(botones_menu, pattern=r"^a_botones$"),
                CallbackQueryHandler(canales_menu, pattern=r"^a_canales$"),
                CallbackQueryHandler(subs_menu, pattern=r"^a_subs$"),
                CallbackQueryHandler(cupones_menu, pattern=r"^a_cupones$"),
                # v83
                CallbackQueryHandler(banco_menu, pattern=r"^a_banco$"),
                CallbackQueryHandler(fechas_menu, pattern=r"^a_fechas$"),
                CallbackQueryHandler(bcast_pedir, pattern=r"^a_bcast$"),
                CallbackQueryHandler(importar_menu, pattern=r"^a_import$"),
                CallbackQueryHandler(exportar_excel, pattern=r"^a_export$"),
                CallbackQueryHandler(cerrar, pattern=r"^a_cerrar$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            FILTRO_INPUT: [
                CallbackQueryHandler(catalogo_menu, pattern=r"^a_catalogo$"),
                CallbackQueryHandler(filtro_pedir, pattern=r"^a_filtro$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(filtro_resolver)),
            ],
            FILTRO_INPUT: [
                CallbackQueryHandler(catalogo_menu, pattern=r"^a_catalogo$"),
                CallbackQueryHandler(filtro_pedir, pattern=r"^a_filtro$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(filtro_resolver)),
            ],
            BUSCAR_CLIENTE: [
                CallbackQueryHandler(todos_usuarios_lista, pattern=r"^a_todos$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(clientes_buscar_input)),
            ],
            IMPORT_ESPERA: [
                CallbackQueryHandler(importar_plantilla, pattern=r"^imp:plantilla$"),
                CallbackQueryHandler(importar_menu, pattern=r"^a_import$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
                MessageHandler(filters.Document.ALL & ~filters.COMMAND,
                               _corta_propagacion(importar_archivo)),
            ],
            IMPORT_CONFIRMA: [
                CallbackQueryHandler(importar_confirmar, pattern=r"^imp:confirmar$"),
                CallbackQueryHandler(importar_menu, pattern=r"^a_import$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
                MessageHandler(filters.Document.ALL & ~filters.COMMAND,
                               _corta_propagacion(importar_archivo)),
            ],
            MP_LISTA: [
                CallbackQueryHandler(metodo_nuevo, pattern=r"^mp:nuevo$"),
                CallbackQueryHandler(metodo_tipo_elegido, pattern=r"^mptipo:"),
                CallbackQueryHandler(metodo_ver, pattern=r"^mp:ver:"),
                CallbackQueryHandler(metodos_menu, pattern=r"^a_metodos$"),
                CallbackQueryHandler(config_menu, pattern=r"^a_config$"),
            ],
            MP_EDITAR: [
                CallbackQueryHandler(metodo_editar_campo, pattern=r"^mpedit:"),
                CallbackQueryHandler(metodo_toggle, pattern=r"^mp:toggle$"),
                CallbackQueryHandler(metodo_borrar, pattern=r"^mp:borrar$"),
                CallbackQueryHandler(metodo_ver, pattern=r"^mp:ver:"),
                CallbackQueryHandler(metodos_menu, pattern=r"^a_metodos$"),
            ],
            MP_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(metodo_input)),
                CallbackQueryHandler(metodo_ver, pattern=r"^mp:ver:"),
                CallbackQueryHandler(metodos_menu, pattern=r"^a_metodos$"),
            ],
            CANAL_LISTA: [
                CallbackQueryHandler(canal_nuevo, pattern=r"^cn:nuevo$"),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:"),
                CallbackQueryHandler(canales_menu, pattern=r"^a_canales$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            # v84 — panel de IA del canal + selector de modelos
            CANAL_IA: [
                CallbackQueryHandler(canal_ia_accion, pattern=r"^cnia:"),
                CallbackQueryHandler(modelos_menu, pattern=r"^a_modelos$"),
                CallbackQueryHandler(canal_ia_menu, pattern=r"^cn:ia$"),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:\d+$"),
                CallbackQueryHandler(canales_menu, pattern=r"^a_canales$"),
            ],
            CANAL_IA_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(canal_ia_input)),
                CallbackQueryHandler(canal_ia_menu, pattern=r"^cn:ia$"),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:\d+$"),
            ],
            MODELO_MENU: [
                CallbackQueryHandler(modelo_nuevo, pattern=r"^mdl_nuevo$"),
                CallbackQueryHandler(modelo_elegir, pattern=r"^mdl:"),
                CallbackQueryHandler(modelos_menu, pattern=r"^a_modelos$"),
                CallbackQueryHandler(canal_ia_menu, pattern=r"^cn:ia$"),
            ],
            MODELO_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(modelo_input)),
                CallbackQueryHandler(modelos_menu, pattern=r"^a_modelos$"),
            ],
            CANAL_EDITAR: [
                CallbackQueryHandler(canal_ia_menu, pattern=r"^cn:ia$"),   # v84
                CallbackQueryHandler(canal_tipo, pattern=r"^cn:tipo$"),
                CallbackQueryHandler(canal_set_tipo, pattern=r"^cntipo:"),
                CallbackQueryHandler(canal_modo, pattern=r"^cn:modo$"),
                CallbackQueryHandler(canal_set_modo, pattern=r"^cnmodo:"),
                CallbackQueryHandler(canal_editar_campo, pattern=r"^cnedit:"),
                CallbackQueryHandler(canal_cola, pattern=r"^cn:cola$"),
                CallbackQueryHandler(canal_msg_add, pattern=r"^cn:msgadd$"),
                CallbackQueryHandler(canal_msg_ahora, pattern=r"^cn:msgahora$"),
                CallbackQueryHandler(canal_botones, pattern=r"^cn:botones$"),
                CallbackQueryHandler(canal_botones_accion, pattern=r"^cn:bt:"),
                CallbackQueryHandler(canal_stats, pattern=r"^cn:stats$"),
                CallbackQueryHandler(vig_menu, pattern=r"^cn:vig$"),
                CallbackQueryHandler(canal_msg_del, pattern=r"^cn:msgdel:"),
                CallbackQueryHandler(canal_toggle, pattern=r"^cn:toggle$"),
                CallbackQueryHandler(canal_borrar, pattern=r"^cn:borrar$"),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:"),
                CallbackQueryHandler(canales_menu, pattern=r"^a_canales$"),
            ],
            VIG_MENU: [
                CallbackQueryHandler(vig_set_accion, pattern=r"^vigset:"),
                CallbackQueryHandler(vig_menu, pattern=r"^cn:vig$"),
                CallbackQueryHandler(vig_accion, pattern=r"^vig:"),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:"),
                CallbackQueryHandler(canales_menu, pattern=r"^a_canales$"),
            ],
            VIG_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, vig_input),
                CallbackQueryHandler(vig_menu, pattern=r"^cn:vig$"),
            ],
            CANAL_INPUT: [
                MessageHandler(filters.ALL & ~filters.COMMAND, _corta_propagacion(canal_input)),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:"),
                CallbackQueryHandler(canales_menu, pattern=r"^a_canales$"),
            ],
            CANAL_MSG_INPUT: [
                MessageHandler(filters.ALL & ~filters.COMMAND, _corta_propagacion(canal_msg_input)),
                CallbackQueryHandler(canal_cola, pattern=r"^cn:cola$"),
                CallbackQueryHandler(canal_ver, pattern=r"^cn:ver:"),
            ],
            CAT_LISTA: [
                CallbackQueryHandler(cat_nueva, pattern=r"^acat_nueva$"),
                CallbackQueryHandler(cat_subir, pattern=r"^acat_subir$"),
                CallbackQueryHandler(cat_editar, pattern=r"^acat:"),
                CallbackQueryHandler(cat_lista, pattern=r"^a_cats$"),
                # v60 — saltar directo de "categoría creada" a "agregar producto"
                CallbackQueryHandler(prod_nuevo, pattern=r"^aprod_nuevo$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            CAT_EDITAR: [
                CallbackQueryHandler(cat_editar_campo, pattern=r"^cedit:"),
                CallbackQueryHandler(cat_lista, pattern=r"^a_cats$"),
            ],
            CAT_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(cat_input))],
            PROD_CAT: [
                CallbackQueryHandler(prod_lista, pattern=r"^apcat:"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            PROD_LISTA: [
                CallbackQueryHandler(prod_nuevo, pattern=r"^aprod_nuevo$"),
                CallbackQueryHandler(prod_editar, pattern=r"^aprod:"),
                CallbackQueryHandler(prod_categorias, pattern=r"^a_prods$"),
            ],
            PROD_EDITAR: [
                CallbackQueryHandler(prod_editar_campo, pattern=r"^pedit:"),
                # v61 — el menú de TIPO del producto recién creado
                CallbackQueryHandler(prod_tipo_elegir, pattern=r"^ptipo:"),
                CallbackQueryHandler(prod_digital_tipo, pattern=r"^pdig:"),
                # v79 — asistente de alta: cobro y límite por cliente
                CallbackQueryHandler(prod_cobro_elegir, pattern=r"^pcobro:"),
                CallbackQueryHandler(prod_max_elegir, pattern=r"^pmax:"),
                CallbackQueryHandler(prod_pack_accion, pattern=r"^packadd$"),
                CallbackQueryHandler(prod_pack_accion, pattern=r"^packtexto$"),
                CallbackQueryHandler(prod_pack_accion, pattern=r"^packdel:"),
                CallbackQueryHandler(prod_pack_accion, pattern=r"^packprot:"),
                CallbackQueryHandler(prod_pack_accion, pattern=r"^packinfo:"),
                CallbackQueryHandler(prod_etiqueta_accion, pattern=r"^petq_add$"),
                CallbackQueryHandler(prod_etiqueta_accion, pattern=r"^petq_del:"),
                CallbackQueryHandler(prod_editar, pattern=r"^aprod:"),
                CallbackQueryHandler(prod_lista, pattern=r"^apcat:"),
                # v60 — encadenado: crear otro producto sin salir de acá
                CallbackQueryHandler(prod_nuevo, pattern=r"^aprod_nuevo$"),
                CallbackQueryHandler(prod_categorias, pattern=r"^a_prods$"),
            ],
            PROD_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(prod_input))],
            # v79 — EL ESTADO ESTABA CIEGO A LOS BOTONES.
            # PROD_ARCHIVO tenía SOLO el MessageHandler de archivos: ni un
            # CallbackQueryHandler, y `aprod:` tampoco está en los fallbacks.
            # Resultado: mientras el bot esperaba archivos, TODOS los botones
            # estaban muertos — incluido el "✅ Listo" que él mismo dibujaba.
            # Tocarlo no hacía nada y no había forma de salir sin /admin.
            PROD_ARCHIVO: [
                MessageHandler(
                    filters.Document.ALL | filters.PHOTO | filters.AUDIO
                    | filters.VIDEO | filters.VOICE | filters.VIDEO_NOTE,
                    _corta_propagacion(prod_recibir_archivo)),
                CallbackQueryHandler(prod_pack_fin, pattern=r"^packfin$"),
                CallbackQueryHandler(prod_tipo_elegir, pattern=r"^ptipo:"),
                CallbackQueryHandler(prod_editar, pattern=r"^aprod:"),
                CallbackQueryHandler(prod_categorias, pattern=r"^a_prods$"),
            ],
            VAR_LISTA: [
                CallbackQueryHandler(var_nueva, pattern=r"^avar_nueva$"),
                CallbackQueryHandler(var_editar, pattern=r"^avar:"),
                CallbackQueryHandler(prod_editar, pattern=r"^aprod:"),
            ],
            VAR_EDITAR: [
                CallbackQueryHandler(var_editar_campo, pattern=r"^vedit:"),
                CallbackQueryHandler(var_lista, pattern=r"^pedit:variantes$"),
            ],
            VAR_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(var_input))],
            PEDIDOS_LISTA: [
                CallbackQueryHandler(pedido_detalle, pattern=r"^aped:"),
                # v93: tras rechazar/aprobar/entregar/cancelar, la pantalla de
                # confirmación queda en PEDIDOS_LISTA con un "← Volver" a_pedidos.
                # Sin este handler ese botón moría (quedaba trabado en la
                # confirmación). Reabre la lista de pedidos.
                CallbackQueryHandler(pedidos_lista, pattern=r"^a_pedidos$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            PEDIDO_DET: [
                CallbackQueryHandler(pedido_accion, pattern=r"^pact:"),
                CallbackQueryHandler(pedido_rechazar_motivo, pattern=r"^pactrechm:"),
                CallbackQueryHandler(pedidos_lista, pattern=r"^a_pedidos$"),
            ],
            PEDIDO_RECHAZO_MOTIVO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(pedido_rechazo_motivo_input)),
            ],
            CONFIG_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(config_input)),
            ],
            PREFIJO_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(prefijo_input)),
            ],
            BTN_LISTA: [
                CallbackQueryHandler(boton_nuevo, pattern=r"^btn_nuevo$"),
                CallbackQueryHandler(boton_editar, pattern=r"^btn:"),
                CallbackQueryHandler(botones_menu, pattern=r"^a_botones$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            BTN_EDITAR: [
                CallbackQueryHandler(boton_editar_campo, pattern=r"^bedit:"),
                CallbackQueryHandler(boton_set_accion, pattern=r"^bacc:"),
                CallbackQueryHandler(boton_set_categoria, pattern=r"^bcat:"),
                CallbackQueryHandler(botones_menu, pattern=r"^a_botones$"),
            ],
            BTN_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(boton_input)),
            ],
            SUB_LISTA: [
                CallbackQueryHandler(splan_nuevo, pattern=r"^splan_nuevo$"),
                CallbackQueryHandler(splan_detalle, pattern=r"^sadm:"),
                CallbackQueryHandler(subs_pendientes, pattern=r"^subs_pend$"),
                CallbackQueryHandler(subs_menu, pattern=r"^a_subs$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            SUB_EDITAR: [
                CallbackQueryHandler(splan_grupo, pattern=r"^splan:grupo$"),
                CallbackQueryHandler(splan_grupo_elegido, pattern=r"^splangrp:\d+$"),
                CallbackQueryHandler(splan_accion, pattern=r"^splan:"),
                CallbackQueryHandler(splan_detalle, pattern=r"^sadm:"),
                CallbackQueryHandler(subs_menu, pattern=r"^a_subs$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(splan_input)),
            ],
            PROMPT_IA: [
                CallbackQueryHandler(prompt_nuevo, pattern=r"^prompt:nuevo$"),
                CallbackQueryHandler(prompt_negative, pattern=r"^prompt:negative$"),
                CallbackQueryHandler(prompt_predefinido_menu, pattern=r"^prompt:pre$"),
                CallbackQueryHandler(prompt_predefinido_set, pattern=r"^pset:"),
                CallbackQueryHandler(splan_volver, pattern=r"^splan:volver$"),
            ],
            SUB_INPUT: [
                CallbackQueryHandler(prompt_nuevo, pattern=r"^prompt:nuevo$"),
                CallbackQueryHandler(prompt_negative, pattern=r"^prompt:negative$"),
                CallbackQueryHandler(prompt_predefinido_menu, pattern=r"^prompt:pre$"),
                CallbackQueryHandler(prompt_predefinido_set, pattern=r"^pset:"),
                CallbackQueryHandler(splan_volver, pattern=r"^splan:volver$"),
                CallbackQueryHandler(splan_nuevo_chatia, pattern=r"^nplan:"),
                CallbackQueryHandler(splan_nuevo_tema, pattern=r"^nptema:"),
                CallbackQueryHandler(splan_detalle, pattern=r"^sadm:"),
                CallbackQueryHandler(subs_menu, pattern=r"^a_subs$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(splan_input)),
            ],
            # modo entrenamiento: el dueño chatea con la IA del plan y la
            # corrige con «+»/«-». Mismo cuidado que SUB_INPUT: los botones de
            # salida/ver/reset viven acá o el dueño queda encerrado escribiendo.
            ENTRENAR_IA: [
                CallbackQueryHandler(entrenar_ver_prompt, pattern=r"^entrenar:ver$"),
                CallbackQueryHandler(entrenar_reset, pattern=r"^entrenar:reset$"),
                CallbackQueryHandler(splan_volver, pattern=r"^splan:volver$"),
                CallbackQueryHandler(splan_detalle, pattern=r"^sadm:"),
                CallbackQueryHandler(subs_menu, pattern=r"^a_subs$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, _corta_propagacion(entrenar_input)),
            ],
            SUB_PEND: [
                CallbackQueryHandler(sub_aprobar, pattern=r"^saprob:"),
                CallbackQueryHandler(subs_pendientes, pattern=r"^subs_pend$"),
                CallbackQueryHandler(subs_menu, pattern=r"^a_subs$"),
            ],
            # v83 — BANCO DE FOTOS. Ojo con BANCO_SUBIR: es el mismo caso que
            # tumbó a PROD_ARCHIVO en la v79. El estado espera ARCHIVOS, pero
            # también dibuja botones ("✅ Listo"). Si no se registran los
            # CallbackQueryHandler acá, esos botones no hacen NADA y el dueño
            # queda encerrado subiendo fotos sin salida.
            BANCO_MENU: [
                CallbackQueryHandler(banco_accion, pattern=r"^banco:"),
                CallbackQueryHandler(banco_foto_ver, pattern=r"^bfoto:\d+$"),
                CallbackQueryHandler(banco_etiqueta_set, pattern=r"^bfetiq:"),
                CallbackQueryHandler(banco_clas_accion, pattern=r"^bclas:"),
                CallbackQueryHandler(banco_clas_etiqueta, pattern=r"^bclset:"),
                CallbackQueryHandler(banco_foto_editar, pattern=r"^bfedit:"),
                CallbackQueryHandler(banco_menu, pattern=r"^a_banco$"),
                CallbackQueryHandler(comunidad_menu, pattern=r"^a_comunidad$"),
            ],
            BANCO_SUBIR: [
                MessageHandler(
                    filters.PHOTO | filters.VIDEO | filters.Document.ALL,
                    _corta_propagacion(banco_recibir_foto)),
                CallbackQueryHandler(banco_menu, pattern=r"^a_banco$"),
                CallbackQueryHandler(banco_accion, pattern=r"^banco:"),
                CallbackQueryHandler(comunidad_menu, pattern=r"^a_comunidad$"),
            ],
            BANCO_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(banco_input)),
                CallbackQueryHandler(banco_menu, pattern=r"^a_banco$"),
            ],
            FECHAS_MENU: [
                CallbackQueryHandler(fecha_nueva, pattern=r"^fecha:nueva$"),
                CallbackQueryHandler(fecha_borrar, pattern=r"^fechadel:\d+$"),
                CallbackQueryHandler(fechas_menu, pattern=r"^a_fechas$"),
                CallbackQueryHandler(comunidad_menu, pattern=r"^a_comunidad$"),
            ],
            FECHAS_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(fecha_input)),
                CallbackQueryHandler(fechas_menu, pattern=r"^a_fechas$"),
            ],
            CUP_LISTA: [
                CallbackQueryHandler(cupon_nuevo, pattern=r"^cup:nuevo$"),
                CallbackQueryHandler(cupon_ver, pattern=r"^cup:ver:"),
                CallbackQueryHandler(cupon_accion, pattern=r"^cup:(toggle|borrar)$"),
                CallbackQueryHandler(cupones_menu, pattern=r"^a_cupones$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
            CUP_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(cupon_input)),
                # v82 — el menú de tipo (% / $) también se registra acá: el
                # botón se dibuja desde un MessageHandler, así que el estado
                # puede quedar en CUP_INPUT cuando el admin lo toca. Si no
                # está registrado en AMBOS estados, el botón no hace nada
                # (mismo bug que PROD_ARCHIVO en la v79).
                CallbackQueryHandler(cupon_tipo_elegir, pattern=r"^ctipo:"),
                CallbackQueryHandler(cupon_saltar, pattern=r"^cupsalta:"),
                CallbackQueryHandler(cupones_menu, pattern=r"^a_cupones$"),
            ],
            CUP_TIPO: [
                CallbackQueryHandler(cupon_tipo_elegir, pattern=r"^ctipo:"),
                CallbackQueryHandler(cupones_menu, pattern=r"^a_cupones$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(cupon_input)),
            ],
            BCAST_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND,
                               _corta_propagacion(bcast_input)),
                CallbackQueryHandler(bcast_confirmar, pattern=r"^bcast:(si|no)$"),
                CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            # v60 — FIX del bug que metí en v59: los botones "← Volver a Mi
            # catálogo / Mi comunidad / Ajustes" viven en pantallas que devuelven
            # OTRO estado (PROD_CAT, SUB_LISTA, CANAL_LISTA...), y los handlers
            # de los cajones solo estaban registrados en MENU. Resultado: el
            # botón no hacía NADA. Como fallback, corren desde cualquier estado.
            CallbackQueryHandler(catalogo_menu, pattern=r"^a_catalogo$"),
            CallbackQueryHandler(comunidad_menu, pattern=r"^a_comunidad$"),
            CallbackQueryHandler(ia_menu, pattern=r"^a_ia$"),
            CallbackQueryHandler(filtro_pedir, pattern=r"^a_filtro$"),
            CallbackQueryHandler(config_menu, pattern=r"^a_config$"),
            CallbackQueryHandler(banco_menu, pattern=r"^a_banco$"),      # v83
            CallbackQueryHandler(fechas_menu, pattern=r"^a_fechas$"),    # v83
            CallbackQueryHandler(_mostrar_menu, pattern=r"^a_menu$"),
        ],
        allow_reentry=True,
    )
