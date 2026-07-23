"""
Runner multi-tenant.

Levanta:
  - El BOT MAESTRO (super admin) para que Alvaro gestione negocios.
  - Un BOT por cada tenant activo, cada uno con su propia BD aislada.

Cuando agregas/activas/desactivas un negocio desde el super admin, el runner
recarga los bots automáticamente (arranca los nuevos, apaga los desactivados).

Uso:  python -m bot.runner   (o  python run.py)
"""
import os
import asyncio
import logging
from pathlib import Path
from dotenv import load_dotenv
from telegram.ext import (ApplicationBuilder, ChatMemberHandler,
                          ChatJoinRequestHandler)
from telegram import (
    BotCommand, BotCommandScopeDefault, BotCommandScopeChat,
    BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats,
    InlineKeyboardButton, InlineKeyboardMarkup, ChatMember,
)

from .db.models import init_engine, init_central, make_session, _aware
from .keyboards import fmt_clp
from .db import central, repo
from .handlers import tienda, admin
from . import superadmin
from . import edad
from . import vigilancia
from .logging_setup import setup_logging, registrar_error

setup_logging()
log = logging.getLogger("runner")

DATA_DIR = "data"


def _fallo_permanente(exc):
    """
    True si el error de Telegram es PERMANENTE (reintentar no lo arregla):
    el usuario bloqueó al bot, el chat ya no existe, o el bot fue expulsado.
    Se detecta por el tipo (Forbidden) y por los textos clásicos de BadRequest.
    Los errores de red/timeout NO son permanentes (esos sí se reintentan).
    """
    try:
        from telegram.error import Forbidden, BadRequest
        if isinstance(exc, Forbidden):
            return True
        if isinstance(exc, BadRequest):
            msg = str(exc).lower()
            return ("chat not found" in msg or "user is deactivated" in msg
                    or "bot was kicked" in msg or "peer_id_invalid" in msg)
    except Exception:
        pass
    return False


def _intervalo_banco(get_config):
    """
    v92 — Intervalo en segundos entre publicaciones del banco de fotos.

    'Ambas opciones' de cadencia: si el dueño configuró `foto_banco_dias` (>0),
    manda días; si no, se usa `foto_banco_horas` (default 6). `get_config` es un
    callable (clave, default) -> str, para no atar este helper puro a la sesión.
    """
    try:
        dias = int(get_config("foto_banco_dias", "0") or 0)
    except (TypeError, ValueError):
        dias = 0
    if dias > 0:
        return dias * 86400
    try:
        horas = int(get_config("foto_banco_horas", "6") or 6)
    except (TypeError, ValueError):
        horas = 6
    return max(1, horas) * 3600


def _formato_alternado(ia_prev_ts, foto_prev_ts, ahora, intervalo):
    """
    v92 — FUNCIÓN PURA del modo alternancia (foto ↔ texto sin repetir formato).

    Devuelve qué formato toca publicar en este canal:
      - None  -> aún no pasó `intervalo` desde la última publicación (de CUALQUIER
                 tipo): no toca publicar nada todavía.
      - 'ia'   -> toca TEXTO (el último publicado fue una foto).
      - 'foto' -> toca FOTO (el último fue texto, o nunca publicó nada: arranca en
                  foto, que es lo que pidió Abby).

    Un solo ritmo coordinado: no importa cuál de los dos relojes se mire, ambos
    comparten el mismo `intervalo` y se turnan.
    """
    ia_prev = ia_prev_ts or 0
    foto_prev = foto_prev_ts or 0
    if ahora - max(ia_prev, foto_prev) < intervalo:
        return None
    if foto_prev > ia_prev:
        return "ia"      # el último fue foto -> ahora texto
    if ia_prev > foto_prev:
        return "foto"    # el último fue texto -> ahora foto
    return "foto"        # nunca publicó -> arranca con foto


async def _con_reintentos(corutina_factory, descripcion="operación",
                          intentos=5, base=1.0, tope=30.0):
    """
    Ejecuta una operación async con reintentos y backoff exponencial acotado.

    - corutina_factory: función SIN argumentos que devuelve una corutina fresca
      en cada intento (no una corutina ya creada, que solo se puede await 1 vez).
    - intentos: cuántas veces probar antes de rendirse.
    - base/tope: espera = min(base * 2**(n-1), tope) segundos entre intentos.

    Si se agotan los intentos, re-lanza la última excepción para que el llamador
    decida (típicamente, abortar el arranque con un error claro).
    """
    ultima_exc = None
    for n in range(1, intentos + 1):
        try:
            return await corutina_factory()
        except Exception as e:
            ultima_exc = e
            if n >= intentos:
                break
            espera = min(base * (2 ** (n - 1)), tope)
            log.warning(
                f"Fallo en {descripcion} (intento {n}/{intentos}): {e}. "
                f"Reintentando en {espera:.0f}s…")
            await asyncio.sleep(espera)
    log.error(f"{descripcion} falló tras {intentos} intentos.")
    raise ultima_exc


class TenantBot:
    """Envuelve la Application de python-telegram-bot para un negocio."""

    def __init__(self, tenant, central_session=None):
        self.tenant_id = tenant.id
        self.nombre = tenant.nombre_negocio
        self.token = tenant.bot_token
        self.admin_id = tenant.admin_id
        self.CentralSession = central_session  # para consultar config de plataforma
        self.app = None
        self.engine = None   # engine SQLite de ESTA tienda; se suelta en stop()

    def _perm(self, clave, default=True):
        """
        v73 — Chequea un permiso feat_* de plataforma (control del super admin).
        Si no hay CentralSession a mano (no debería pasar en producción), no
        bloquea nada: default=True para no dejar un negocio a oscuras por un
        problema de conexión a central.db.
        """
        if not self.CentralSession:
            return default
        try:
            with self.CentralSession() as s:
                return central.feature_habilitada(s, self.tenant_id, clave)
        except Exception as e:
            log.warning(f"[{self.nombre}] no se pudo leer permiso {clave}: {e}")
            return default

    async def start(self):
        Path(DATA_DIR).mkdir(exist_ok=True)
        db_path = central.path_bd_tenant(self.tenant_id, DATA_DIR)
        engine = init_engine(db_path)
        self.engine = engine   # se libera en stop() para poder archivar el .db
        Session = make_session(engine)

        # seed mínimo de config del negocio (datos de pago, textos)
        with Session() as s:
            if repo.get_config(s, "admin_id") is None and self.admin_id:
                repo.set_config(s, "admin_id", str(self.admin_id))
            if repo.get_config(s, "instrucciones_pago") is None:
                repo.set_config(
                    s, "instrucciones_pago",
                    "🏦 Transferencia:\nBanco: (configura en /admin)\nCuenta: (número)")
            if repo.get_config(s, "texto_bienvenida") is None:
                repo.set_config(
                    s, "texto_bienvenida",
                    f"¡Hola! 👋 Bienvenido a {self.nombre}. Elige una categoría:")
            # aviso de privacidad del chat IA (editable ENTERO desde /admin;
            # default genérico que sirve para cualquier rubro). Requisito de la
            # Ley 21.719: el cliente debe saber que se guardan sus conversaciones.
            if repo.get_config(s, "aviso_privacidad_chat") is None:
                repo.set_config(
                    s, "aviso_privacidad_chat",
                    "🔒 Para darte una mejor atención, este asistente puede "
                    "recordar tus conversaciones y compras anteriores. "
                    "Si prefieres que borremos tu historial, avísanos.")

        # inyectar sesión, nombre y admin en bot_data (propio de CADA bot;
        # antes eran globales compartidas y el último negocio pisaba a todos)
        self.app = ApplicationBuilder().token(self.token).build()
        self.app.bot_data["Session"] = Session
        self.app.bot_data["nombre"] = self.nombre
        self.app.bot_data["admin_id"] = self.admin_id
        # contexto de plataforma: permite consultar la config del comercio
        # (IA habilitada, temporizador, topes) desde la capa de IA.
        self.app.bot_data["CentralSession"] = self.CentralSession
        self.app.bot_data["tenant_id"] = self.tenant_id
        # v74 — país/moneda del negocio, cacheado: los handlers pintan
        # decenas de precios por pantalla y no van a pegarle a la BD en
        # cada uno. admin.pais_elegido() invalida este caché al cambiarlo.
        with Session() as _s:
            self.app.bot_data["pais"] = repo.pais_negocio(_s)
        # middleware de edad PRIMERO (group -1 + botón de confirmación)
        edad.register(self.app)
        self.app.add_handler(admin.build_conversation())
        tienda.register(self.app)
        # vigilancia de grupos (group=-2 propio: corre ANTES que todo y corta
        # si borra; en v54 compartía group=1 con los handlers de la tienda y
        # estos la pisaban — la moderación nunca corría)
        vigilancia.register(self.app)
        # altas/bajas de miembros en grupos (métricas de crecimiento)
        self.app.add_handler(ChatMemberHandler(
            self._on_chat_member, ChatMemberHandler.CHAT_MEMBER))
        # membresía paga (v57): quien pide entrar a un grupo de pago solo
        # es aprobado si tiene suscripción activa a un plan de ese grupo
        self.app.add_handler(ChatJoinRequestHandler(self._on_join_request))
        self.app.add_error_handler(registrar_error)

        await self.app.initialize()
        await self.app.start()

        # Menú de comandos (el botón "/" o "Menu" junto al campo de escribir).
        #
        # v46 — IMPORTANTE: antes se registraban con BotCommandScopeDefault(),
        # que significa "en TODOS lados", incluidos los grupos. Resultado: al
        # comentar en el grupo enlazado a un canal, CUALQUIER usuario veía
        # /start y /estado en el menú del bot. No queremos eso: en el grupo de
        # comentarios el bot solo vigila, no es una tienda.
        #
        # La corrección es doble, y las dos partes son necesarias:
        #   1) Registrar los comandos SOLO en chats privados
        #      (BotCommandScopeAllPrivateChats).
        #   2) BORRAR explícitamente los comandos de los scopes Default y
        #      AllGroupChats. Telegram GUARDA en sus servidores lo que se
        #      registró antes: si solo dejamos de mandarlos, los viejos siguen
        #      ahí para siempre. Hay que pedirle que los borre.
        #
        # Nota: Telegram cachea el menú en el cliente. Tras el primer arranque
        # con este cambio, puede tardar un rato (o requerir cerrar y reabrir la
        # app) en desaparecer de la vista.
        try:
            # 1) limpiar los scopes donde NO queremos comandos (grupos y default)
            for scope_vacio in (BotCommandScopeAllGroupChats(),
                                BotCommandScopeDefault()):
                try:
                    await self.app.bot.delete_my_commands(scope=scope_vacio)
                except Exception as e:
                    log.warning(
                        f"No se pudo limpiar el menú de comandos de "
                        f"{self.nombre} en {type(scope_vacio).__name__}: {e}")

            # 2) los comandos del cliente, SOLO en chat privado con el bot
            await self.app.bot.set_my_commands(
                [
                    BotCommand("start", "🏠 Ver la tienda / menú principal"),
                    BotCommand("estado", "📋 Estado de mi pedido"),
                ],
                scope=BotCommandScopeAllPrivateChats(),
            )
            # 3) el dueño ve además /admin, solo en SU chat privado
            if self.admin_id:
                await self.app.bot.set_my_commands(
                    [
                        BotCommand("admin", "🔧 Panel de administración"),
                        BotCommand("id", "🆔 Ver el chat_id de un grupo"),
                        BotCommand("start", "🏠 Ver la tienda / menú principal"),
                        BotCommand("estado", "📋 Estado de mi pedido"),
                    ],
                    scope=BotCommandScopeChat(chat_id=self.admin_id),
                )
        except Exception as e:
            log.warning(f"No se pudo fijar el menú de comandos de {self.nombre}: {e}")

        await self.app.updater.start_polling(
            drop_pending_updates=True,
            # OJO: al declarar allowed_updates explícitamente, Telegram entrega
            # SOLO estos tipos y descarta el resto en silencio. Si registras un
            # handler para un tipo que no está en esta lista, el handler existe
            # pero NUNCA se ejecuta.
            #
            # v76 — BUG: faltaba "chat_join_request". El ChatJoinRequestHandler
            # estaba registrado desde la v57, pero Telegram jamás le entregaba
            # el evento: toda la membresía paga de grupo (aprobar al que pagó,
            # rechazar al que no) nunca corrió. Es el tipo de bug que no da
            # error en ningún lado — simplemente no pasa nada.
            allowed_updates=["message", "edited_message", "callback_query",
                             "chat_member", "my_chat_member", "channel_post",
                             "chat_join_request"])
        # tarea en segundo plano: recordatorios y avisos de vencimiento
        self._notif_task = asyncio.create_task(self._loop_suscripciones(Session))
        # tarea en segundo plano: publicación programada + IA en canales
        self._canal_task = asyncio.create_task(self._loop_canales(Session))
        log.info(f"▶️  Bot ON: {self.nombre} (tenant {self.tenant_id})")

    async def _on_chat_member(self, update, context):
        """
        Procesa una alta o baja de miembro en un grupo (evento chat_member de
        Telegram). Traduce la transición de estado a "join" o "leave" y la
        registra para las métricas. Solo cuenta el hecho + fecha; no guarda
        quién es la persona.

        La transición se lee comparando el estado viejo vs nuevo:
          - pasó a ser member/administrator/creator estando fuera -> join
          - pasó a left/kicked estando dentro -> leave
        Se ignoran cambios que no son alta/baja (ej: member -> administrator).
        """
        try:
            cmu = update.chat_member
            if cmu is None:
                return
            chat_id = str(cmu.chat.id)
            # se llenan solo si el evento es un ALTA; si no, salimos antes
            canal_id = None
            nuevo_miembro = None
            with context.bot_data["Session"]() as s:
                canal = repo.get_canal_por_chat_id(s, chat_id)
                if not canal:
                    return  # no es un canal/grupo que administremos
                dentro = {ChatMember.MEMBER, ChatMember.ADMINISTRATOR,
                          ChatMember.OWNER}
                fuera = {ChatMember.LEFT, ChatMember.BANNED}
                old = cmu.old_chat_member.status if cmu.old_chat_member else None
                new = cmu.new_chat_member.status if cmu.new_chat_member else None
                if old in fuera and new in dentro:
                    repo.registrar_evento_membresia(s, canal.id, "join", delta=1)
                    canal_id = canal.id
                    nuevo_miembro = cmu.new_chat_member.user
                elif old in dentro and new in fuera:
                    repo.registrar_evento_membresia(s, canal.id, "leave", delta=-1)
                    return
                else:
                    return
            # VIGILANCIA: si el grupo está marcado como CERRADO ("acá no entra
            # nadie"), al que se acaba de unir se le expulsa de inmediato. Va
            # fuera del `with` para no tener la sesión abierta durante la llamada
            # a Telegram. Si el grupo no es cerrado, no hace nada.
            if nuevo_miembro is not None:
                await vigilancia.moderar_ingreso(
                    update, context, canal_id,
                    nuevo_miembro.id, nuevo_miembro.full_name)
        except Exception as e:
            log.warning(f"[{self.nombre}] error procesando chat_member: {e}")

    async def _loop_suscripciones(self, Session):
        """
        Cada 60s revisa las suscripciones de los clientes:
          - recordatorio antes de vencer (una sola vez por suscripción)
          - aviso al vencer, al cliente y al admin (una sola vez)
        """
        MIN_ANTES = 60  # avisar cuando falten <= 60 min para vencer
        while True:
            try:
                await asyncio.sleep(60)
                await self._revisar_suscripciones(Session, MIN_ANTES)
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning(f"[{self.nombre}] error en loop de suscripciones: {e}")

    async def _revisar_suscripciones(self, Session, min_antes):
        # 1) recordatorios previos
        with Session() as s:
            por_vencer = repo.suscripciones_por_vencer(s, minutos_antes=min_antes)
            datos_previo = [(sub.id, sub.user_id, sub.plan_id,
                             sub.fecha_vencimiento) for sub in por_vencer]
        for sub_id, user_id, plan_id, vence in datos_previo:
            with Session() as s:
                plan = repo.get_plan(s, plan_id)
                nombre_plan = plan.nombre if plan else "tu suscripción"
            try:
                await self.app.bot.send_message(
                    chat_id=user_id,
                    text=(f"⏰ Tu suscripción «{nombre_plan}» "
                          f"{repo.texto_cuanto_queda(vence)}.\n\n"
                          "Renuévala en un toque y no pierdes el acceso."),
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "🔄 Renovar ahora", callback_data=f"renovar:{sub_id}")]]))
                with Session() as s:
                    repo.marcar_aviso_previo(s, sub_id)
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo avisar (previo) a {user_id}: {e}")
                # si el fallo es PERMANENTE (el cliente bloqueó al bot o borró el
                # chat), reintentar cada 60s no arregla nada y llena los logs:
                # se marca como avisado igual y se sigue.
                if _fallo_permanente(e):
                    with Session() as s:
                        repo.marcar_aviso_previo(s, sub_id)

        # 2) avisos de vencimiento (cliente + admin)
        with Session() as s:
            vencidas = repo.suscripciones_recien_vencidas(s)
            datos_venc = [(sub.id, sub.user_id, sub.plan_id) for sub in vencidas]
            admin_id = repo.get_config(s, "admin_id")
        for sub_id, user_id, plan_id in datos_venc:
            with Session() as s:
                plan = repo.get_plan(s, plan_id)
                nombre_plan = plan.nombre if plan else "la suscripción"
            # avisar al cliente
            try:
                await self.app.bot.send_message(
                    chat_id=user_id,
                    text=(f"🔔 Tu suscripción «{nombre_plan}» ha vencido.\n"
                          "Si quieres seguir disfrutando los beneficios, "
                          "renuévala en un toque:"),
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "🔄 Renovar", callback_data=f"renovar:{sub_id}")]]))
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo avisar (vencido) a {user_id}: {e}")
            # avisar al admin
            if admin_id:
                try:
                    await self.app.bot.send_message(
                        chat_id=int(admin_id),
                        text=(f"📉 Venció una suscripción.\n"
                              f"Plan: {nombre_plan}\n"
                              f"Cliente (id): {user_id}"))
                except Exception as e:
                    log.warning(f"[{self.nombre}] no se pudo avisar al admin: {e}")
            with Session() as s:
                repo.marcar_aviso_vencido(s, sub_id)

        # 3) MEMBRESÍA PAGA DE GRUPO (v57): abrir y cerrar la puerta
        await self._otorgar_accesos(Session)
        await self._revocar_accesos(Session)

    # ---------- MEMBRESÍA PAGA DE GRUPO (v57) ----------
    #
    # Se hace en el LOOP y no solo al aprobar el pago, a propósito: si el bot se
    # reinicia justo entre "aprobé el pago" y "le mandé el acceso", el cliente
    # quedaría pagando sin poder entrar. Acá se repara solo en el siguiente ciclo.

    async def _otorgar_accesos(self, Session):
        """Al cliente con membresía activa se le manda el enlace del grupo."""
        if not self._perm("feat_membresia_grupo"):
            return  # v73 — módulo apagado por el super admin (queda pendiente,
                     # se otorga solo apenas se reactive)
        with Session() as s:
            pendientes = repo.suscripciones_por_otorgar(s)
        for sub_id, user_id, canal_id, plan_nombre in pendientes:
            with Session() as s:
                canal = repo.get_canal(s, canal_id)
                sub = repo.get_suscripcion(s, sub_id)
                if not canal or not sub:
                    repo.marcar_acceso_otorgado(s, sub_id)  # plan mal configurado
                    continue
                chat_id = canal.chat_id
                nombre_grupo = canal.nombre or "el grupo"
                vence = (sub.fecha_vencimiento.strftime("%d/%m/%Y %H:%M")
                         if sub.fecha_vencimiento else "sin fecha")
            try:
                # Enlace con solicitud de ingreso: el que lo toque queda
                # esperando aprobación, y el bot aprueba SOLO si pagó. Da lo
                # mismo cuántas veces se reenvíe el link.
                link = await self.app.bot.create_chat_invite_link(
                    chat_id=int(chat_id),
                    name=f"sub {sub_id}"[:32],
                    creates_join_request=True)
                await self.app.bot.send_message(
                    chat_id=user_id,
                    text=repo.texto_acceso_otorgado(
                        plan_nombre, nombre_grupo, vence),
                    parse_mode="Markdown",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("🚪 Entrar al grupo",
                                             url=link.invite_link)]]))
                with Session() as s:
                    repo.marcar_acceso_otorgado(s, sub_id)
                log.info(f"[{self.nombre}] acceso otorgado a {user_id} "
                         f"(grupo {chat_id}, sub {sub_id})")
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo dar acceso a {user_id}: {e}")
                # El bot no es admin del grupo, o le falta el permiso de invitar.
                # Se avisa al dueño UNA vez y no se marca: se reintenta solo
                # cuando arregle los permisos.
                await self._avisar_admin_membresia(
                    Session,
                    f"⚠️ No pude dar acceso al grupo «{nombre_grupo}».\n"
                    f"Revisa que el bot sea administrador con permiso de "
                    f"*invitar usuarios*.\n\nDetalle: {e}",
                    clave=f"otorgar_falla:{nombre_grupo}")
                if _fallo_permanente(e):
                    with Session() as s:
                        repo.marcar_acceso_otorgado(s, sub_id)

    async def _revocar_accesos(self, Session):
        """Al que se le venció (o se le canceló) la membresía, sale del grupo."""
        with Session() as s:
            pendientes = repo.suscripciones_por_revocar(s)
        for sub_id, user_id, canal_id, plan_nombre in pendientes:
            with Session() as s:
                canal = repo.get_canal(s, canal_id)
                if not canal:
                    repo.marcar_acceso_revocado(s, sub_id)
                    continue
                chat_id = canal.chat_id
                nombre_grupo = canal.nombre or "el grupo"
            # ¿Se logró sacarlo? Solo si SÍ (o si el fallo es definitivo) se
            # marca como revocado. Si no, se reintenta en la vuelta siguiente.
            afuera = False
            try:
                # KICK = ban + unban inmediato. Un ban a secas lo dejaría fuera
                # PARA SIEMPRE, y si mañana renueva tiene que poder volver.
                await self.app.bot.ban_chat_member(
                    chat_id=int(chat_id), user_id=user_id)
                await self.app.bot.unban_chat_member(
                    chat_id=int(chat_id), user_id=user_id, only_if_banned=True)
                afuera = True
                log.info(f"[{self.nombre}] acceso revocado a {user_id} "
                         f"(grupo {chat_id}, sub {sub_id})")
            except Exception as e:
                if _fallo_permanente(e):
                    # El grupo ya no existe, o al bot lo echaron de ahí.
                    # Reintentar no lo va a arreglar: se cierra el tema.
                    afuera = True
                    log.info(f"[{self.nombre}] no se pudo sacar a {user_id} "
                             f"de {chat_id} (fallo definitivo): {e}")
                else:
                    # BUG CORREGIDO EN v59: antes se marcaba revocado IGUAL, aunque
                    # el kick hubiera fallado por algo pasajero (el bot perdió el
                    # permiso de bloquear, se cayó la red...). Resultado: el que
                    # dejó de pagar se quedaba DENTRO del grupo para siempre, y el
                    # loop no lo reintentaba nunca más. En membresía paga, eso es
                    # plata que se fuga. Ahora NO se marca: se reintenta, y se le
                    # avisa al dueño para que arregle los permisos.
                    log.warning(f"[{self.nombre}] NO se pudo sacar a {user_id} "
                                f"de {chat_id}, se reintentará: {e}")
                    await self._avisar_admin_membresia(
                        Session,
                        f"⚠️ No pude sacar del grupo «{nombre_grupo}» a alguien "
                        f"cuya membresía venció.\n\nRevisa que el bot siga siendo "
                        f"*administrador* con permiso de *bloquear usuarios*. "
                        f"Mientras tanto, esa persona sigue adentro sin pagar.\n\n"
                        f"Detalle: {e}",
                        clave=f"revocar_falla:{chat_id}")
                    continue   # sin marcar: se reintenta en la próxima vuelta
            with Session() as s:
                repo.marcar_acceso_revocado(s, sub_id)
            if not afuera:
                continue
            try:
                await self.app.bot.send_message(
                    chat_id=user_id,
                    text=repo.texto_acceso_revocado(plan_nombre, nombre_grupo),
                    parse_mode="Markdown",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "🔄 Renovar y volver a entrar",
                            callback_data=f"renovar:{sub_id}")]]))
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo avisar la baja a "
                            f"{user_id}: {e}")

    async def _avisar_admin_membresia(self, Session, texto, clave=None,
                                      cada_seg=3600):
        """
        Le avisa al dueño de un problema de membresía.

        `clave` evita el spam: los loops corren cada 60s, así que un problema
        que persiste (el bot perdió el permiso de bloquear) le mandaría un
        mensaje al dueño POR MINUTO. Con clave, el mismo aviso se repite como
        mucho 1 vez por hora. La memoria vive en el runner, o sea es de ESTE
        negocio: no se cruza con los otros tenants.
        """
        if clave is not None:
            import time
            ahora = time.monotonic()
            vistos = getattr(self, "_avisos_vistos", None)
            if vistos is None:
                vistos = {}
                self._avisos_vistos = vistos
            ultimo = vistos.get(clave)
            if ultimo is not None and (ahora - ultimo) < cada_seg:
                return   # ya se avisó hace poco: no molestar de nuevo
            vistos[clave] = ahora
        with Session() as s:
            admin_id = repo.get_config(s, "admin_id") or self.admin_id
        if not admin_id:
            return
        try:
            await self.app.bot.send_message(
                chat_id=int(admin_id), text=texto, parse_mode="Markdown")
        except Exception:
            pass

    async def _on_join_request(self, update, context):
        """
        Alguien tocó "Solicitar unirse" a un grupo del negocio.

        La decisión la toma repo.decidir_ingreso() (función pura, probada en el
        smoke test): entra el que pagó, el dueño, y —desde v59— solo si además
        confirmó ser mayor de 18 (cuando el negocio tiene el gate encendido).
        """
        req = update.chat_join_request
        if req is None:
            return
        chat_id = req.chat.id
        user_id = req.from_user.id

        with self.app.bot_data["Session"]() as s:
            canal = repo.get_canal_por_chat_id(s, str(chat_id))
            if not canal:
                return   # grupo que no administramos: no nos metemos
            canal_id = canal.id
            es_membresia = repo.canal_es_de_membresia(s, canal_id)
            sub = repo.suscripcion_activa_para_canal(s, user_id, canal_id)
            planes = repo.planes_de_membresia(s, canal_id=canal_id)
            nombre_grupo = canal.nombre or "el grupo"
            # v59 — la puerta de edad. El middleware de edad solo mira los chats
            # PRIVADOS: una solicitud de ingreso a un grupo nunca pasaba por él.
            gate_edad = repo.gate_edad_activo(s)
            edad_ok = repo.edad_verificada(s, user_id)

        # v73 — si el super admin apagó el módulo de membresía de grupo, se
        # trata como un grupo cualquiera: el bot no decide nada, aprueba el
        # dueño a mano (mismo comportamiento que un canal sin plan ligado).
        if es_membresia and not self._perm("feat_membresia_grupo"):
            es_membresia = False
        # v73 — igual con la verificación de edad: si el super admin no le dio
        # el permiso a este negocio, el gate no aplica aunque el dueño lo tenga
        # prendido en su panel.
        if gate_edad and not self._perm("feat_verificacion_edad"):
            gate_edad = False

        es_admin = (user_id == self.admin_id)
        decision = repo.decidir_ingreso(
            canal_es_de_membresia=es_membresia,
            tiene_suscripcion_activa=sub is not None,
            es_admin=es_admin,
            edad_verificada=edad_ok,
            gate_edad_activo=gate_edad)

        if decision == repo.INGRESO_IGNORAR:
            return   # el grupo no es de pago: que el dueño apruebe a mano

        if decision == repo.INGRESO_APROBAR:
            try:
                await context.bot.approve_chat_join_request(
                    chat_id=chat_id, user_id=user_id)
                log.info(f"[{self.nombre}] ingreso APROBADO a {user_id} "
                         f"en {chat_id}")
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo aprobar el ingreso "
                            f"de {user_id}: {e}")
            return

        if decision == repo.INGRESO_ESPERAR_EDAD:
            # Pagó, pero nunca confirmó ser mayor de 18. La solicitud NO se
            # rechaza (eso lo obligaría a pedir entrar de nuevo): se deja
            # esperando y se le manda el botón por privado. Al confirmar, el
            # bot le aprueba la entrada solo (ver edad._aprobar_solicitudes...).
            with self.app.bot_data["Session"]() as s:
                repo.guardar_solicitud_pendiente(
                    s, user_id, str(chat_id), canal_id)
                aviso = repo.get_config(s, "texto_verificacion_edad",
                                        edad.AVISO_DEFAULT)
            log.info(f"[{self.nombre}] ingreso EN ESPERA de edad: {user_id} "
                     f"en {chat_id}")
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=("🔞 *Un paso más.*\n\nTu pago está al día, pero antes "
                          "de entrar necesitas confirmar tu edad.\n\n" + aviso),
                    parse_mode="Markdown",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "✅ Confirmo que soy mayor de 18",
                            callback_data=edad.CB_CONFIRMAR)]]))
            except Exception as e:
                # No inició el bot nunca: no le podemos escribir. La solicitud
                # queda pendiente; entra cuando le hable al bot y confirme.
                log.info(f"[{self.nombre}] no se pudo pedir la edad a "
                         f"{user_id}: {e}")
            return

        # RECHAZAR: no pagó. Se le explica y se le ofrece el plan (esto convierte
        # un rechazo seco en una venta: el que golpeó la puerta ya quiere entrar).
        try:
            await context.bot.decline_chat_join_request(
                chat_id=chat_id, user_id=user_id)
        except Exception as e:
            log.warning(f"[{self.nombre}] no se pudo rechazar el ingreso "
                        f"de {user_id}: {e}")
        try:
            precio = min((p.precio or 0) for p in planes) if planes else 0
            await context.bot.send_message(
                chat_id=user_id,
                text=(f"🔒 *{nombre_grupo}* es un grupo para suscriptores.\n\n"
                      f"Para entrar necesitas una suscripción activa"
                      + (f" (desde {fmt_clp(precio, self.app.bot_data.get('pais'))})."
                         if precio else ".")
                      + "\n\nToca abajo y en un minuto estás adentro."),
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⭐ Ver planes",
                                         callback_data="sub:lista")]]))
        except Exception as e:
            log.info(f"[{self.nombre}] no se pudo ofrecer el plan a "
                     f"{user_id} (no ha iniciado el bot): {e}")

    async def _loop_canales(self, Session):
        """
        Cada 60s administra los canales/grupos del negocio:
          - despacha los mensajes programados cuya hora ya llegó
          - en canales modo IA/híbrido dentro de su ventana horaria, genera y
            publica contenido con la IA (espaciado para no saturar ni floodear)
        """
        # marca del último post de IA por canal, para espaciar (no publicar cada minuto)
        ultimo_ia = {}
        MIN_ENTRE_IA = 3600  # al menos 1h entre publicaciones automáticas de IA
        ultimo_snap = {}     # marca del último snapshot de suscriptores por canal
        MIN_ENTRE_SNAP = 6 * 3600  # un snapshot de total cada 6h por canal
        ultimo_foto = {}     # v83 — marca del último post del banco de fotos
        while True:
            try:
                await asyncio.sleep(60)
                await self._despachar_programados(Session)
                await self._publicar_ia(Session, ultimo_ia, MIN_ENTRE_IA)
                # v83 — banco de fotos: publica una foto del banco con el pie
                # que le escribe la IA (mirándola). Lleva su PROPIO reloj: el
                # dueño elige cada cuántas horas sale una foto, y eso no tiene
                # por qué coincidir con los posts de texto.
                await self._publicar_foto_banco(Session, ultimo_foto)
                await self._snapshot_suscriptores(Session, ultimo_snap, MIN_ENTRE_SNAP)
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning(f"[{self.nombre}] error en loop de canales: {e}")

    async def _snapshot_suscriptores(self, Session, ultimo_snap, min_entre_snap):
        """
        Guarda periódicamente el total de suscriptores de cada canal/grupo, para
        poder calcular la variación neta (Telegram no entrega altas/bajas
        individuales de canales). Espaciado para no golpear la API de Telegram.
        """
        import time
        ahora = time.time()
        with Session() as s:
            canales = [(c.id, c.chat_id) for c in repo.listar_canales(s, solo_activos=True)]
        for cid, chat_id in canales:
            if ahora - ultimo_snap.get(cid, 0) < min_entre_snap:
                continue
            try:
                total = await self.app.bot.get_chat_member_count(chat_id=chat_id)
                with Session() as s:
                    repo.registrar_evento_membresia(s, cid, "snapshot", total=total)
                ultimo_snap[cid] = ahora
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo contar miembros de {chat_id}: {e}")

    async def _despachar_programados(self, Session):
        """Envía los mensajes programados vencidos y los marca como enviados."""
        if not self._perm("feat_canales"):
            return  # v73 — módulo de canales apagado por el super admin
        with Session() as s:
            pendientes = repo.mensajes_por_enviar(s)
            # datos crudos + chat_id del canal, para enviar fuera de la sesión
            datos = []
            for m in pendientes:
                canal = repo.get_canal(s, m.canal_id)
                if canal and canal.activo:
                    datos.append((m.id, canal.chat_id, m.contenido,
                                  m.media_file_id, m.media_tipo, canal.id))
        for mid, chat_id, contenido, media_file_id, media_tipo, canal_id in datos:
            try:
                # v49: botones del negocio pegados bajo la publicación
                kb = await self._kb_canal(Session, canal_id)
                if media_tipo == "foto":
                    await self.app.bot.send_photo(
                        chat_id=chat_id, photo=media_file_id,
                        caption=contenido or None, reply_markup=kb)
                elif media_tipo == "video":
                    await self.app.bot.send_video(
                        chat_id=chat_id, video=media_file_id,
                        caption=contenido or None, reply_markup=kb)
                else:
                    await self.app.bot.send_message(
                        chat_id=chat_id, text=contenido or "", reply_markup=kb)
                with Session() as s:
                    repo.marcar_mensaje_enviado(s, mid)
                log.info(f"[{self.nombre}] publicado mensaje programado {mid} en {chat_id}")
            except Exception as e:
                log.warning(f"[{self.nombre}] no se pudo publicar msg {mid} en {chat_id}: {e}")
                # fallo PERMANENTE (canal borrado / bot expulsado): se marca como
                # enviado para no reintentarlo cada 60s hasta el fin de los tiempos.
                if _fallo_permanente(e):
                    with Session() as s:
                        repo.marcar_mensaje_enviado(s, mid)
                    log.warning(f"[{self.nombre}] msg {mid} descartado (destino inaccesible)")

    async def _kb_canal(self, Session, canal_id):
        """
        Teclado inline con los botones del negocio, para pegar bajo un post del
        canal (v49). Devuelve None si el canal los tiene apagados.

        En canales, Telegram solo acepta botones de URL: los que no son enlace
        (catálogo, carrito, planes...) se convierten en deep links al bot
        (t.me/<bot>?start=...), que abren el chat privado ya posicionado donde el
        botón prometía. La venta ocurre en privado, que es donde el bot atiende bien.
        """
        try:
            with Session() as s:
                canal = repo.get_canal(s, canal_id)
                botones = repo.botones_del_canal(s, canal)
            if not botones:
                return None
            username = getattr(self.app.bot, "username", None)
            filas = repo.teclado_inline_canal(botones, username)
            if not filas:
                return None
            return InlineKeyboardMarkup([
                [InlineKeyboardButton(txt, url=url) for txt, url in fila]
                for fila in filas])
        except Exception as e:
            log.warning(f"[{self.nombre}] no se pudo armar el teclado del canal "
                        f"{canal_id}: {e}")
            return None   # ante la duda, se publica sin botones (nunca se pierde el post)

    async def _publicar_ia(self, Session, ultimo_ia, min_entre_ia):
        """En canales IA/híbrido y dentro de ventana, genera y publica con IA."""
        import time
        from .ia_asistente import generar_post_canal, _ia_permitida_para_comercio
        if not self._perm("feat_canales"):
            return  # v73 — módulo de canales apagado por el super admin
        ahora_ts = time.time()
        with Session() as s:
            # v73 — FIX: antes esta función nunca chequeaba ia_habilitada, el
            # vencimiento ni los topes de gasto/llamadas de la plataforma. Si
            # apagabas la IA de un negocio desde el super admin (o se pasó del
            # tope, o venció), el chat de ventas se cortaba pero el canal
            # seguía publicando solo, gastando igual. Ahora se revisa acá.
            bot_data = {"CentralSession": self.CentralSession,
                        "tenant_id": self.tenant_id}
            estado = await _ia_permitida_para_comercio(bot_data, s)
            if not estado["activa"]:
                return
            canales = repo.listar_canales(s, solo_activos=True)
            # v84 — la ventana horaria es la del RELOJ DEL DUEÑO, no UTC. Sin el
            # offset, "no publiques de 00 a 07" en Chile igual posteaba a las 4
            # de la mañana (04:00 CL = 08:00 UTC, dentro de la franja permitida).
            off = repo.offset_zona(s)
            candidatos = []
            # v92 — modo alternancia: coordina foto/texto para no repetir formato.
            # Default OFF: si está apagado, todo se comporta EXACTAMENTE como antes.
            alternar = repo.get_config(s, "alternar_formato", "0") == "1"
            intervalo_alt = _intervalo_banco(
                lambda k, d=None: repo.get_config(s, k, d))
            for c in canales:
                if repo.canal_ia_en_ventana(c, offset=off) and c.ia_prompt:
                    # v89 — el reloj de espaciado vive en la BD (ia_ultima_pub),
                    # así sobrevive a los reinicios. 0 = nunca publicó.
                    prev = _aware(c.ia_ultima_pub)
                    prev_ts = prev.timestamp() if prev else 0
                    # v92 — reloj de la foto, para saber cuál formato fue el último
                    prev_f = _aware(c.foto_ultima_pub)
                    foto_prev_ts = prev_f.timestamp() if prev_f else 0
                    candidatos.append((c.id, c.chat_id, c.ia_prompt,
                                       (c.ia_freq_horas or 6) * 3600, prev_ts,
                                       foto_prev_ts))
            # IA de CANALES: key/modelo propios. Si están vacíos, usa la general
            # como respaldo (así quien no separa no tiene que configurar dos).
            api_key = (repo.get_config(s, "ia_api_key_canal", "")
                       or repo.get_config(s, "ia_api_key", ""))
            # v84 — traducir el ALIAS al ID real de OpenRouter. Los modelos que
            # el dueño agregó desde Telegram viven en la BD, y resolver_modelo()
            # (que solo mira el mapa hardcodeado) no los conoce: sin esto se le
            # mandaba "grok" pelado a OpenRouter -> 400 y canal mudo.
            modelo = repo.modelo_id_real(
                s, (repo.get_config(s, "ia_modelo_canal", "")
                    or repo.get_config(s, "ia_modelo_default", "")))
        for cid, chat_id, prompt, freq_canal, prev_ts, foto_prev_ts in candidatos:
            # v89 — al arrancar el proceso el dict está vacío; siémbralo con la
            # marca persistida en la BD para no re-postear en cada reinicio.
            if cid not in ultimo_ia:
                ultimo_ia[cid] = prev_ts
            if alternar:
                # v92 — un solo ritmo coordinado: solo publica texto si le TOCA
                # al texto (el último formato fue una foto, o nunca publicó).
                if _formato_alternado(ultimo_ia.get(cid, 0), foto_prev_ts,
                                      ahora_ts, intervalo_alt) != "ia":
                    continue
            else:
                # v84 — el ritmo lo elige el dueño POR CANAL. `min_entre_ia` queda
                # como piso duro de seguridad: aunque alguien ponga 1h, no se
                # publica más seguido que eso.
                espera = max(min_entre_ia, freq_canal)
                if ahora_ts - ultimo_ia.get(cid, 0) < espera:
                    continue
            try:
                texto, uso = await generar_post_canal(prompt, api_key, modelo)
                if texto:
                    kb = await self._kb_canal(Session, cid)   # v49
                    await self.app.bot.send_message(
                        chat_id=chat_id, text=texto, reply_markup=kb)
                    ultimo_ia[cid] = ahora_ts
                    # auditoría de consumo IA del negocio (origen: canal)
                    with Session() as s:
                        repo.marcar_pub_canal(s, cid, "ia")   # v89 — persistir
                        repo.registrar_consumo_ia(
                            s, None, (uso or {}).get("modelo") or modelo,
                            prompt_tokens=(uso or {}).get("prompt_tokens", 0),
                            completion_tokens=(uso or {}).get("completion_tokens", 0),
                            costo_usd=(uso or {}).get("cost", 0.0),
                            origen="canal")
                    log.info(f"[{self.nombre}] IA publicó en canal {chat_id}")
            except Exception as e:
                log.warning(f"[{self.nombre}] IA no pudo publicar en {chat_id}: {e}")

    async def _publicar_foto_banco(self, Session, ultimo_foto):
        """
        v83 — BANCO DE FOTOS: publica una foto que el dueño cargó, con el pie
        que la IA le escribe MIRÁNDOLA.

        La IA nunca inventa la imagen: solo elige el texto y el momento. El
        material siempre lo puso el dueño.

        Reglas de seguridad que se respetan acá:
          - master switch de canales del super admin (feat_canales)
          - IA habilitada / no vencida / bajo tope para este comercio
          - ventana horaria del canal (no publica de madrugada)
          - cadencia propia: `foto_banco_horas` (default 6h)
        Si la IA falla, la foto se publica IGUAL con su caption fijo (o pelada).
        Que la IA se caiga NO puede dejar el canal mudo.
        """
        import time
        from .ia_asistente import generar_caption_foto, _ia_permitida_para_comercio

        if not self._perm("feat_canales"):
            return
        ahora_ts = time.time()

        with Session() as s:
            activa_cfg = repo.get_config(s, "foto_banco_activo", "0") == "1"
            if not activa_cfg:
                return
            # v92 — cadencia en días u horas (lo que el dueño haya configurado)
            intervalo = _intervalo_banco(
                lambda k, d=None: repo.get_config(s, k, d))
            # v92 — modo alternancia foto/texto (default OFF = como antes)
            alternar = repo.get_config(s, "alternar_formato", "0") == "1"

            bot_data = {"CentralSession": self.CentralSession,
                        "tenant_id": self.tenant_id}
            estado = await _ia_permitida_para_comercio(bot_data, s)
            ia_ok = bool(estado.get("activa"))

            api_key = (repo.get_config(s, "ia_api_key_canal", "")
                       or repo.get_config(s, "ia_api_key", ""))
            # v84 — traducir el ALIAS al ID real de OpenRouter. Los modelos que
            # el dueño agregó desde Telegram viven en la BD, y resolver_modelo()
            # (que solo mira el mapa hardcodeado) no los conoce: sin esto se le
            # mandaba "grok" pelado a OpenRouter -> 400 y canal mudo.
            modelo = repo.modelo_id_real(
                s, (repo.get_config(s, "ia_modelo_canal", "")
                    or repo.get_config(s, "ia_modelo_default", "")))
            nombre_negocio = repo.get_config(s, "nombre_negocio", "el negocio")
            reciclar = repo.get_config(s, "foto_banco_reciclar", "1") == "1"
            fechas = repo.fechas_clave_cercanas(s)

            candidatos = []
            off_b = repo.offset_zona(s)   # v84 — ventana en hora local
            # v92 — en modo alternancia, la foto CALZA con el momento del día
            # (una de "buenos días" a la mañana, "noche" de noche). Si no hay foto
            # de ese momento, proxima_foto_banco cae a cualquiera (no queda mudo).
            etiqueta_momento = None
            if alternar:
                from datetime import datetime as _dt, timezone as _tz, timedelta as _td
                hora_local = (_dt.now(_tz.utc) + _td(hours=off_b)).hour
                etiqueta_momento = repo.etiqueta_foto_por_hora(hora_local)
            for c in repo.listar_canales(s, solo_activos=True):
                if not repo.canal_ia_en_ventana(c, offset=off_b):
                    continue
                foto = repo.proxima_foto_banco(s, canal_id=c.id, reciclar=reciclar,
                                               etiqueta=etiqueta_momento)
                if foto is None:
                    # banco sin fotos propias del canal: probar el banco general
                    foto = repo.proxima_foto_banco(s, canal_id=None,
                                                   reciclar=reciclar,
                                                   etiqueta=etiqueta_momento)
                if foto is None:
                    continue
                # v89 — reloj persistido del banco (foto_ultima_pub), para no
                # re-publicar una foto en cada reinicio. 0 = nunca publicó.
                prev_f = _aware(c.foto_ultima_pub)
                prev_ia = _aware(c.ia_ultima_pub)   # v92 — para la alternancia
                candidatos.append({
                    "canal_id": c.id, "chat_id": c.chat_id,
                    "prompt": c.ia_prompt or "",
                    "foto_id": foto.id, "file_id": foto.file_id,
                    "tipo": foto.tipo or "foto",
                    "contexto": foto.contexto,
                    "caption_fijo": foto.caption_fijo,
                    "prev_ts": prev_f.timestamp() if prev_f else 0,
                    "ia_prev_ts": prev_ia.timestamp() if prev_ia else 0,
                })

        for cand in candidatos:
            cid = cand["canal_id"]
            # v89 — siembra el reloj con la marca persistida en el primer paso
            # tras arrancar, para que el reinicio no dispare un post inmediato.
            if cid not in ultimo_foto:
                ultimo_foto[cid] = cand["prev_ts"]
            if alternar:
                # v92 — un solo ritmo coordinado: solo publica foto si le TOCA a
                # la foto (el último formato fue texto, o nunca publicó nada).
                if _formato_alternado(cand["ia_prev_ts"], ultimo_foto.get(cid, 0),
                                      ahora_ts, intervalo) != "foto":
                    continue
            else:
                if ahora_ts - ultimo_foto.get(cid, 0) < intervalo:
                    continue
            try:
                caption = cand["caption_fijo"]
                uso = None
                # el caption fijo MANDA: si el dueño ya escribió el texto, la IA
                # no lo pisa (y no se gasta plata en generarlo).
                if not caption and ia_ok and cand["tipo"] == "foto":
                    caption, uso = await generar_caption_foto(
                        self.app.bot, cand["file_id"], cand["prompt"],
                        cand["contexto"], fechas, api_key, modelo,
                        nombre_negocio)

                kb = await self._kb_canal(Session, cid)
                if cand["tipo"] == "video":
                    await self.app.bot.send_video(
                        chat_id=cand["chat_id"], video=cand["file_id"],
                        caption=caption or None, reply_markup=kb)
                else:
                    await self.app.bot.send_photo(
                        chat_id=cand["chat_id"], photo=cand["file_id"],
                        caption=caption or None, reply_markup=kb)

                ultimo_foto[cid] = ahora_ts
                with Session() as s:
                    repo.marcar_pub_canal(s, cid, "foto")   # v89 — persistir
                    repo.marcar_foto_publicada(s, cand["foto_id"], caption)
                    if uso:
                        repo.registrar_consumo_ia(
                            s, None, uso.get("modelo") or modelo,
                            prompt_tokens=uso.get("prompt_tokens", 0),
                            completion_tokens=uso.get("completion_tokens", 0),
                            costo_usd=uso.get("cost", 0.0),
                            origen="banco_fotos")
                log.info(f"[{self.nombre}] banco: foto {cand['foto_id']} "
                         f"publicada en {cand['chat_id']}")
            except Exception as e:
                log.warning(f"[{self.nombre}] banco: no se pudo publicar la "
                            f"foto {cand['foto_id']}: {e}")

    async def stop(self):
        if self.app:
            try:
                for attr in ("_notif_task", "_canal_task"):
                    task = getattr(self, attr, None)
                    if task:
                        task.cancel()
                        # esperar a que la tarea termine de cancelarse, para no
                        # dejar 'Task was destroyed but it is pending' en los logs
                        try:
                            await task
                        except (asyncio.CancelledError, Exception):
                            pass
                await self.app.updater.stop()
                await self.app.stop()
                await self.app.shutdown()
            except Exception as e:
                log.warning(f"Error deteniendo {self.nombre}: {e}")
            log.info(f"⏹️  Bot OFF: {self.nombre} (tenant {self.tenant_id})")
        # soltar el engine SIEMPRE (haya app o no): en Windows un handle SQLite
        # abierto deja el .db bloqueado y su archivado al dar de baja fallaría.
        if self.engine is not None:
            try:
                self.engine.dispose()
            except Exception as e:
                log.warning(f"Error soltando la BD de {self.nombre}: {e}")
            self.engine = None


class Runner:
    def __init__(self, central_session, master_token, super_admin_id):
        self.CentralSession = central_session
        self.master_token = master_token
        self.super_admin_id = super_admin_id
        self.bots = {}          # tenant_id -> TenantBot
        self.master_app = None
        self._recargar_pendiente = False

    # --- bot maestro (super admin) ---
    async def start_master(self):
        # Construir la app y registrar handlers es en memoria: no puede fallar
        # por red, así que va fuera del retry.
        self.master_app = ApplicationBuilder().token(self.master_token).build()
        superadmin.set_context(
            self.CentralSession, self.super_admin_id,
            on_change=self.pedir_recarga,
            bots_activos=self.bots,
            master_bot=self.master_app.bot)
        self.master_app.add_handler(superadmin.build_conversation())
        self.master_app.add_error_handler(registrar_error)

        # Las llamadas de red (initialize/start/polling) sí pueden fallar por
        # un corte de conexión. Reintentar con backoff evita que un problema de
        # red pasajero tumbe TODO el sistema al arrancar.
        await _con_reintentos(
            self._arrancar_maestro_red,
            descripcion="arranque del bot maestro",
        )
        log.info("👑 Bot maestro (super admin) ON")

    async def _arrancar_maestro_red(self):
        """Parte del arranque del maestro que toca la red. Idempotente por
        intento: si un intento previo dejó cosas a medias, initialize/start
        de PTB toleran volver a llamarse."""
        await self.master_app.initialize()
        await self.master_app.start()
        try:
            await self.master_app.bot.set_my_commands(
                [BotCommand("superadmin", "👑 Panel de gestión de negocios")],
                scope=BotCommandScopeChat(chat_id=self.super_admin_id),
            )
        except Exception as e:
            log.warning(f"No se pudo fijar el menú del bot maestro: {e}")
        await self.master_app.updater.start_polling(drop_pending_updates=True)

    # --- sincronizar bots con la BD central ---
    async def sincronizar(self):
        with self.CentralSession() as s:
            central.aplicar_cortes_automaticos(s)  # corta vencidos
            activos = {t.id: t for t in central.listar_tenants(s, solo_activos=True)}

        # apagar los que ya no están activos
        for tid in list(self.bots.keys()):
            if tid not in activos:
                await self.bots[tid].stop()
                del self.bots[tid]

        # encender los nuevos
        for tid, t in activos.items():
            if tid not in self.bots:
                bot = TenantBot(t, self.CentralSession)
                try:
                    await bot.start()
                    self.bots[tid] = bot
                except Exception as e:
                    log.error(f"No se pudo iniciar {t.nombre_negocio}: {e}")

    def pedir_recarga(self):
        """Llamado desde el super admin (thread del bot maestro)."""
        self._recargar_pendiente = True

    async def loop(self):
        """Chequea cambios cada 15s: recargas manuales + cortes por vencimiento.

        Blindado: un error transitorio (ej: 'database is locked' en la BD
        central) NO debe tumbar el proceso completo; se loguea y se reintenta
        en el próximo ciclo."""
        while True:
            await asyncio.sleep(15)
            try:
                if self._recargar_pendiente:
                    self._recargar_pendiente = False
                    await self.sincronizar()
                else:
                    # revisar vencimientos periódicamente
                    with self.CentralSession() as s:
                        if central.vencidos(s):
                            await self.sincronizar()
            except Exception as e:
                log.warning(f"Error en el loop del runner (se reintenta): {e}")

    async def run(self):
        await self.start_master()
        await self.sincronizar()
        log.info(f"Sistema arriba: {len(self.bots)} negocio(s) activo(s).")
        await self.loop()


def main():
    load_dotenv()
    master_token = os.getenv("MASTER_BOT_TOKEN")
    super_admin_id = os.getenv("SUPER_ADMIN_ID")
    central_db = os.getenv("CENTRAL_DB", "central.db")

    # Mensajes claros si falta configurar (para no-técnicos)
    placeholders = ("PEGA_AQUI_TU_TOKEN_DE_BOTFATHER",
                    "PEGA_AQUI_TU_ID_DE_USERINFOBOT")
    faltan = []
    if not master_token or master_token in placeholders:
        faltan.append("• MASTER_BOT_TOKEN (tu token de @BotFather)")
    if not super_admin_id or super_admin_id in placeholders:
        faltan.append("• SUPER_ADMIN_ID (tu ID de @userinfobot)")
    if faltan:
        print("\n" + "=" * 55)
        print("  ⚠️  FALTA CONFIGURAR EL BOT")
        print("=" * 55)
        print("\nAbre el archivo .env y rellena:\n")
        print("\n".join(faltan))
        print("\nInstrucciones dentro del mismo archivo .env")
        print("Guía completa: PRIMEROS_PASOS.md")
        print("=" * 55 + "\n")
        return

    try:
        super_admin_id = int(super_admin_id)
    except ValueError:
        print("\n⚠️  SUPER_ADMIN_ID debe ser solo números "
              "(el que te da @userinfobot). Revisa tu archivo .env\n")
        return

    engine = init_central(central_db)
    CentralSession = make_session(engine)

    runner = Runner(CentralSession, master_token, super_admin_id)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(runner.run())
    except KeyboardInterrupt:
        log.info("Apagando…")
    finally:
        # apagar todos los bots ordenadamente
        for bot in list(runner.bots.values()):
            loop.run_until_complete(bot.stop())
        if runner.master_app:
            loop.run_until_complete(runner.master_app.updater.stop())
            loop.run_until_complete(runner.master_app.stop())
            loop.run_until_complete(runner.master_app.shutdown())


if __name__ == "__main__":
    main()
