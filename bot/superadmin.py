"""
Panel de SUPER ADMIN (/superadmin) — SOLO para Alvaro (dueño del SaaS).
Vive en el "bot maestro": un bot de Telegram aparte, dedicado a que tú
administres los negocios sin tocar código.

Desde aquí puedes:
  - Ver cuántos negocios usan el bot y cuáles están activos/pagando
  - Agregar un negocio nuevo (pegas su token de BotFather)
  - Activar/desactivar (corte manual)
  - Poner fecha de vencimiento (corte automático)
  - Ver estadísticas globales
"""
import os
from datetime import datetime, timedelta, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, CallbackQueryHandler, MessageHandler,
    ConversationHandler, filters,
)
from .db import central
from .db import repo
from .db.models import init_engine, make_session

CentralSession = None
SUPER_ADMIN_ID = None
_on_change = None  # callback para avisar al runner que recargue bots
_bots_activos = None  # dict tenant_id -> TenantBot (para reenviar archivos)
_master_bot = None    # objeto Bot del maestro (para intentar la vía A)


def set_context(central_session, super_admin_id, on_change=None,
                bots_activos=None, master_bot=None):
    global CentralSession, SUPER_ADMIN_ID, _on_change, _bots_activos, _master_bot
    CentralSession = central_session
    SUPER_ADMIN_ID = super_admin_id
    _on_change = on_change
    _bots_activos = bots_activos
    _master_bot = master_bot


# Estados
(SA_MENU, SA_NUEVO_NOMBRE, SA_NUEVO_TOKEN, SA_NUEVO_ADMIN,
 SA_TENANT_DET, SA_VENC_INPUT, SA_AUDIT, SA_AUDIT_MOTIVO,
 SA_FEATURES, SA_FEAT_INPUT, SA_BROADCAST_INPUT, SA_DM_INPUT,
 SA_ADMIN_INPUT, SA_CARPETA_INPUT) = range(14)


def _es_super(update):
    return SUPER_ADMIN_ID and update.effective_user.id == SUPER_ADMIN_ID


def _notificar_cambio():
    if _on_change:
        try:
            _on_change()
        except Exception:
            pass


async def cmd_superadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _es_super(update):
        await update.message.reply_text("⛔ Acceso denegado.")
        return ConversationHandler.END
    return await _menu(update, context)


async def _menu(update, context):
    with CentralSession() as s:
        r = central.resumen(s)
    txt = (f"👑 Super Admin\n\n"
           f"Negocios totales: {r['total']}\n"
           f"✅ Activos: {r['activos']}\n"
           f"🚫 Inactivos: {r['inactivos']}")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Ver negocios", callback_data="sa_lista")],
        [InlineKeyboardButton("➕ Agregar negocio", callback_data="sa_nuevo")],
        [InlineKeyboardButton("📈 Salud + consumo (plataforma)", callback_data="sa_salud")],
        [InlineKeyboardButton("🔌 Estado de los bots", callback_data="sa_estados")],
        [InlineKeyboardButton("📢 Mensaje a todos los dueños", callback_data="sa_broadcast")],
        [InlineKeyboardButton("🌐 Control global de IA", callback_data="sa_global")],
        [InlineKeyboardButton("🔄 Aplicar cortes por vencimiento", callback_data="sa_cortes")],
        [InlineKeyboardButton("💾 Backup de todas las BDs", callback_data="sa_backup")],
        [InlineKeyboardButton("📁 Carpeta de evidencias", callback_data="sa_carpeta")],
        [InlineKeyboardButton("❌ Cerrar", callback_data="sa_cerrar")],
    ])
    q = update.callback_query
    if q:
        await q.answer()
        await q.edit_message_text(txt, reply_markup=kb)
    else:
        await update.message.reply_text(txt, reply_markup=kb)
    return SA_MENU


async def sa_lista(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with CentralSession() as s:
        tenants = central.listar_tenants(s)
    if not tenants:
        await q.edit_message_text(
            'Sin negocios aún. Toca "Agregar nuevo negocio" para comenzar.',
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
        return SA_MENU
    filas = []
    for t in tenants:
        estado = "✅" if t.activo else "🚫"
        filas.append([InlineKeyboardButton(
            f"{estado} {t.nombre_negocio}", callback_data=f"sat:{t.id}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="sa_menu")])
    await q.edit_message_text("📋 Negocios:",
                              reply_markup=InlineKeyboardMarkup(filas))
    return SA_MENU


async def sa_tenant(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    tid = int(q.data.split(":")[1])
    context.user_data["sa_tid"] = tid
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
    if not t:
        return await sa_lista(update, context)
    venc = t.fecha_vencimiento.strftime("%Y-%m-%d") if t.fecha_vencimiento else "sin fecha"
    with CentralSession() as s:
        cfg = central.todas_las_config(s, tid)
        estado_ia = central.ia_estado_comercio(s, tid)
    ia_txt = "✅ activa" if estado_ia["activa"] else f"🚫 cortada ({estado_ia['motivo']})"
    ia_vence = cfg.get("ia_vence") or "sin límite"
    txt = (f"{t.nombre_negocio}\n"
           f"Estado: {'✅ activo' if t.activo else '🚫 inactivo'}\n"
           f"Admin ID: {t.admin_id or '—'}\n"
           f"Vencimiento negocio: {venc}\n"
           f"Contacto: {t.contacto or '—'}\n"
           f"Token: ...{t.bot_token[-6:]}\n\n"
           f"🤖 IA: {ia_txt}\n"
           f"   Vence IA: {ia_vence}")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Ver uso (ventas, clientes)", callback_data="sact:uso")],
        [InlineKeyboardButton("📡 Métricas de canales/grupos", callback_data="sact:canales")],
        [InlineKeyboardButton("💸 Consumo IA (facturación)", callback_data="sact:consumo")],
        [InlineKeyboardButton("🔍 Auditar contenido", callback_data="sact:auditar")],
        [InlineKeyboardButton("🤖 Controlar IA y features", callback_data="sact:features")],
        [InlineKeyboardButton("👤 Cambiar dueño (admin ID)",
                              callback_data="sact:admin")],
        [InlineKeyboardButton("✉️ Mensaje al dueño", callback_data="sact:dm")],
        [InlineKeyboardButton(
            "🚫 Desactivar" if t.activo else "✅ Activar", callback_data="sact:toggle")],
        [InlineKeyboardButton("📅 Fecha de vencimiento", callback_data="sact:venc")],
        [InlineKeyboardButton("🗑️ Eliminar", callback_data="sact:eliminar")],
        [InlineKeyboardButton("← Volver", callback_data="sa_lista")],
    ])
    await q.edit_message_text(txt, reply_markup=kb)
    return SA_TENANT_DET


async def sa_tenant_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    tid = context.user_data["sa_tid"]

    if accion == "toggle":
        with CentralSession() as s:
            t = central.get_tenant(s, tid)
            central.activar_tenant(s, tid, not t.activo)
        _notificar_cambio()
        return await sa_tenant(update, context)

    if accion == "eliminar":
        # v69 — ANTES: un solo toque y el negocio desaparecía. Sin confirmación,
        # sin aviso, y encima el borrado dejaba la BD y la config atrás (ver
        # central.eliminar_tenant). Ahora hay que confirmar, y se dice exactamente
        # qué pasa con los datos.
        with CentralSession() as s:
            t = central.get_tenant(s, tid)
        if not t:
            return await sa_lista(update, context)
        await q.edit_message_text(
            f"🗑️ ¿Dar de baja «{t.nombre_negocio}»?\n\n"
            f"Esto hace lo siguiente:\n"
            f"• Su bot deja de responder.\n"
            f"• Su base de datos se ARCHIVA en data/_eliminados/ "
            f"(no se borra: si reclaman algo después, es la única copia).\n"
            f"• Su ID queda quemado y no se reutiliza nunca más.\n\n"
            f"No se puede deshacer desde el panel.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🗑️ Sí, dar de baja",
                                      callback_data="sact:eliminar_ok")],
                [InlineKeyboardButton("← No, volver",
                                      callback_data=f"sat:{tid}")],
            ]))
        return SA_TENANT_DET

    if accion == "eliminar_ok":
        # soltar el engine ANTES de mover el .db: en Windows, un archivo con un
        # handle abierto no se puede mover y el archivado fallaría en silencio.
        # Hay DOS engines vivos sobre ese .db: el de auditoría de este panel
        # (_cerrar_bd_tenant) y el del bot en marcha (_detener_bot_tenant).
        _cerrar_bd_tenant(tid)
        await _detener_bot_tenant(tid)
        with CentralSession() as s:
            t = central.get_tenant(s, tid)
            nombre = t.nombre_negocio if t else str(tid)
            central.eliminar_tenant(s, tid)
            elim = central.listar_tenants_eliminados(s, limite=1)
        _notificar_cambio()
        archivada = elim[0].bd_archivada if elim else None
        detalle = (f"Su BD quedó archivada en:\n{archivada}"
                   if archivada else
                   "Este negocio no llegó a tener BD (nunca arrancó su bot).")
        await q.edit_message_text(
            f"🗑️ «{nombre}» dado de baja.\n\n{detalle}\n\n"
            f"Su ID quedó quemado: ningún negocio nuevo lo va a reutilizar.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="sa_lista")]]))
        context.user_data.pop("sa_tid", None)
        return SA_MENU

    if accion == "venc":
        await q.edit_message_text(
            "Escribe los días desde hoy hasta el vencimiento (ej: 30), "
            "o 0 para quitar la fecha:")
        return SA_VENC_INPUT

    if accion == "features":
        return await sa_features(update, context)

    if accion == "uso":
        with CentralSession() as s:
            t = central.get_tenant(s, tid)
            nombre = t.nombre_negocio if t else str(tid)
        # v69 — usa el engine cacheado (antes creaba uno nuevo en cada clic y lo
        # dejaba abierto: fuga de conexiones SQLite)
        TSession = _abrir_bd_tenant(tid)
        try:
            if TSession is None:
                raise RuntimeError("sin BD")
            with TSession() as ts:
                st = repo.estadisticas(ts)
            def clp(n):
                return "$" + f"{int(n):,}".replace(",", ".")
            lineas = [f"📊 USO DE: {nombre}", ""]
            lineas.append(f"👥 Clientes: {st['total_usuarios']}")
            lineas.append(f"🧾 Pedidos totales: {st['total_pedidos']}")
            lineas.append(f"💰 Ingresos confirmados: {clp(st['ingresos'])}")
            lineas.append("")
            lineas.append("Pedidos por estado:")
            if st["por_estado"]:
                for est, n in st["por_estado"].items():
                    lineas.append(f"  • {est}: {n}")
            else:
                lineas.append("  (sin pedidos aún)")
            lineas.append("")
            lineas.append("🏆 Productos más vendidos:")
            if st["mas_vendidos"]:
                for nombre_prod, cant in st["mas_vendidos"]:
                    lineas.append(f"  • {nombre_prod}: {cant}")
            else:
                lineas.append("  (sin ventas aún)")
            texto = "\n".join(lineas)
        except Exception:
            texto = (f"📊 {nombre}\n\n"
                     "Este negocio aún no tiene actividad "
                     "(o su bot no ha arrancado todavía).")
        await q.edit_message_text(
            texto,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
        return SA_TENANT_DET

    # v69 — Antes esto caía al final devolviendo None: una acción desconocida
    # dejaba la conversación pegada sin ningún feedback. Ahora vuelve al detalle.
    return SA_TENANT_DET


async def sa_venc_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    tid = context.user_data["sa_tid"]
    if not txt.lstrip("-").isdigit():
        await update.message.reply_text("Ingresa un número de días.")
        return SA_VENC_INPUT
    dias = int(txt)
    nueva = None if dias == 0 else datetime.now(timezone.utc) + timedelta(days=dias)
    with CentralSession() as s:
        central.actualizar_tenant(s, tid, fecha_vencimiento=nueva)
    msg = "Fecha quitada." if nueva is None else f"Vence en {dias} días."
    await update.message.reply_text(
        f"✅ {msg}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_lista")]]))
    return SA_MENU


async def sa_cortes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    with CentralSession() as s:
        cortados = central.aplicar_cortes_automaticos(s)
    _notificar_cambio()
    if cortados:
        nombres = ", ".join(t.nombre_negocio for t in cortados)
        txt = f"🔄 Se desactivaron {len(cortados)} negocio(s) vencido(s): {nombres}"
    else:
        txt = "🔄 No había negocios vencidos."
    await q.edit_message_text(
        txt, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


# ---- Auditoría de contenido (moderación de plataforma) ----
#
# Acceso enmarcado en los términos que el comercio acepta al contratar. Se entra
# POR NEGOCIO y luego POR CLIENTE (nunca un volcado de todos los chats). Cada vez
# que se abren los chats de un cliente, queda registrado en el log de la BD central.

_ENGINES = {}   # tenant_id -> (engine, Session). v69: ver _abrir_bd_tenant.

MAX_BOTONES_ARCHIVO = 12   # botones de archivo por pantalla (límite de Telegram)


def _md(txt):
    """
    v69 — Escapa el Markdown legacy de Telegram.

    Bug real: el panel manda varios mensajes con parse_mode="Markdown" e
    interpola el nombre del negocio sin escapar. Un negocio llamado "Full_Bot"
    o "Papel*Arte" deja un `_` o un `*` sin cerrar, Telegram responde
    "can't parse entities" y el mensaje NO SE ENVÍA. La pantalla queda muerta y
    parece que el panel se colgó, cuando el problema es el nombre del cliente.
    """
    for ch in ("\\", "_", "*", "`", "["):
        txt = str(txt).replace(ch, "\\" + ch)
    return txt


def _abrir_bd_tenant(tid):
    """
    Abre la BD aislada de un negocio y devuelve su Session (o None si falla).

    v69 — Antes creaba un engine NUEVO en cada clic y no lo cerraba nunca. Dos
    consecuencias reales:
      · Fuga de conexiones SQLite. En Windows los handles abiertos dejan el .db
        bloqueado (el problema de locks que ya conocíamos).
      · Cada clic reejecutaba create_all + TODAS las migraciones de columnas.
    Ahora el engine se cachea por negocio y se cierra explícitamente al dar de
    baja el negocio (_cerrar_bd_tenant), que además es lo que permite ARCHIVAR
    su archivo .db sin que Windows lo tenga tomado.
    """
    cacheado = _ENGINES.get(tid)
    if cacheado is not None:
        return cacheado[1]
    db_path = central.path_bd_tenant(tid, "data")
    try:
        engine = init_engine(db_path)
        Session = make_session(engine)
    except Exception:
        return None
    _ENGINES[tid] = (engine, Session)
    return Session


def _cerrar_bd_tenant(tid):
    """Suelta el engine cacheado de un negocio (antes de archivar su .db)."""
    par = _ENGINES.pop(tid, None)
    if par is not None:
        try:
            par[0].dispose()
        except Exception:
            pass


async def _detener_bot_tenant(tid):
    """
    Apaga el bot EN MARCHA de un negocio y suelta su engine, antes de archivar
    su .db al darlo de baja.

    Por qué: el bot corriendo (runner.TenantBot) mantiene su propio engine SQLite
    abierto en bot_data["Session"]. _cerrar_bd_tenant solo soltaba el engine de
    AUDITORÍA de este panel, no el del bot. En Windows, con ese handle vivo, mover
    el archivo falla y el archivado se pierde en silencio (archivar_bd_tenant
    devuelve None y el negocio queda como 'sin BD'). TenantBot.stop() hace el
    dispose del engine. Se saca del dict de activos para que el runner no vuelva a
    apagarlo en su próxima sincronización.
    """
    if _bots_activos is None:
        return
    tb = _bots_activos.pop(tid, None)
    if tb is not None:
        try:
            await tb.stop()
        except Exception:
            pass


async def sa_auditar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Submenú de auditoría de un negocio: resumen + elegir qué revisar."""
    q = update.callback_query
    await q.answer()
    tid = context.user_data["sa_tid"]
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
        nombre = t.nombre_negocio if t else "—"
    TSession = _abrir_bd_tenant(tid)
    if TSession is None:
        await q.edit_message_text(
            f"🔍 {nombre}\n\nEste negocio aún no tiene actividad para auditar.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
        return SA_AUDIT
    with TSession() as ts:
        r = repo.auditoria_resumen(ts)
    # v69 — el desglose importa: el teaser es el archivo que el negocio reparte
    # GRATIS a cualquiera, así que es el de mayor exposición. Antes ni se contaba.
    txt = (f"🔍 Auditoría: {nombre}\n\n"
           f"📂 Categorías: {r['categorias']}\n"
           f"📦 Productos: {r['productos']}  (🎁 gratis: {r['gratis']})\n"
           f"📎 Archivos subidos: {r['archivos']}\n"
           f"   · de producto: {r['archivos_unicos']}\n"
           f"   · de pack: {r['archivos_pack']}\n"
           f"   · 👁️ muestras gratis (teaser): {r['teasers']}\n"
           f"👥 Clientes: {r['clientes']}\n"
           f"💬 Mensajes de chat: {r['mensajes_chat']}\n\n"
           "Revisa el contenido para verificar cumplimiento legal.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Ver productos y archivos", callback_data="audit:prods")],
        [InlineKeyboardButton("👥 Ver clientes (para revisar chats)", callback_data="audit:clientes")],
        [InlineKeyboardButton("📥 Descargar TODO el negocio (evidencia)",
                              callback_data="audit:descargar")],
        [InlineKeyboardButton("📄 Log de accesos", callback_data="audit:log")],
        [InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")],
    ])
    await q.edit_message_text(txt, reply_markup=kb)
    return SA_AUDIT


def _etiqueta_archivo(f):
    """
    Texto del botón de un archivo. Tiene que distinguirlo de los demás.

    v71 — Antes era f"📥 {tipo}: {producto}", así que las 3 fotos de un mismo
    pack producían 3 botones idénticos: imposible saber cuál era cuál, y parecía
    que los packs "no aparecían" cuando en realidad estaban ahí, indistinguibles.
    """
    prod = (f.get("producto") or "?")[:22]
    tipo = f.get("tipo") or "archivo"
    origen = f.get("origen")
    if origen == "teaser":
        return f"👁️ muestra gratis ({tipo}) — {prod}"
    if origen == "pack":
        n, tot = f.get("n_en_pack"), f.get("total_en_pack")
        num = f" {n}/{tot}" if n and tot else ""
        return f"📦 pack{num} ({tipo}) — {prod}"
    return f"📥 archivo ({tipo}) — {prod}"


async def sa_audit_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Acciones dentro de la auditoría de un negocio."""
    q = update.callback_query
    await q.answer()
    tid = context.user_data["sa_tid"]
    accion = q.data.split(":")[1]

    if accion == "prods":
        # v71 — EL BUG: antes esto cortaba en fids[:12] y ahí moría. Los archivos
        # de los productos más viejos NUNCA alcanzaban a tener botón, así que los
        # packs simplemente no aparecían y no había forma de llegar a ellos.
        # Ahora hay paginación: todo archivo del negocio es alcanzable.
        partes = q.data.split(":")
        pagina = int(partes[2]) if len(partes) > 2 and partes[2].isdigit() else 0

        TSession = _abrir_bd_tenant(tid)
        lineas = ["📦 PRODUCTOS Y ARCHIVOS", ""]
        filas = []
        # La tabla de archivos se REARMA de cero en cada listado (v69): los
        # índices del negocio anterior no pueden sobrevivir en user_data, porque
        # los mensajes viejos siguen vivos en el chat de Telegram con sus botones.
        context.user_data["audit_fids"] = {}
        if TSession is not None:
            with TSession() as ts:
                prods = repo.auditoria_productos(ts, limite=200)
                fids = repo.auditoria_file_ids(ts, limite=200)

            total = len(fids)
            paginas = max(1, (total + MAX_BOTONES_ARCHIVO - 1) // MAX_BOTONES_ARCHIVO)
            pagina = max(0, min(pagina, paginas - 1))
            desde = pagina * MAX_BOTONES_ARCHIVO
            hasta = min(desde + MAX_BOTONES_ARCHIVO, total)

            # el catálogo completo solo en la primera página: en las siguientes
            # el protagonista son los botones, y el texto largo los empujaría
            # fuera del límite de Telegram
            if pagina == 0:
                if prods:
                    for p in prods:
                        estado = "" if p["activo"] else " (inactivo)"
                        precio = ("gratis" if p["es_gratis"]
                                  else f"${p['precio']:,}".replace(",", "."))
                        lineas.append(f"• {p['nombre']}{estado} — {precio} [{p['tipo']}]")
                        if p["descripcion"]:
                            lineas.append(f"   {p['descripcion'][:120]}")
                        if p["texto"]:
                            lineas.append(f"   📝 texto: {p['texto'][:120]}")
                        if p["n_archivos"]:
                            lineas.append(
                                f"   📦 pack de {p['n_archivos']} archivo(s): "
                                f"{', '.join(p['tipos_archivos'])}")
                        if p["tiene_teaser"]:
                            lineas.append(
                                f"   👁️ muestra GRATIS ({p['teaser_tipo'] or 'archivo'})"
                                f" — la ve cualquiera")
                        if p["etiquetas"]:
                            lineas.append(f"   🏷️ {', '.join(p['etiquetas'])}")
                else:
                    lineas.append("(sin productos cargados)")
                lineas.append("")

            if total:
                lineas.append(f"📎 Archivos {desde + 1}–{hasta} de {total}"
                              + (f"  (página {pagina + 1} de {paginas})"
                                 if paginas > 1 else ""))
            else:
                lineas.append("(este negocio no tiene archivos subidos)")

            for i in range(desde, hasta):
                f = dict(fids[i])
                f["tid"] = tid      # v69: el archivo queda AMARRADO a su negocio
                context.user_data["audit_fids"][str(i)] = f
                filas.append([InlineKeyboardButton(
                    _etiqueta_archivo(f)[:60], callback_data=f"auditfile:{i}")])

            # navegación: sin esto, todo lo que no entra en la primera pantalla
            # es inalcanzable (que es exactamente lo que pasaba con los packs)
            if paginas > 1:
                nav = []
                if pagina > 0:
                    nav.append(InlineKeyboardButton(
                        "◀ Anteriores", callback_data=f"audit:prods:{pagina - 1}"))
                if pagina < paginas - 1:
                    nav.append(InlineKeyboardButton(
                        "Siguientes ▶", callback_data=f"audit:prods:{pagina + 1}"))
                filas.append(nav)

        filas.append([InlineKeyboardButton("← Volver", callback_data="sact:auditar")])
        texto = "\n".join(lineas)[:3500]
        if context.user_data["audit_fids"]:
            texto += ("\n\n📥 archivo pagado · 📦 archivo de pack · 👁️ muestra gratis"
                      "\nToca uno para verlo (te pedirá el motivo y quedará registrado).")
        await q.edit_message_text(
            texto, reply_markup=InlineKeyboardMarkup(filas))
        return SA_AUDIT

    if accion == "clientes":
        TSession = _abrir_bd_tenant(tid)
        filas = []
        if TSession is not None:
            with TSession() as ts:
                clientes = repo.auditoria_clientes(ts, limite=30)
            for c in clientes:
                etiqueta = (f"{c['nombre']} · {c['n_mensajes']}💬 {c['n_pedidos']}🧾")
                filas.append([InlineKeyboardButton(
                    etiqueta[:60], callback_data=f"auditcli:{c['user_id']}")])
        if not filas:
            filas = [[InlineKeyboardButton("(sin clientes con actividad)",
                                           callback_data="sact:auditar")]]
        filas.append([InlineKeyboardButton("← Volver", callback_data="sact:auditar")])
        await q.edit_message_text(
            "👥 Elige un cliente para revisar sus chats:\n"
            "(💬 = mensajes de chat, 🧾 = pedidos)\n\n"
            "Te pedirá el motivo antes de mostrarte nada.",
            reply_markup=InlineKeyboardMarkup(filas))
        return SA_AUDIT

    if accion == "descargar":
        # antes de pedir el motivo, avisar dónde va a caer el ZIP (es su máquina)
        with CentralSession() as s:
            carpeta = central.get_carpeta_auditoria(s)
        context.user_data["audit_pendiente"] = {"kind": "descarga", "tid": tid}
        await q.edit_message_text(
            "📥 *Descargar TODO el negocio como evidencia*\n\n"
            "Baja a tu computador todos los archivos (fotos, videos, audios, "
            "documentos), los chats de todos los clientes, y el catálogo. Queda "
            "un ZIP desglosado por tipo.\n\n"
            f"Se guardará en:\n`{_md(carpeta)}`\n\n"
            "Esto queda registrado en tu log. Escribe el MOTIVO (obligatorio):",
            parse_mode="Markdown")
        return SA_AUDIT_MOTIVO

    if accion == "log":
        # v69 — El log mostraba fecha, negocio y cliente… pero NO EL MOTIVO. Y el
        # motivo es literalmente lo único que convierte este registro en una
        # defensa: sin él, el log prueba que husmeaste, no que revisaste con
        # causa. Ahora sale el motivo, y los accesos a archivos se distinguen de
        # los accesos a chats (antes los archivos aparecían como "cliente 0").
        with CentralSession() as s:
            t = central.get_tenant(s, tid)
            nombre = t.nombre_negocio if t else str(tid)
            accesos = central.listar_accesos_auditoria(s, limite=15, tenant_id=tid)
        lineas = [f"📄 LOG DE ACCESOS — {nombre}",
                  "(lo que TÚ miraste de este negocio, con su causa)", ""]
        if accesos:
            for a in accesos:
                fecha = a.created_at.strftime("%d/%m/%Y %H:%M") if a.created_at else "—"
                if (a.tipo or "chat") == "archivo":
                    qué = "📥 archivo"
                else:
                    qué = f"💬 chats del cliente {a.user_id_cliente}"
                lineas.append(f"• {fecha} — {qué}")
                lineas.append(f"   motivo: {a.motivo or '(sin motivo — acceso anterior a la v69)'}")
                lineas.append("")
        else:
            lineas.append("(aún no has accedido a nada de este negocio)")
        await q.edit_message_text(
            "\n".join(lineas)[:3900],
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data="sact:auditar")]]))
        return SA_AUDIT

    return SA_AUDIT


async def sa_audit_cliente(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    v69 — Paso 1 de abrir los chats de un cliente: PEDIR EL MOTIVO.

    Antes esto mostraba los chats de una y registraba el acceso con motivo=None.
    O sea: para ver UN ARCHIVO había que justificarse, pero para leer la
    conversación privada completa de una persona no se pedía nada. Al revés de lo
    que corresponde — el chat es el dato más sensible de todo el sistema. Ahora
    los dos caminos pasan por el mismo filtro.
    """
    q = update.callback_query
    await q.answer()
    tid = context.user_data["sa_tid"]
    user_id_cliente = int(q.data.split(":")[1])

    context.user_data["audit_pendiente"] = {
        "kind": "cliente", "tid": tid, "user_id": user_id_cliente}
    await q.edit_message_text(
        f"💬 Vas a leer los chats privados del cliente {user_id_cliente}.\n\n"
        "Escribe el MOTIVO de este acceso (obligatorio). Queda en tu log de "
        "auditoría como respaldo de que fue puntual y con causa.\n\n"
        "Ej: 'denuncia de estafa del cliente', 'reclamo por pedido no entregado'.")
    return SA_AUDIT_MOTIVO


async def sa_audit_ver_archivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Paso 1: el super admin tocó un archivo. Antes de reenviarlo, pedimos el MOTIVO
    del acceso (obligatorio). Es el escudo: convierte 'husmeé' en 'revisé con causa'.
    """
    q = update.callback_query
    await q.answer()
    idx = q.data.split(":")[1]
    tid = context.user_data.get("sa_tid")
    fids = context.user_data.get("audit_fids", {})
    f = fids.get(idx)
    if not f:
        await q.answer("Ese archivo ya no está disponible, vuelve a abrir la lista.",
                       show_alert=True)
        return SA_AUDIT
    # v69 — Los mensajes viejos siguen vivos en el chat de Telegram con sus
    # botones. Si tocas el botón de una auditoría de OTRO negocio, el índice
    # apunta a un archivo que no es de este negocio: no lo mandamos, y sobre todo
    # no lo registramos en el log contra el negocio equivocado.
    if f.get("tid") != tid:
        await q.answer(
            "Ese botón es de la auditoría de otro negocio. Abre la lista de "
            "archivos de ESTE negocio de nuevo.", show_alert=True)
        return SA_AUDIT
    context.user_data["audit_pendiente"] = {"kind": "archivo", "tid": tid, "f": f}
    gratis = ("\n\n👁️ OJO: es la MUESTRA GRATIS. Este archivo lo recibe "
              "cualquiera que toque el botón, sin pagar."
              if f["origen"] == "teaser" else "")
    await q.edit_message_text(
        f"📥 Vas a ver: {f['tipo']} de «{f['producto']}»{gratis}\n\n"
        "Escribe el MOTIVO de este acceso (obligatorio). Quedará registrado en tu "
        "log de auditoría como respaldo de que fue un acceso puntual y con causa.\n\n"
        "Ej: 'revisión por denuncia', 'verificación de legalidad del contenido'.")
    return SA_AUDIT_MOTIVO


async def sa_audit_motivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Paso 2: recibimos el motivo, lo registramos en el log y recién ahí mostramos
    lo pedido. Sirve para los DOS caminos (archivo y chats de un cliente): el
    registro se escribe SIEMPRE antes de mostrar nada, así queda el respaldo aunque
    el envío falle. El comercio NO recibe ninguna notificación.
    """
    motivo = (update.message.text or "").strip()
    if len(motivo) < 4:
        await update.message.reply_text(
            "El motivo es obligatorio y debe ser descriptivo. Escríbelo de nuevo:")
        return SA_AUDIT_MOTIVO

    pend = context.user_data.get("audit_pendiente")
    tid = context.user_data.get("sa_tid")
    if not pend or not tid or pend.get("tid") != tid:
        await update.message.reply_text(
            "Se perdió la referencia (o cambiaste de negocio). Vuelve a entrar a "
            "la auditoría.")
        context.user_data.pop("audit_pendiente", None)
        return SA_AUDIT

    with CentralSession() as s:
        t = central.get_tenant(s, tid)
        nombre_negocio = t.nombre_negocio if t else str(tid)

    if pend["kind"] == "cliente":
        return await _audit_mostrar_chats(
            update, context, tid, nombre_negocio, pend["user_id"], motivo)
    if pend["kind"] == "descarga":
        return await _audit_descargar_todo(
            update, context, tid, nombre_negocio, motivo)
    return await _audit_mandar_archivo(
        update, context, tid, nombre_negocio, pend["f"], motivo)


async def _audit_mostrar_chats(update, context, tid, nombre_negocio,
                               user_id_cliente, motivo):
    """Registra el acceso con su motivo y recién ahí muestra los chats."""
    with CentralSession() as s:
        central.registrar_acceso_auditoria(
            s, tid, nombre_negocio, user_id_cliente,
            motivo=motivo, tipo="chat")

    TSession = _abrir_bd_tenant(tid)
    chats = []
    if TSession is not None:
        with TSession() as ts:
            chats = repo.auditoria_chats_cliente(ts, user_id_cliente, limite=200)

    cabecera = [f"💬 CHATS DEL CLIENTE {user_id_cliente}",
                f"Motivo registrado: {motivo}", ""]
    if not chats:
        cuerpo = ["(este cliente no tiene chats guardados)"]
    else:
        # v69 — Los chats venían del más nuevo al más viejo, se daban vuelta para
        # mostrarlos en orden, y RECIÉN AHÍ se cortaba el texto a 3900 caracteres.
        # Resultado: el corte se comía el final, o sea los mensajes MÁS RECIENTES.
        # Justo los que sirven para revisar una denuncia. Ahora se arma desde el
        # más nuevo hacia atrás hasta llenar el espacio, y se avisa qué se dejó
        # fuera.
        tope = 3900 - len("\n".join(cabecera)) - 80
        recientes, usado, cortados = [], 0, 0
        for m in chats:            # ya vienen del más nuevo al más viejo
            fecha = m["fecha"].strftime("%d/%m %H:%M") if m["fecha"] else ""
            quien = "👤" if m["rol"] == "user" else "🤖"
            linea = f"{quien} [{fecha}] {m['contenido']}"
            if usado + len(linea) + 1 > tope:
                cortados = len(chats) - len(recientes)
                break
            recientes.append(linea)
            usado += len(linea) + 1
        recientes.reverse()        # y se muestran en orden cronológico
        cuerpo = recientes
        if cortados:
            cuerpo.insert(0, f"(… se omitieron los {cortados} mensajes más "
                             f"antiguos: no caben en un mensaje de Telegram)")
            cuerpo.insert(1, "")

    await update.message.reply_text(
        "\n".join(cabecera + cuerpo)[:4000],
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a clientes",
                                 callback_data="audit:clientes")]]))
    context.user_data.pop("audit_pendiente", None)
    return SA_AUDIT


async def _audit_mandar_archivo(update, context, tid, nombre_negocio, f, motivo):
    """
    Registra el acceso con su motivo y hace llegar el archivo AL SUPER ADMIN,
    en este mismo chat.

    v70 — Antes esto reenviaba el file_id y el archivo terminaba en el chat del
    bot del NEGOCIO, no acá. Ahora el archivo se BAJA a disco y el bot maestro lo
    RESUBE a tu chat, que es la única forma de que llegue directo a ti (un
    file_id solo lo puede reenviar el bot que lo recibió; un archivo en disco lo
    puede subir cualquiera).
    """
    # el registro va ANTES de tocar nada: el respaldo queda aunque el envío falle
    with CentralSession() as s:
        central.registrar_acceso_auditoria(
            s, tid, nombre_negocio, 0, tipo="archivo",
            motivo=f"[{f['origen']}:{f['tipo']}/{f['producto']}] {motivo}")

    chat_id = update.effective_user.id     # TÚ, el super admin
    tipo = f.get("tipo") or "documento"
    caption = f"🔍 Auditoría: {f['producto']} ({nombre_negocio})\nMotivo: {motivo}"

    aviso = await update.message.reply_text("⏳ Descargando archivo (paso 1 de 3)…")

    async def _progreso(txt):
        # Telegram no informa el avance real de una descarga, así que un % sería
        # inventado. Se muestran los pasos, que sí son ciertos.
        try:
            await aviso.edit_text(txt)
        except Exception:
            pass

    ok, via, error = await _entregar_archivo_auditoria(
        tid, chat_id, f["file_id"], tipo, caption,
        bot_maestro=(_master_bot or context.bot), progreso=_progreso)

    volver = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver a auditoría", callback_data="sact:auditar")]])

    if ok and via == "maestro":
        await _progreso("✅ Archivo recibido acá. Acceso registrado en tu log.\n"
                        "El comercio NO fue notificado.")
        await aviso.edit_reply_markup(reply_markup=volver)
    elif ok and via == "negocio":
        # Plan B: no se pudo BAJAR (típico: pesa más de 20 MB, que es el techo de
        # la API de Telegram para getFile). Ahí lo único que queda es el reenvío
        # por file_id, y ese sí o sí aparece en el chat del bot del negocio.
        await aviso.edit_text(
            f"⚠️ Este archivo no se pudo bajar para reenviártelo acá.\n\n"
            f"*Causa:* Telegram no entrega por su API archivos de más de 20 MB. "
            f"Es límite de ellos, no del bot.\n\n"
            f"📍 Te lo mandé por el bot de «{_md(nombre_negocio)}»: ábrelo y ahí está.\n\n"
            f"El acceso quedó registrado. El comercio NO fue notificado.",
            parse_mode="Markdown", reply_markup=volver)
    else:
        await aviso.edit_text(
            f"⚠️ No se pudo entregar el archivo. El acceso quedó igual registrado.\n\n"
            f"*Causa más probable:* el bot de «{_md(nombre_negocio)}» está apagado. "
            f"El archivo le pertenece a ESE bot (así funciona Telegram), así que "
            f"tiene que estar encendido para poder bajarlo.\n\n"
            f"_Detalle técnico: {_md(error or 'desconocido')}_",
            parse_mode="Markdown", reply_markup=volver)

    context.user_data.pop("audit_pendiente", None)
    return SA_AUDIT


CARPETA_TEMP_AUDITORIA = "temp/auditoria"


async def _entregar_archivo_auditoria(tid, chat_id, file_id, tipo, caption,
                                      bot_maestro=None, progreso=None):
    """
    Hace llegar un archivo del negocio AL CHAT DEL SUPER ADMIN.
    Devuelve (ok, via, error).

    Por qué es en dos tiempos y no un reenvío directo:

    En Telegram un file_id pertenece AL BOT QUE LO RECIBIÓ. Si el cliente subió
    la foto al bot de PapelArte, ese file_id SOLO funciona con el bot de
    PapelArte: el bot maestro no puede reenviarlo, Telegram lo rechaza siempre.
    Por eso hasta la v69 el archivo terminaba en el chat del bot del negocio.

    La vuelta es esta: el bot del negocio BAJA el archivo a disco (deja de ser un
    file_id y pasa a ser bytes), y el bot maestro lo SUBE como archivo nuevo a tu
    chat. Un archivo en disco lo puede subir cualquier bot.

      paso 1  el bot del negocio baja el archivo a temp/auditoria/
      paso 2  el bot maestro lo resube A TU CHAT
      paso 3  se borra el temporal (no guardamos contenido de nadie)

    via: "maestro" = llegó acá, a tu chat (lo normal)
         "negocio" = no se pudo bajar (pesa +20 MB, techo de la API de Telegram)
                     y hubo que caer al reenvío viejo: aparece en el chat del
                     bot del comercio.
    """
    import shutil
    from pathlib import Path

    async def _avisar(txt):
        if progreso is not None:
            await progreso(txt)

    # el bot DUEÑO del file_id: es el único que puede bajarlo
    bot_negocio = None
    if _bots_activos is not None:
        tb = _bots_activos.get(tid)
        if tb is not None and getattr(tb, "app", None) is not None:
            bot_negocio = tb.app.bot
    if bot_negocio is None:
        return (False, None, "el bot del negocio no está corriendo")

    tmp_dir = Path(CARPETA_TEMP_AUDITORIA)
    sello = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    destino = tmp_dir / f"aud_{tid}_{sello}{_EXT_POR_TIPO.get(tipo, '.bin')}"
    error_bajada = None

    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)

        # ---- paso 1: bajar ----
        await _avisar("⏳ Descargando archivo (paso 1 de 3)…")
        try:
            arch = await bot_negocio.get_file(file_id)
            await arch.download_to_drive(custom_path=str(destino))
        except Exception as e:
            error_bajada = str(e)
            destino = None

        # ---- paso 2: resubir POR EL BOT MAESTRO, a TU chat ----
        if destino is not None and destino.exists():
            await _avisar("⏳ Reenviando (paso 2 de 3)…")
            bot = bot_maestro or _master_bot
            if bot is None:
                return (False, None, "no hay bot maestro configurado")
            with open(destino, "rb") as fh:
                if tipo == "foto":
                    await bot.send_photo(chat_id=chat_id, photo=fh, caption=caption)
                elif tipo == "video":
                    await bot.send_video(chat_id=chat_id, video=fh, caption=caption)
                elif tipo == "audio":
                    await bot.send_audio(chat_id=chat_id, audio=fh, caption=caption)
                else:
                    await bot.send_document(chat_id=chat_id, document=fh,
                                            caption=caption)
            await _avisar("⏳ Limpiando (paso 3 de 3)…")
            return (True, "maestro", None)

        # ---- plan B: no se pudo bajar (casi siempre: pesa más de 20 MB) ----
        # El reenvío por file_id NO tiene ese límite, así que al menos lo ves,
        # aunque aparezca en el chat del bot del negocio.
        await _avisar("⏳ El archivo es muy pesado para bajarlo. "
                      "Intentando reenviarlo por el bot del negocio…")
        try:
            if tipo == "foto":
                await bot_negocio.send_photo(chat_id=chat_id, photo=file_id,
                                             caption=caption)
            elif tipo == "video":
                await bot_negocio.send_video(chat_id=chat_id, video=file_id,
                                             caption=caption)
            elif tipo == "audio":
                await bot_negocio.send_audio(chat_id=chat_id, audio=file_id,
                                             caption=caption)
            else:
                await bot_negocio.send_document(chat_id=chat_id, document=file_id,
                                                caption=caption)
            return (True, "negocio", error_bajada)
        except Exception as e:
            return (False, None, error_bajada or str(e))
    except Exception as e:
        return (False, None, str(e))
    finally:
        # ---- paso 3: el temporal SIEMPRE se borra ----
        # No guardamos contenido de nadie: el archivo pasa por el disco solo el
        # tiempo que dura la subida. La copia permanente es decisión aparte y
        # explícita (el botón de descargar evidencia).
        if destino is not None:
            try:
                Path(destino).unlink(missing_ok=True)
            except Exception:
                pass
        try:
            if tmp_dir.exists() and not any(tmp_dir.iterdir()):
                shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


# ---- Descarga de EVIDENCIA (v69) ----
#
# Por qué existe: reenviar el archivo por Telegram te lo deja en el chat del bot
# del NEGOCIO (un file_id pertenece al bot que lo recibió, ver arriba). Sirve
# para mirar una cosa puntual, pero no para juntar evidencia: si de verdad hay
# algo grave, necesitas TODO y rápido, no ir tocando archivo por archivo.
#
# Esto BAJA los archivos a disco y arma un ZIP desglosado por tipo. Como el bot
# corre en la máquina de Alvaro (Windows), el ZIP queda directo en su disco: no
# pasa por ningún servidor ni por Telegram.
#
# Es la herramienta pesada, y se trata como tal: exige motivo, queda registrada
# en el log, y NO se usa por curiosidad. No se guarda contenido de nadie salvo
# el negocio concreto que estés investigando, en el momento que lo investigas.

_EXT_POR_TIPO = {"foto": ".jpg", "video": ".mp4", "audio": ".mp3",
                 "documento": ".bin"}

CARPETA_POR_ORIGEN = {"producto": "productos", "pack": "packs",
                      "teaser": "teasers_gratis"}


def _slug(txt, maxlen=40):
    """Nombre de archivo seguro (Windows es quisquilloso con \\ / : * ? \" < > |)."""
    limpio = "".join(
        c if (c.isalnum() or c in " -_") else "_" for c in str(txt or ""))
    limpio = "_".join(limpio.split())
    return (limpio[:maxlen] or "sin_nombre")


def _subcarpeta_por_tipo(tipo):
    """Los archivos se desglosan por lo que SON, no por dónde estaban."""
    return {"foto": "fotos", "video": "videos",
            "audio": "audios"}.get(tipo, "documentos")


async def _bajar_uno(bot, file_id, destino):
    """
    Baja un archivo de Telegram a disco. Devuelve (ok, detalle).

    Límite real de la API de Telegram: getFile no entrega archivos de más de
    20 MB. No es algo que podamos saltarnos desde acá, así que cuando pasa se
    deja anotado en el REPORTE del ZIP en vez de fallar en silencio.
    """
    try:
        f = await bot.get_file(file_id)
        await f.download_to_drive(custom_path=str(destino))
        return True, None
    except Exception as e:
        return False, str(e)


async def _armar_zip_evidencia(tid, nombre_negocio, motivo, carpeta_destino):
    """
    Arma el ZIP de evidencia de UN negocio. Devuelve (ruta_zip, resumen, error).

    Estructura del ZIP:
        LEEME.txt               <- qué es, quién lo pidió, cuándo y POR QUÉ
        REPORTE.txt             <- qué se bajó y qué no (con la causa)
        productos/fotos|videos|audios|documentos/
        packs/...
        teasers_gratis/...      <- lo que el negocio regala a cualquiera
        catalogo_productos.csv  <- descripciones, precios, etiquetas, textos
        clientes.csv
        chats/<user_id>.txt     <- un archivo por cliente
    """
    import csv
    import shutil
    import zipfile
    from pathlib import Path

    TSession = _abrir_bd_tenant(tid)
    if TSession is None:
        return None, None, "Este negocio no tiene base de datos (su bot nunca arrancó)."

    with TSession() as ts:
        prods = repo.auditoria_productos(ts, limite=5000)
        fids = repo.auditoria_file_ids(ts, limite=5000)
        clientes = repo.auditoria_clientes(ts, limite=5000)
        chats = repo.auditoria_todos_los_chats(ts)
        resumen_bd = repo.auditoria_resumen(ts)

    # el bot DUEÑO de los file_id: solo él puede bajarlos (misma regla de siempre)
    bot = None
    if _bots_activos is not None:
        tb = _bots_activos.get(tid)
        if tb is not None and getattr(tb, "app", None) is not None:
            bot = tb.app.bot
    if bot is None:
        bot = _master_bot

    sello = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base_nombre = f"auditoria_{_slug(nombre_negocio)}_{sello}"
    raiz = Path(carpeta_destino).expanduser()
    raiz.mkdir(parents=True, exist_ok=True)
    tmp = raiz / f"_armando_{base_nombre}"

    bajados, fallidos = 0, []
    try:
        tmp.mkdir(parents=True, exist_ok=True)

        # 1) los archivos reales
        if bot is None:
            fallidos.append(("(todos)",
                             "el bot del negocio está apagado: enciéndelo y "
                             "vuelve a pedir la descarga"))
        else:
            usados = set()
            for f in fids:
                sub = (Path(CARPETA_POR_ORIGEN.get(f["origen"], "otros"))
                       / _subcarpeta_por_tipo(f["tipo"]))
                (tmp / sub).mkdir(parents=True, exist_ok=True)
                ext = _EXT_POR_TIPO.get(f["tipo"], ".bin")
                nombre = f"p{f['producto_id']}_{_slug(f['producto'])}{ext}"
                # dos archivos del mismo producto no se pueden pisar
                n, cand = 1, nombre
                while str(sub / cand) in usados:
                    n += 1
                    cand = f"p{f['producto_id']}_{_slug(f['producto'])}_{n}{ext}"
                usados.add(str(sub / cand))
                ok, err = await _bajar_uno(bot, f["file_id"], tmp / sub / cand)
                if ok:
                    bajados += 1
                else:
                    fallidos.append((str(sub / cand), err))

        # 2) catálogo (descripciones, precios, textos, etiquetas)
        with open(tmp / "catalogo_productos.csv", "w", newline="",
                  encoding="utf-8-sig") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["id", "nombre", "activo", "precio", "es_gratis", "tipo",
                        "entrega", "descripcion", "texto_entregado",
                        "n_archivos", "tiene_muestra_gratis", "etiquetas"])
            for p in prods:
                w.writerow([p["id"], p["nombre"], "sí" if p["activo"] else "no",
                            p["precio"], "sí" if p["es_gratis"] else "no",
                            p["tipo"], p["entrega_tipo"] or "",
                            p["descripcion"], p["texto"], p["n_archivos"],
                            "sí" if p["tiene_teaser"] else "no",
                            ", ".join(p["etiquetas"])])

        # 3) clientes
        with open(tmp / "clientes.csv", "w", newline="",
                  encoding="utf-8-sig") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["user_id", "nombre", "username", "mensajes", "pedidos"])
            for c in clientes:
                w.writerow([c["user_id"], c["nombre"], c["username"] or "",
                            c["n_mensajes"], c["n_pedidos"]])

        # 4) chats, uno por cliente (buscar en un solo archivo gigante es inútil)
        por_cliente = {}
        for m in chats:
            por_cliente.setdefault(m["user_id"], []).append(m)
        if por_cliente:
            (tmp / "chats").mkdir(exist_ok=True)
            for uid, msgs in por_cliente.items():
                with open(tmp / "chats" / f"cliente_{uid}.txt", "w",
                          encoding="utf-8") as fh:
                    fh.write(f"Chats del cliente {uid} — {nombre_negocio}\n")
                    fh.write("=" * 60 + "\n\n")
                    for m in msgs:
                        fecha = (m["fecha"].strftime("%d/%m/%Y %H:%M")
                                 if m["fecha"] else "sin fecha")
                        quien = "CLIENTE" if m["rol"] == "user" else "BOT"
                        fh.write(f"[{fecha}] {quien}: {m['contenido']}\n")

        # 5) LEEME: por qué existe este ZIP. Va PRIMERO en la lista por algo:
        #    si esto termina en manos de un abogado, lo primero que se lee es la
        #    causa del acceso.
        (tmp / "LEEME.txt").write_text(
            f"EVIDENCIA DE AUDITORÍA — {nombre_negocio}\n"
            f"{'=' * 60}\n\n"
            f"Negocio auditado : {nombre_negocio} (id {tid})\n"
            f"Fecha (UTC)      : {datetime.now(timezone.utc):%d/%m/%Y %H:%M:%S}\n"
            f"Solicitado por   : super admin (id {SUPER_ADMIN_ID})\n"
            f"MOTIVO DECLARADO : {motivo}\n\n"
            f"Este paquete se generó desde el panel de auditoría de la\n"
            f"plataforma, con motivo obligatorio, y el acceso quedó registrado\n"
            f"en el log central (accesos_auditoria).\n\n"
            f"Contenido del negocio al momento de la descarga:\n"
            f"  Productos            : {resumen_bd['productos']}\n"
            f"  Archivos de producto : {resumen_bd['archivos_unicos']}\n"
            f"  Archivos de pack     : {resumen_bd['archivos_pack']}\n"
            f"  Muestras gratis      : {resumen_bd['teasers']}\n"
            f"  Clientes             : {resumen_bd['clientes']}\n"
            f"  Mensajes de chat     : {resumen_bd['mensajes_chat']}\n",
            encoding="utf-8")

        # 6) REPORTE: lo que NO se pudo bajar, con la causa. Un ZIP incompleto
        #    que no avisa que está incompleto es peor que no tener nada.
        lineas_rep = [f"Archivos esperados : {len(fids)}",
                      f"Archivos bajados   : {bajados}",
                      f"Fallidos           : {len(fallidos)}", ""]
        if fallidos:
            lineas_rep.append("NO SE PUDIERON BAJAR:")
            for nombre_f, err in fallidos:
                lineas_rep.append(f"  · {nombre_f}\n      causa: {err}")
            lineas_rep.append("")
            lineas_rep.append(
                "Causa habitual: Telegram NO entrega por su API archivos de más "
                "de 20 MB.\nEsos hay que verlos con el botón de reenvío de a uno.")
        (tmp / "REPORTE.txt").write_text("\n".join(lineas_rep), encoding="utf-8")

        # 7) comprimir
        ruta_zip = raiz / f"{base_nombre}.zip"
        with zipfile.ZipFile(ruta_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(tmp.rglob("*")):
                if p.is_file():
                    zf.write(p, arcname=str(p.relative_to(tmp)))
    except Exception as e:
        return None, None, f"{e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    resumen = {"archivos_esperados": len(fids), "archivos_bajados": bajados,
               "fallidos": len(fallidos), "clientes": len(clientes),
               "chats": len(chats), "productos": len(prods),
               "peso_mb": ruta_zip.stat().st_size / (1024 * 1024)}
    return str(ruta_zip), resumen, None


async def _audit_descargar_todo(update, context, tid, nombre_negocio, motivo):
    """Registra el acceso con su motivo y arma el ZIP de evidencia en disco."""
    with CentralSession() as s:
        central.registrar_acceso_auditoria(
            s, tid, nombre_negocio, 0, tipo="archivo",
            motivo=f"[DESCARGA COMPLETA DEL NEGOCIO] {motivo}")
        carpeta = central.get_carpeta_auditoria(s)

    aviso = await update.message.reply_text(
        "⏳ Bajando todo el contenido del negocio… esto puede tardar "
        "(depende de cuántos videos tenga). Te aviso cuando esté el ZIP.")

    ruta, resumen, error = await _armar_zip_evidencia(
        tid, nombre_negocio, motivo, carpeta)

    context.user_data.pop("audit_pendiente", None)
    volver = InlineKeyboardMarkup([[
        InlineKeyboardButton("← Volver a auditoría", callback_data="sact:auditar")]])

    if error:
        await aviso.edit_text(
            f"⚠️ No se pudo armar la evidencia.\n\n{error}\n\n"
            f"El acceso quedó igual registrado en tu log.",
            reply_markup=volver)
        return SA_AUDIT

    faltan = ""
    if resumen["fallidos"]:
        faltan = (f"\n\n⚠️ {resumen['fallidos']} archivo(s) NO se pudieron bajar "
                  f"(Telegram no entrega archivos de más de 20 MB por su API). "
                  f"Están listados en REPORTE.txt dentro del ZIP.")

    await aviso.edit_text(
        f"✅ Evidencia lista.\n\n"
        f"📁 Está en tu computador, acá:\n`{ruta}`\n\n"
        f"📦 {resumen['archivos_bajados']}/{resumen['archivos_esperados']} archivos · "
        f"{resumen['productos']} productos · {resumen['clientes']} clientes · "
        f"{resumen['chats']} mensajes de chat\n"
        f"💾 {resumen['peso_mb']:.1f} MB\n\n"
        f"Adentro viene desglosado por tipo (fotos / videos / audios / "
        f"documentos), los chats uno por cliente, el catálogo en CSV, y un "
        f"LEEME.txt con el motivo que declaraste.{faltan}\n\n"
        f"El comercio NO fue notificado.",
        parse_mode="Markdown", reply_markup=volver)
    return SA_AUDIT


# ---- Alta de negocio nuevo ----

async def sa_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["sa_nuevo"] = {}
    await q.edit_message_text('Paso 1 de 3: ¿Nombre de la tienda? (ej: "Tienda Juan")')
    return SA_NUEVO_NOMBRE


async def sa_nuevo_nombre(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["sa_nuevo"]["nombre"] = update.message.text.strip()
    await update.message.reply_text(
        "Paso 2 de 3: Copia el TOKEN de tu bot.\n\n"
        "BotFather te lo da cuando creas el bot. Se ve así:\n"
        "123456789:ABCdefGHIjklmnop...\n\n"
        "Pégalo aquí:")
    return SA_NUEVO_TOKEN


async def sa_nuevo_token(update: Update, context: ContextTypes.DEFAULT_TYPE):
    token = update.message.text.strip()
    # validación mínima de formato: 123456:ABC...
    if ":" not in token or len(token) < 20:
        await update.message.reply_text(
            "Ese no se ve como un token válido (debe tener un : en el medio).\n\n"
            "Verifícalo en BotFather y pégalo de nuevo:")
        return SA_NUEVO_TOKEN
    with CentralSession() as s:
        if central.get_tenant_por_token(s, token):
            await update.message.reply_text(
                "Ese token ya lo registraste antes. Usa otro bot o verifica "
                "el que copiaste. Pega otro:")
            return SA_NUEVO_TOKEN
    context.user_data["sa_nuevo"]["token"] = token
    await update.message.reply_text(
        "Paso 3 de 3: user ID del dueño de la tienda (OBLIGATORIO).\n\n"
        "Es lo que le da acceso a /admin en su bot. Sin esto, el dueño NO podrá "
        "administrar su tienda.\n\n"
        "El dueño lo obtiene escribiéndole a @userinfobot. Pega aquí el número:")
    return SA_NUEVO_ADMIN


async def sa_nuevo_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    nuevo = context.user_data["sa_nuevo"]
    # admin_id AHORA es obligatorio: sin él, el dueño no puede usar /admin
    if not txt.isdigit():
        await update.message.reply_text(
            "⚠️ El user ID es obligatorio y debe ser un número.\n\n"
            "El dueño lo obtiene escribiéndole a @userinfobot (le devuelve algo "
            "como 'Id: 123456789'). Pega solo ese número:")
        return SA_NUEVO_ADMIN
    admin_id = int(txt)
    with CentralSession() as s:
        t = central.crear_tenant(
            s, nuevo["nombre"], nuevo["token"], admin_id=admin_id)
    _notificar_cambio()
    await update.message.reply_text(
        f"✅ ¡Listo! El negocio '{t.nombre_negocio}' ya está activo.\n"
        f"El dueño (ID {admin_id}) ya puede usar /admin en su bot.\n"
        f"Su bot debería estar respondiendo en unos segundos.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


async def sa_cerrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_text("Panel cerrado.")
    return ConversationHandler.END


async def sa_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Cancelado.")
    return ConversationHandler.END


# ---------- CONTROL DE IA Y FEATURES POR COMERCIO ----------
# El super admin decide, por negocio: si puede usar IA, hasta cuándo (temporizador),
# con qué topes de consumo, qué módulos tiene habilitados y qué límites de plan.

def _onoff(v):
    return "🟢 ON" if central._es_on(v) else "⚪ OFF"


async def sa_features(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Menú de control de IA y features de un comercio (v73 — por secciones)."""
    q = update.callback_query
    await q.answer()
    tid = context.user_data["sa_tid"]
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
        cfg = central.todas_las_config(s, tid)
        estado_ia = central.ia_estado_comercio(s, tid)
    nombre = t.nombre_negocio if t else str(tid)
    ia_lbl = "🟢 activa" if estado_ia["activa"] else f"🚫 cortada ({estado_ia['motivo']})"
    vence = cfg.get("ia_vence") or "sin límite"
    tope_usd = cfg.get("ia_tope_usd") or "sin tope"
    tope_ll = cfg.get("ia_tope_llamadas") or "sin tope"

    lineas = [f"🤖 *Control de IA y módulos — {_md(nombre)}*", "",
              f"Estado IA ahora: {ia_lbl}",
              f"IA habilitada: {_onoff(cfg.get('ia_habilitada'))}",
              f"Vence IA: {vence}",
              f"Tope USD/ciclo: {tope_usd}",
              f"Tope llamadas/ciclo: {tope_ll}", ""]

    botones = [
        [InlineKeyboardButton(
            f"IA: {_onoff(cfg.get('ia_habilitada'))} (tocar para cambiar)",
            callback_data="feat:toggle:ia_habilitada")],
        [InlineKeyboardButton("⏳ Temporizador IA (días)", callback_data="feat:ask:ia_vence")],
        [InlineKeyboardButton("💵 Tope USD/ciclo", callback_data="feat:ask:ia_tope_usd"),
         InlineKeyboardButton("🔢 Tope llamadas", callback_data="feat:ask:ia_tope_llamadas")],
        [InlineKeyboardButton("♻️ Reiniciar ciclo de consumo", callback_data="feat:ciclo")],
    ]

    # v73 — el resto de los módulos, agrupados por sección, sacados de
    # central.SECCIONES_MODULOS (una sola fuente de verdad; agregar un módulo
    # nuevo en central.py alcanza para que aparezca acá solo).
    for etiqueta_seccion, claves in central.SECCIONES_MODULOS:
        if etiqueta_seccion == "🧠 Soporte / Asistente IA" or not claves:
            continue  # la IA ya tiene su bloque propio arriba
        lineas.append(f"*{etiqueta_seccion}*")
        fila = []
        for nombre_clave, clave in claves:
            estado = _onoff(cfg.get(clave))
            lineas.append(f"  {nombre_clave}: {estado}")
            fila.append(InlineKeyboardButton(
                f"{nombre_clave} {estado}", callback_data=f"feat:toggle:{clave}"))
            if len(fila) == 2:
                botones.append(fila)
                fila = []
        if fila:
            botones.append(fila)
        lineas.append("")

    lineas.append("*Límites de plan:*")
    lineas.append(f"Productos: {cfg.get('max_productos') or '∞'} · "
                  f"Canales: {cfg.get('max_canales') or '∞'} · "
                  f"Suscrip.: {cfg.get('max_suscripciones') or '∞'}")

    botones.append([InlineKeyboardButton("📦 Máx productos", callback_data="feat:ask:max_productos"),
                     InlineKeyboardButton("📢 Máx canales", callback_data="feat:ask:max_canales")])
    botones.append([InlineKeyboardButton("⭐ Máx suscripciones", callback_data="feat:ask:max_suscripciones")])
    botones.append([InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")])

    txt = "\n".join(lineas)
    kb = InlineKeyboardMarkup(botones)
    await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    return SA_FEATURES


async def sa_feat_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Toggles y solicitudes de input del menú de features."""
    q = update.callback_query
    await q.answer()
    partes = q.data.split(":")
    sub = partes[1]
    tid = context.user_data["sa_tid"]

    if sub == "toggle":
        clave = partes[2]
        with CentralSession() as s:
            actual = central.get_tenant_config(s, tid, clave)
            nuevo = "off" if central._es_on(actual) else "on"
            central.set_tenant_config(s, tid, clave, nuevo)
        # si se apagó la IA manualmente, avisar a dueño y super admin
        if clave == "ia_habilitada" and nuevo == "off":
            await _avisar_corte_ia(context, tid, "deshabilitada")
        return await sa_features(update, context)

    if sub == "ciclo":
        # marca el inicio del ciclo de conteo AHORA (resetea topes de consumo)
        from datetime import datetime as _dt
        with CentralSession() as s:
            central.set_tenant_config(s, tid, "ia_ciclo_desde", _dt.now(timezone.utc).isoformat())
        await q.answer("♻️ Ciclo de consumo reiniciado.", show_alert=True)
        return await sa_features(update, context)

    if sub == "ask":
        clave = partes[2]
        context.user_data["feat_clave"] = clave
        prompts = {
            "ia_vence": ("⏳ ¿Cuántos DÍAS de IA desde hoy? (ej: 30). "
                         "Escribe 0 para quitar el temporizador."),
            "ia_tope_usd": ("💵 Tope de gasto de IA por ciclo, en USD (ej: 10). "
                            "0 para quitar el tope."),
            "ia_tope_llamadas": ("🔢 Tope de llamadas de IA por ciclo (ej: 5000). "
                                 "0 para quitar el tope."),
            "max_productos": "📦 Máximo de productos (número). 0 = sin límite.",
            "max_canales": "📢 Máximo de canales (número). 0 = sin límite.",
            "max_suscripciones": "⭐ Máximo de suscripciones (número). 0 = sin límite.",
        }
        await q.edit_message_text(prompts.get(clave, "Escribe el valor:"))
        return SA_FEAT_INPUT
    return SA_FEATURES


async def sa_feat_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el valor numérico para la clave elegida del menú de features."""
    txt = (update.message.text or "").strip()
    clave = context.user_data.get("feat_clave")
    tid = context.user_data.get("sa_tid")
    if not clave or not tid:
        await update.message.reply_text("Sesión perdida, vuelve a /superadmin.")
        return SA_MENU
    if not txt.lstrip("-").isdigit() and clave != "ia_tope_usd":
        await update.message.reply_text("Escribe un número.")
        return SA_FEAT_INPUT

    with CentralSession() as s:
        if clave == "ia_vence":
            dias = int(txt) if txt.isdigit() else 0
            if dias <= 0:
                central.set_tenant_config(s, tid, "ia_vence", None)
                msg = "Temporizador de IA quitado."
            else:
                vence = datetime.now(timezone.utc) + timedelta(days=dias)
                central.set_tenant_config(s, tid, "ia_vence", vence.isoformat())
                # al poner temporizador, arrancar el ciclo de conteo también
                central.set_tenant_config(
                    s, tid, "ia_ciclo_desde", datetime.now(timezone.utc).isoformat())
                msg = f"IA habilitada por {dias} días (vence {vence.strftime('%Y-%m-%d')})."
        else:
            # topes y límites: 0 = quitar
            try:
                val = float(txt) if clave == "ia_tope_usd" else int(txt)
            except Exception:
                val = 0
            if val <= 0:
                central.set_tenant_config(s, tid, clave, None)
                msg = "Límite/tope quitado."
            else:
                central.set_tenant_config(s, tid, clave, str(val))
                msg = "Valor guardado."
    await update.message.reply_text(
        f"✅ {msg}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver a features", callback_data=f"sat:{tid}")]]))
    return SA_TENANT_DET


async def _avisar_corte_ia(context, tid, motivo):
    """
    Avisa al DUEÑO del comercio y al SUPER ADMIN que la IA de ese negocio se
    cortó (por deshabilitación, vencimiento o tope). Silencioso ante fallos.
    """
    motivos = {
        "deshabilitada": "fue deshabilitada por la plataforma",
        "vencida": "llegó a su fecha de vencimiento",
        "tope_usd": "alcanzó el tope de gasto del ciclo",
        "tope_llamadas": "alcanzó el tope de llamadas del ciclo",
    }
    detalle = motivos.get(motivo, motivo)
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
        nombre = t.nombre_negocio if t else str(tid)
        admin_id = t.admin_id if t else None
    # aviso al dueño del comercio
    if admin_id and _bots_activos is not None:
        tb = _bots_activos.get(tid)
        if tb is not None and getattr(tb, "app", None) is not None:
            try:
                await tb.app.bot.send_message(
                    chat_id=int(admin_id),
                    text=(f"🤖 El servicio de IA de tu bot se pausó: {detalle}. "
                          "El resto del bot sigue funcionando con normalidad. "
                          "Contáctanos para reactivarlo."))
            except Exception:
                pass
    # aviso al super admin (tú)
    if _master_bot is not None and SUPER_ADMIN_ID:
        try:
            await _master_bot.send_message(
                chat_id=int(SUPER_ADMIN_ID),
                text=f"🤖 IA cortada para «{nombre}» (tenant {tid}): {detalle}.")
        except Exception:
            pass


async def sa_tenant_canales(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Métricas de crecimiento de los canales/grupos de UN negocio, vistas desde el
    superadmin. Reusa repo.metricas_grupo / metricas_canal sobre la BD aislada
    del tenant. Solo números (totales y variación); nunca listas de personas.
    """
    q = update.callback_query
    await q.answer()
    tid = context.user_data["sa_tid"]
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
        nombre = t.nombre_negocio if t else f"tenant {tid}"
    TSession = _abrir_bd_tenant(tid)
    if TSession is None:
        await q.edit_message_text(
            f"📡 {nombre}\n\nEste negocio aún no tiene actividad "
            "(o su bot no ha arrancado).",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
        return SA_TENANT_DET
    lineas = [f"📡 CANALES/GRUPOS DE: {nombre}", ""]
    with TSession() as ts:
        canales = repo.listar_canales(ts)
        if not canales:
            lineas.append("(este negocio no tiene canales/grupos vinculados)")
        for c in canales:
            nom = c.nombre or c.chat_id
            if c.tipo == "conversacion":
                m = repo.metricas_grupo(ts, c.id)
                lineas.append(f"👥 {nom} (grupo)")
                lineas.append(
                    f"   24h: +{m['dia']['altas']}/-{m['dia']['bajas']}  "
                    f"7d: +{m['semana']['altas']}/-{m['semana']['bajas']}  "
                    f"30d: +{m['mes']['altas']}/-{m['mes']['bajas']}")
                lineas.append(
                    f"   Histórico neto: {m['total']['neto']:+d}")
                if m.get("desde"):
                    lineas.append(
                        f"   (datos desde {m['desde'].strftime('%d/%m/%Y')})")
            else:
                m = repo.metricas_canal(ts, c.id)
                actual = m["actual"] if m["actual"] is not None else "—"
                lineas.append(f"📢 {nom} (canal) — suscriptores: {actual}")
                lineas.append(
                    f"   Neto 24h: {m['dia']:+d}  7d: {m['semana']:+d}  "
                    f"30d: {m['mes']:+d}  histórico: {m['total']:+d}")
                if m.get("desde"):
                    lineas.append(
                        f"   (datos desde {m['desde'].strftime('%d/%m/%Y')})")
            lineas.append("")
    await q.edit_message_text(
        "\n".join(lineas).strip(),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
    return SA_TENANT_DET


async def sa_tenant_consumo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Consumo de IA de UN negocio (para facturar): llamadas, tokens y costo USD en
    24h / 7d / 30d, más el desglose por modelo del último mes. Reusa
    repo.consumo_ia_desde / consumo_ia_por_modelo sobre la BD del tenant.
    """
    q = update.callback_query
    await q.answer()
    tid = context.user_data["sa_tid"]
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
        nombre = t.nombre_negocio if t else f"tenant {tid}"
    TSession = _abrir_bd_tenant(tid)
    if TSession is None:
        await q.edit_message_text(
            f"💸 {nombre}\n\nSin actividad de IA todavía.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
        return SA_TENANT_DET
    ahora = datetime.now(timezone.utc)
    lineas = [f"💸 CONSUMO IA DE: {_md(nombre)}", ""]
    with TSession() as ts:
        for etiqueta, dias in (("Últimas 24 h", 1), ("Últimos 7 días", 7),
                               ("Últimos 30 días", 30)):
            c = repo.consumo_ia_desde(ts, ahora - timedelta(days=dias))
            tok = (c["prompt_tokens"] or 0) + (c["completion_tokens"] or 0)
            lineas.append(
                f"*{etiqueta}*: {c['llamadas']} llamadas · {tok} tokens · "
                f"US${c['costo_usd']:.4f}")
        lineas.append("")
        lineas.append("Por modelo (últimos 30 días):")
        por_mod = repo.consumo_ia_por_modelo(ts, ahora - timedelta(days=30))
        if por_mod:
            for pm in por_mod:
                lineas.append(
                    f"  • {pm['modelo']}: {pm['llamadas']} llam · "
                    f"US${pm['costo_usd']:.4f}")
        else:
            lineas.append("  (sin llamadas en el período)")
    await q.edit_message_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
    return SA_TENANT_DET


async def sa_salud(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Salud + consumo de TODA la plataforma: negocios activos/inactivos, cuántos
    por vencer, y el consumo IA agregado del último mes sumando todos los
    negocios (para tener el costo total de la plataforma de un vistazo).
    """
    q = update.callback_query
    await q.answer()
    with CentralSession() as s:
        r = central.resumen(s)
        venc = central.vencidos(s)
        tenants = central.listar_tenants(s)
    ahora = datetime.now(timezone.utc)
    desde = ahora - timedelta(days=30)
    # sumar consumo IA e INGRESOS de todos los negocios (cada uno en su BD aislada)
    tot_llamadas, tot_costo = 0, 0.0
    ingresos_plataforma = 0
    ranking = []  # (nombre, ingresos) para el top de negocios por ventas
    for t in tenants:
        TSession = _abrir_bd_tenant(t.id)
        if TSession is None:
            continue
        try:
            with TSession() as ts:
                c = repo.consumo_ia_desde(ts, desde)
                tot_llamadas += c["llamadas"] or 0
                tot_costo += c["costo_usd"] or 0.0
                st = repo.estadisticas(ts)
                ing = st.get("ingresos") or 0
                ingresos_plataforma += ing
                ranking.append((t.nombre_negocio, ing))
        except Exception:
            pass

    def _clp(n):
        return "$" + f"{int(n):,}".replace(",", ".")

    ranking.sort(key=lambda x: x[1], reverse=True)
    top = ranking[:3]
    top_txt = "\n".join(
        f"  {i+1}. {_md(nom)}: {_clp(ing)}" for i, (nom, ing) in enumerate(top)
        if ing > 0) or "  (sin ventas confirmadas aún)"

    txt = (
        "📈 *Salud de la plataforma*\n\n"
        f"Negocios totales: {r['total']}\n"
        f"✅ Activos: {r['activos']}\n"
        f"🚫 Inactivos: {r['inactivos']}\n"
        f"⏰ Vencidos (pendientes de corte): {len(venc)}\n\n"
        "💰 *Ingresos confirmados (todos los negocios)*\n"
        f"Total plataforma: {_clp(ingresos_plataforma)}\n"
        "🏆 Top negocios por ventas:\n"
        f"{top_txt}\n\n"
        "💸 *Consumo IA agregado (últimos 30 días)*\n"
        f"Llamadas totales: {tot_llamadas}\n"
        f"Costo total plataforma: US${tot_costo:.4f}")
    await q.edit_message_text(
        txt, parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


async def sa_estados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Estado operativo de cada bot: si el tenant está activo (encendido) o cortado,
    su vencimiento y el estado de su IA. Es la foto rápida para saber qué está
    corriendo sin entrar negocio por negocio.
    """
    q = update.callback_query
    await q.answer()
    with CentralSession() as s:
        tenants = central.listar_tenants(s)
        lineas = ["🔌 *Estado de los bots*", ""]
        if not tenants:
            lineas.append("(sin negocios aún)")
        for t in tenants:
            estado_ia = central.ia_estado_comercio(s, t.id)
            enc = "🟢 ON" if t.activo else "🔴 OFF"
            ia = "IA✅" if estado_ia["activa"] else f"IA🚫({estado_ia['motivo']})"
            venc = (t.fecha_vencimiento.strftime("%d/%m/%y")
                    if t.fecha_vencimiento else "sin venc.")
            lineas.append(
                f"{enc}  {_md(t.nombre_negocio)}  ·  {ia}  ·  vence {venc}")
    await q.edit_message_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


async def sa_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Pide el texto a difundir a TODOS los dueños de negocio."""
    q = update.callback_query
    await q.answer()
    await q.edit_message_text(
        "📢 *Mensaje a todos los dueños*\n\n"
        "Escribe el mensaje que quieres enviarles. Le llegará al chat de cada "
        "dueño de negocio (por el bot de su propia tienda).\n\n"
        "Útil para avisos de mantención, cambios de precio, novedades.\n\n"
        "Escribe /cancel para abortar.",
        parse_mode="Markdown")
    return SA_BROADCAST_INPUT


async def sa_broadcast_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Envía el mensaje a los admins de todos los negocios activos."""
    texto = (update.message.text or "").strip()
    if len(texto) < 2:
        await update.message.reply_text("Mensaje muy corto. Escríbelo de nuevo o /cancel.")
        return SA_BROADCAST_INPUT
    with CentralSession() as s:
        tenants = central.listar_tenants(s, solo_activos=True)
    enviados, fallidos = 0, 0
    cuerpo = f"📢 Mensaje de la plataforma:\n\n{texto}"
    for t in tenants:
        if not t.admin_id:
            continue
        tb = _bots_activos.get(t.id) if _bots_activos else None
        # se envía por el bot del propio negocio (el dueño ya habla con ese bot)
        if tb is not None and getattr(tb, "app", None) is not None:
            try:
                await tb.app.bot.send_message(chat_id=int(t.admin_id), text=cuerpo)
                enviados += 1
            except Exception:
                fallidos += 1
        else:
            fallidos += 1
    await update.message.reply_text(
        f"✅ Broadcast enviado.\n"
        f"Entregados: {enviados}  ·  No entregados: {fallidos}\n"
        f"(los no entregados suelen ser bots apagados o dueños que nunca "
        f"iniciaron su bot).",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


async def sa_dm_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Pide el texto de un mensaje directo al dueño de UN negocio puntual."""
    q = update.callback_query
    await q.answer()
    tid = context.user_data.get("sa_tid")
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
    if not t or not t.admin_id:
        await q.edit_message_text(
            "Este negocio no tiene un dueño (admin_id) configurado, así que no "
            "hay a quién escribirle.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
        return SA_TENANT_DET
    await q.edit_message_text(
        f"✉️ *Mensaje al dueño de {_md(t.nombre_negocio)}*\n\n"
        "Escribe el mensaje. Le llegará por el bot de su tienda.\n\n"
        "Escribe /cancel para abortar.",
        parse_mode="Markdown")
    return SA_DM_INPUT


async def sa_dm_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Envía el mensaje directo al dueño del negocio seleccionado."""
    texto = (update.message.text or "").strip()
    tid = context.user_data.get("sa_tid")
    if len(texto) < 2:
        await update.message.reply_text("Mensaje muy corto. Escríbelo de nuevo o /cancel.")
        return SA_DM_INPUT
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
    ok = False
    if t and t.admin_id:
        tb = _bots_activos.get(tid) if _bots_activos else None
        if tb is not None and getattr(tb, "app", None) is not None:
            try:
                await tb.app.bot.send_message(
                    chat_id=int(t.admin_id),
                    text=f"✉️ Mensaje de la plataforma:\n\n{texto}")
                ok = True
            except Exception:
                ok = False
    msg = ("✅ Mensaje entregado al dueño." if ok else
           "⚠️ No se pudo entregar (el bot del negocio debe estar encendido y "
           "el dueño debe haber iniciado su bot al menos una vez).")
    await update.message.reply_text(
        msg, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data=f"sat:{tid}")]]))
    return SA_TENANT_DET


async def sa_global(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Submenú de control GLOBAL de IA (afecta a todos los negocios activos)."""
    q = update.callback_query
    await q.answer()
    with CentralSession() as s:
        tenants = central.listar_tenants(s, solo_activos=True)
        con_ia = sum(
            1 for t in tenants
            if central.ia_estado_comercio(s, t.id)["activa"])
    txt = (
        "🌐 *Control global de IA*\n\n"
        f"Negocios activos: {len(tenants)}\n"
        f"Con IA disponible ahora: {con_ia}\n\n"
        "Estas acciones afectan a TODOS los negocios activos a la vez. "
        "Úsalas con criterio.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 Prender IA a TODOS", callback_data="glob:ia_on")],
        [InlineKeyboardButton("🔴 Apagar IA a TODOS", callback_data="glob:ia_off")],
        [InlineKeyboardButton("♻️ Reiniciar ciclo de consumo a TODOS",
                              callback_data="glob:ciclo")],
        [InlineKeyboardButton("← Volver", callback_data="sa_menu")],
    ])
    await q.edit_message_text(txt, parse_mode="Markdown", reply_markup=kb)
    return SA_MENU


async def sa_global_accion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ejecuta la acción global elegida y reporta el resultado."""
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":")[1]
    with CentralSession() as s:
        if accion == "ia_on":
            afectados = central.ia_global(s, encender=True)
            msg = f"🟢 IA prendida en {len(afectados)} negocio(s)."
        elif accion == "ia_off":
            afectados = central.ia_global(s, encender=False)
            msg = f"🔴 IA apagada en {len(afectados)} negocio(s)."
        elif accion == "ciclo":
            n = central.reiniciar_ciclo_todos(s)
            msg = f"♻️ Ciclo de consumo reiniciado en {n} negocio(s)."
        else:
            msg = "Acción desconocida."
    await q.edit_message_text(
        f"✅ {msg}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


async def sa_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    👤 Cambiar el dueño (admin_id) de un negocio (v52).

    Por qué hacía falta: si el admin_id guardado no es la cuenta real del dueño,
    el bot NO lo reconoce y todo el panel /admin le queda cerrado, sin forma de
    arreglarlo desde ningún lado. Le pasó a Alvaro con PapelArte y no había cómo
    corregirlo: el dato solo se podía fijar al CREAR el negocio.

    Acepta dos formas de indicar al dueño, para no depender de tipear bien un
    número de 10 dígitos:
      - pegar el user_id, o
      - REENVIAR un mensaje de esa persona (el bot lee el id del reenvío).
    """
    q = update.callback_query
    if not _es_super(update):
        return await q.answer("⛔ Solo el super admin.", show_alert=True)
    await q.answer()
    tid = context.user_data.get("sa_tid")
    with CentralSession() as s:
        t = central.get_tenant(s, tid)
    if not t:
        return await sa_lista(update, context)
    await q.edit_message_text(
        f"👤 *Cambiar el dueño de «{_md(t.nombre_negocio)}»*\n\n"
        f"Admin ID actual: `{t.admin_id or '—'}`\n\n"
        "El dueño es quien puede abrir /admin en ese bot. Si este número no es "
        "su cuenta real, el bot no lo reconoce y el panel le queda cerrado.\n\n"
        "Tienes dos formas de indicarlo:\n"
        "1️⃣ Pega su *user\\_id* (el número que ve al escribir /id en su bot), o\n"
        "2️⃣ *Reenvíame un mensaje suyo* y saco el id del reenvío.\n\n"
        "(Para cancelar: /superadmin)",
        parse_mode="Markdown")
    return SA_ADMIN_INPUT


async def sa_admin_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el nuevo admin_id: como número, o leído de un mensaje reenviado."""
    tid = context.user_data.get("sa_tid")
    msg = update.message
    nuevo_id = None

    # opción 2: mensaje reenviado -> sacamos el id del autor original
    origen = getattr(msg, "forward_origin", None)
    if origen is not None:
        remitente = getattr(origen, "sender_user", None)
        if remitente is not None:
            nuevo_id = remitente.id
        else:
            # el autor original oculta su cuenta en los reenvíos
            await msg.reply_text(
                "⚠️ Esa persona tiene la privacidad activada: sus reenvíos no "
                "muestran el id. Pídele que escriba /id en el bot y te pase el "
                "número, y pégalo acá.")
            return SA_ADMIN_INPUT
    else:
        # opción 1: lo escribió a mano
        txt = (msg.text or "").strip()
        if not txt.lstrip("-").isdigit():
            await msg.reply_text(
                "Eso no es un user_id. Pega el número, o reenvíame un mensaje "
                "de esa persona:")
            return SA_ADMIN_INPUT
        nuevo_id = int(txt)

    with CentralSession() as s:
        t = central.actualizar_tenant(s, tid, admin_id=nuevo_id)
        nombre = t.nombre_negocio if t else "el negocio"

    await msg.reply_text(
        f"✅ Dueño de «{_md(nombre)}» actualizado a `{nuevo_id}`.\n\n"
        "⚠️ *Reinicia el bot* (`run.py`) para que el cambio tome efecto: el "
        "admin\\_id se lee al arrancar.\n\n"
        "Después, esa persona debe poder abrir /admin normalmente.",
        parse_mode="Markdown")
    return await _volver_a_tenant(update, context)


async def _volver_a_tenant(update, context):
    """Vuelve al detalle del negocio tras una edición."""
    context.user_data.pop("sa_admin_paso", None)
    return SA_TENANT_DET


async def sa_carpeta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra la carpeta actual de evidencias y ofrece cambiarla."""
    q = update.callback_query
    if not _es_super(update):
        return await q.answer("⛔ Solo el super admin.", show_alert=True)
    await q.answer()
    with CentralSession() as s:
        carpeta = central.get_carpeta_auditoria(s)
    await q.edit_message_text(
        "📁 *Carpeta de evidencias*\n\n"
        "Es donde caen los ZIP cuando descargas todo un negocio desde la "
        "auditoría. Está en la máquina donde corre el bot (o sea, tu "
        "computador): el ZIP queda directo en tu disco.\n\n"
        f"Ahora mismo es:\n`{_md(carpeta)}`\n\n"
        "Para cambiarla, escribe la ruta nueva (ej: "
        "`C:\\\\Users\\\\Alvaro\\\\Desktop\\\\evidencias`). La creo si no existe. "
        "O /cancel para dejarla como está.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_CARPETA_INPUT


async def sa_carpeta_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe la ruta nueva, la valida (que se pueda escribir) y la guarda."""
    ruta = (update.message.text or "").strip()
    with CentralSession() as s:
        ok, detalle = central.set_carpeta_auditoria(s, ruta)
    if not ok:
        await update.message.reply_text(
            f"⚠️ {detalle}\n\nProba con otra ruta, o /cancel.")
        return SA_CARPETA_INPUT
    await update.message.reply_text(
        f"✅ Listo. Las evidencias ahora se guardarán en:\n`{_md(detalle)}`",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("← Volver", callback_data="sa_menu")]]))
    return SA_MENU


async def sa_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    💾 Backup (v44): comprime central.db + todas las BDs de data/ en un ZIP y
    lo manda al chat del super admin. Con SQLite el archivo ES la base: tener
    este ZIP a mano es la diferencia entre 'perdí todo' y 'restauro en 1 minuto'.
    El .env NO va en el backup (los tokens no viajan por el chat).
    """
    import io
    import zipfile
    from pathlib import Path

    q = update.callback_query
    if not _es_super(update):
        return await q.answer("⛔ Solo el super admin.", show_alert=True)
    await q.answer("Armando backup…")

    buf = io.BytesIO()
    n = 0
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            central_db = os.getenv("CENTRAL_DB", "central.db")
            if Path(central_db).exists():
                zf.write(central_db, arcname=Path(central_db).name)
                n += 1
            data_dir = Path("data")
            if data_dir.exists():
                for db in sorted(data_dir.glob("*.db")):
                    zf.write(db, arcname=f"data/{db.name}")
                    n += 1
        buf.seek(0)
        fecha = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
        await context.bot.send_document(
            chat_id=q.message.chat_id, document=buf,
            filename=f"backup_tienda_bot_{fecha}.zip",
            caption=(f"💾 Backup de {n} base(s) de datos.\n"
                     "Guárdalo en un lugar seguro. El .env NO viene incluido "
                     "(los tokens no viajan por el chat)."))
    except Exception as e:
        await q.message.reply_text(f"⚠️ No se pudo generar el backup: {e}")
    return SA_MENU


def build_conversation():
    return ConversationHandler(
        entry_points=[CommandHandler("superadmin", cmd_superadmin)],
        states={
            SA_MENU: [
                CallbackQueryHandler(sa_lista, pattern=r"^sa_lista$"),
                CallbackQueryHandler(sa_nuevo, pattern=r"^sa_nuevo$"),
                CallbackQueryHandler(sa_salud, pattern=r"^sa_salud$"),
                CallbackQueryHandler(sa_estados, pattern=r"^sa_estados$"),
                CallbackQueryHandler(sa_broadcast, pattern=r"^sa_broadcast$"),
                CallbackQueryHandler(sa_global, pattern=r"^sa_global$"),
                CallbackQueryHandler(sa_global_accion, pattern=r"^glob:"),
                CallbackQueryHandler(sa_cortes, pattern=r"^sa_cortes$"),
                CallbackQueryHandler(sa_backup, pattern=r"^sa_backup$"),
                CallbackQueryHandler(sa_carpeta, pattern=r"^sa_carpeta$"),
                CallbackQueryHandler(sa_tenant, pattern=r"^sat:"),
                CallbackQueryHandler(_menu, pattern=r"^sa_menu$"),
                CallbackQueryHandler(sa_cerrar, pattern=r"^sa_cerrar$"),
            ],
            SA_TENANT_DET: [
                CallbackQueryHandler(sa_auditar, pattern=r"^sact:auditar$"),
                CallbackQueryHandler(sa_features, pattern=r"^sact:features$"),
                CallbackQueryHandler(sa_tenant_canales, pattern=r"^sact:canales$"),
                CallbackQueryHandler(sa_tenant_consumo, pattern=r"^sact:consumo$"),
                CallbackQueryHandler(sa_dm_start, pattern=r"^sact:dm$"),
                CallbackQueryHandler(sa_admin_start, pattern=r"^sact:admin$"),
                CallbackQueryHandler(sa_tenant_accion, pattern=r"^sact:"),
                CallbackQueryHandler(sa_tenant, pattern=r"^sat:"),
                CallbackQueryHandler(sa_lista, pattern=r"^sa_lista$"),
            ],
            SA_FEATURES: [
                CallbackQueryHandler(sa_feat_accion, pattern=r"^feat:"),
                CallbackQueryHandler(sa_tenant, pattern=r"^sat:"),
            ],
            SA_FEAT_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_feat_input)],
            SA_BROADCAST_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_broadcast_input)],
            SA_ADMIN_INPUT: [
                MessageHandler(filters.ALL & ~filters.COMMAND, sa_admin_input),
            ],
            SA_DM_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_dm_input)],
            SA_AUDIT: [
                CallbackQueryHandler(sa_auditar, pattern=r"^sact:auditar$"),
                CallbackQueryHandler(sa_audit_ver_archivo, pattern=r"^auditfile:"),
                CallbackQueryHandler(sa_audit_cliente, pattern=r"^auditcli:"),
                CallbackQueryHandler(sa_audit_accion, pattern=r"^audit:"),
                CallbackQueryHandler(sa_tenant, pattern=r"^sat:"),
            ],
            SA_AUDIT_MOTIVO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_audit_motivo)],
            SA_VENC_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_venc_input)],
            SA_CARPETA_INPUT: [
                CallbackQueryHandler(_menu, pattern=r"^sa_menu$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_carpeta_input)],
            SA_NUEVO_NOMBRE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_nuevo_nombre)],
            SA_NUEVO_TOKEN: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_nuevo_token)],
            SA_NUEVO_ADMIN: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, sa_nuevo_admin)],
        },
        fallbacks=[CommandHandler("cancel", sa_cancel)],
        allow_reentry=True,
    )
