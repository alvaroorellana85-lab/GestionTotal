"""
Modelos SQLAlchemy para el bot de tienda genérico.
Arquitectura estilo Abby Bot: config editable en BD, soft-delete via 'activo'.
"""
from datetime import datetime, timezone
from sqlalchemy import (
    create_engine, Column, Integer, String, Text, Boolean, DateTime,
    ForeignKey, JSON, Float
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

Base = declarative_base()


def _now():
    return datetime.now(timezone.utc)


def _aware(dt):
    """
    SQLite devuelve datetimes sin zona (naive). Los tratamos como UTC para
    poder compararlos con _now() sin el error 'naive vs aware'.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class Tenant(Base):
    """Cada negocio que renta el bot. Un token de Telegram por tenant."""
    __tablename__ = "tenants"

    id = Column(Integer, primary_key=True)
    nombre_negocio = Column(String, nullable=False)
    bot_token = Column(String, nullable=False, unique=True)  # de BotFather
    admin_id = Column(Integer, nullable=True)   # user_id del dueño del negocio
    activo = Column(Boolean, default=True)      # False = bot apagado
    fecha_vencimiento = Column(DateTime, nullable=True)  # corte automático
    contacto = Column(String, nullable=True)    # tel/email del cliente
    notas = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class AccesoAuditoria(Base):
    """
    Registro de cada vez que el super admin abre los chats de un cliente puntual.
    Vive en la BD central. Es tu respaldo: demuestra que el acceso fue puntual y
    con motivo, no un barrido masivo. Guarda a qué negocio y cliente se accedió.
    """
    __tablename__ = "accesos_auditoria"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)     # negocio auditado
    tenant_nombre = Column(String, nullable=True)
    user_id_cliente = Column(Integer, nullable=False)  # cliente cuyos chats se vieron
    # v69: user_id_cliente = 0 significa "acceso a un ARCHIVO", no a un chat.
    tipo = Column(String, default="chat")           # "chat" | "archivo"
    motivo = Column(String, nullable=True)          # causa del acceso (obligatoria)
    created_at = Column(DateTime, default=_now)


class TenantEliminado(Base):
    """
    v69 — Registro de negocios dados de baja. Existe por DOS razones, y la
    primera es un bug grave que esta tabla viene a tapar:

    1) EL ID NO SE PUEDE REUSAR JAMÁS. En SQLite un `INTEGER PRIMARY KEY` es un
       alias del rowid: si borras el negocio con el id más alto, el siguiente
       INSERT REUSA ese id. Y como la BD de cada negocio es el archivo
       `data/tienda_<id>.db`, el negocio NUEVO se quedaba con la BD del
       ELIMINADO: sus productos, sus clientes y sus chats privados. Un cliente
       distinto abría /admin y veía el negocio del anterior. Fuga total de
       datos entre tenants (y un problema serio de Ley 21.719).
       Guardando acá el id dado de baja, `crear_tenant` sabe cuál fue el id más
       alto que existió alguna vez y nunca lo vuelve a entregar.

    2) Deja rastro de la baja: cuándo fue, qué negocio era y dónde quedó
       archivada su BD. La BD NO se borra: se mueve a data/_eliminados/.
    """
    __tablename__ = "tenants_eliminados"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)     # el id que quedó quemado
    nombre_negocio = Column(String, nullable=True)
    admin_id = Column(Integer, nullable=True)
    bd_archivada = Column(String, nullable=True)    # ruta del .db archivado
    created_at = Column(DateTime, default=_now)


class TenantConfig(Base):
    """
    Configuración clave-valor por comercio, en la BD central. La maneja SOLO el
    super admin (el dueño de la plataforma), no el comercio.

    Se usa clave-valor (en vez de columnas fijas en 'tenants') para poder agregar
    controles nuevos sin migrar la BD cada vez. Claves que maneja v34:
      - ia_habilitada: "on"/"off"  -> el comercio puede usar la IA
      - ia_vence: ISO datetime      -> temporizador: al pasar, se corta la IA
      - ia_tope_usd: número         -> tope de gasto de IA por ciclo (USD)
      - ia_tope_llamadas: número    -> tope de llamadas de IA por ciclo
      - ia_ciclo_desde: ISO datetime-> inicio del ciclo actual de conteo
      - max_productos / max_canales / max_suscripciones: límites de plan
      - feat_canales / feat_chat_suscripcion / feat_intervencion /
        feat_cobro_automatico: "on"/"off" -> módulos habilitados
    El valor se guarda como texto; cada consumidor lo interpreta.
    """
    __tablename__ = "tenant_config"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    clave = Column(String, nullable=False)
    valor = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Usuario(Base):
    __tablename__ = "usuarios"

    id = Column(Integer, primary_key=True)          # telegram user_id
    username = Column(String, nullable=True)
    nombre = Column(String, nullable=True)
    email = Column(String, nullable=True)
    telefono = Column(String, nullable=True)
    edad_verificada = Column(Boolean, default=False)
    # True = el usuario confirmó ser mayor de edad (gate del middleware).
    edad_verificada_en = Column(DateTime, nullable=True)  # cuándo confirmó
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    pedidos = relationship("Pedido", back_populates="usuario")


class Categoria(Base):
    __tablename__ = "categorias"

    id = Column(Integer, primary_key=True)
    parent_id = Column(Integer, ForeignKey("categorias.id"), nullable=True)
    # None = categoría raíz (primer nivel); si tiene valor, cuelga de otra
    nombre = Column(String, nullable=False)
    descripcion = Column(Text, nullable=True)
    emoji = Column(String, default="📦")
    orden = Column(Integer, default=0)
    activa = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    productos = relationship("Producto", back_populates="categoria")
    subcategorias = relationship(
        "Categoria", backref="padre", remote_side=[id],
        cascade="all")


class Producto(Base):
    __tablename__ = "productos"

    id = Column(Integer, primary_key=True)
    categoria_id = Column(Integer, ForeignKey("categorias.id"), nullable=False)
    nombre = Column(String, nullable=False)
    descripcion = Column(Text, nullable=True)
    precio_base = Column(Integer, default=0)        # CLP, entero
    tipo_producto = Column(String, default="simple")
    # "simple" | "con_variantes" | "enlace" | "digital"
    url = Column(String, nullable=True)             # solo si tipo == "enlace"
    # --- producto digital (entrega automática al aprobar el pago) ---
    entrega_tipo = Column(String, nullable=True)    # "archivo" | "texto" (si digital)
    archivo_file_id = Column(String, nullable=True) # file_id de Telegram (si archivo)
    archivo_nombre = Column(String, nullable=True)  # nombre visible del archivo
    archivo_tipo = Column(String, nullable=True)    # "documento"|"foto"|"video"|"audio"
    contenido_texto = Column(Text, nullable=True)   # código/link/clave (si texto)
    es_gratis = Column(Boolean, default=False)       # digital de entrega gratuita
    proteger_descarga = Column(Boolean, default=False)
    # True = archivo único se entrega con protect_content (bloquea reenvío/guardado)
    cantidad_fija = Column(Boolean, default=False)
    # True = siempre 1 (suscripciones, servicios de una sola compra)
    # --- MARCA DE AGUA POR COMPRADOR (v60) ---
    marca_agua = Column(Boolean, default=False)
    # True = a cada comprador se le entrega la IMAGEN con su código estampado.
    # Si el material aparece filtrado, el código dice quién lo compró.
    marca_agua_video = Column(Boolean, default=False)
    # Reservado. Estampar video necesita ffmpeg (minutos de CPU por archivo):
    # el panel lo muestra apagado y avisa que requiere VPS. Ver bot/marca_agua.py
    marca_agua_intensidad = Column(String, default="media")
    # v63 — 'discreta' | 'media' | 'fuerte'. La v60 tenía un solo ajuste, y era
    # tan agresivo que tapaba la foto. Ahora el dueño elige. Ojo con 'discreta':
    # sobre fondos claros puede volverse ilegible, y una marca que no se lee no
    # sirve para rastrear a nadie.

    # --- TEASER / MUESTRA GRATIS (v65) ---
    teaser_file_id = Column(String, nullable=True)
    teaser_tipo = Column(String, nullable=True)     # foto|video|audio|documento
    # El adelanto GRATIS: el corto de 35s del video de 5 min. Es un archivo
    # aparte del contenido pagado, no un recorte automático (el bot no edita
    # video; el dueño sube el corte ya hecho).
    teaser_segundos = Column(Integer, default=0)
    # A los N segundos DE ENVIADO el teaser, el bot manda el gancho.
    # OJO: el reloj corre desde que el bot ENVÍA, no desde que el cliente
    # REPRODUCE. Telegram no avisa "va por el segundo 34" — ese evento no
    # existe. Con 0 se apaga el gancho diferido.
    teaser_texto = Column(String, nullable=True)
    # El mensaje del gancho ("¿Lo quieres completo? Pincha aquí"). Editable.
    # --- PROPINA (v60) ---
    es_propina = Column(Boolean, default=False)
    # True = producto de MONTO LIBRE: el cliente escribe cuánto quiere dar.
    stock = Column(Integer, nullable=True)          # None = ilimitado, 0 = agotado
    # --- ENVÍO FÍSICO (v58) ---
    requiere_envio = Column(Boolean, default=False)
    # True = producto tangible: al comprarlo, el bot pide dirección de envío
    peso_gramos = Column(Integer, nullable=True)
    # opcional, para calcular costos de despacho más adelante. Hoy no se usa.
    activo = Column(Boolean, default=True)
    orden = Column(Integer, default=0)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    categoria = relationship("Categoria", back_populates="productos")
    variantes = relationship("Variante", back_populates="producto",
                             cascade="all, delete-orphan")


class Variante(Base):
    __tablename__ = "variantes"

    id = Column(Integer, primary_key=True)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)
    nombre = Column(String, nullable=False)         # ej: "Duración"
    valor = Column(String, nullable=False)          # ej: "30 minutos"
    precio_adicional = Column(Integer, default=0)   # delta sobre precio_base
    orden = Column(Integer, default=0)
    activa = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)

    producto = relationship("Producto", back_populates="variantes")


class Pedido(Base):
    __tablename__ = "pedidos"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)
    estado = Column(String, default="pendiente_pago", index=True)
    # pendiente_pago -> pago_recibido -> en_preparacion -> entregado / cancelado
    items_json = Column(JSON, nullable=True)        # snapshot histórico
    precio_total = Column(Integer, default=0)
    datos_cliente = Column(JSON, nullable=True)     # {nombre,email,telefono,notas}
    comprobante_file_id = Column(String, nullable=True)  # telegram file_id
    fecha_pago_confirmado = Column(DateTime, nullable=True)
    fecha_entrega_estimada = Column(DateTime, nullable=True)
    motivo_rechazo = Column(String, nullable=True)  # v78: por qué se rechazó el último comprobante
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    usuario = relationship("Usuario", back_populates="pedidos")
    items = relationship("PedidoItem", back_populates="pedido",
                         cascade="all, delete-orphan")


class PedidoItem(Base):
    """Tabla relacional para estadísticas rápidas (más vendidos, ingresos)."""
    __tablename__ = "pedido_items"

    id = Column(Integer, primary_key=True)
    pedido_id = Column(Integer, ForeignKey("pedidos.id"), nullable=False)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=True)
    nombre_producto = Column(String, nullable=False)  # snapshot del nombre
    cantidad = Column(Integer, default=1)
    variantes_seleccionadas = Column(JSON, nullable=True)
    precio_unitario = Column(Integer, default=0)
    subtotal = Column(Integer, default=0)

    pedido = relationship("Pedido", back_populates="items")


class Config(Base):
    """Clave-valor editable desde /admin. Ej: datos de transferencia, textos."""
    __tablename__ = "config"

    clave = Column(String, primary_key=True)
    valor = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Boton(Base):
    """
    Botón de la barra persistente. Totalmente configurable desde /admin.
    El dueño puede crear 0..N botones; si no hay ninguno, la barra queda vacía.
    """
    __tablename__ = "botones"

    id = Column(Integer, primary_key=True)
    texto = Column(String, nullable=False)          # lo que ve el cliente, con emoji
    accion = Column(String, default="abrir_menu")
    # abrir_menu | ver_carrito | mi_pedido | asesor | suscripciones
    # | abrir_categoria | abrir_url
    categoria_id = Column(Integer, ForeignKey("categorias.id"), nullable=True)
    # solo se usa si accion == "abrir_categoria"
    url = Column(String, nullable=True)
    # solo se usa si accion == "abrir_url" (https://, http://, tg://, wa.me)
    enlace_en_barra = Column(Boolean, default=False)
    # si accion == "abrir_url": True = mostrar en la barra de abajo (persistente),
    # False = mostrar arriba como botón inline clickeable directo
    orden = Column(Integer, default=0)
    activo = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class PlanSuscripcion(Base):
    """
    Plan de suscripción genérico, editable desde /admin.
    Sirve para cualquier rubro: agendas, servicio técnico, café, etc.
    Beneficios combinables: descuento % y/o ítems gratis por ciclo.
    """
    __tablename__ = "planes_suscripcion"

    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False)
    descripcion = Column(Text, nullable=True)
    precio = Column(Integer, default=0)             # CLP por ciclo
    dias_duracion = Column(Integer, default=30)     # días del ciclo
    horas_duracion = Column(Integer, default=0)     # horas adicionales
    minutos_duracion = Column(Integer, default=0)   # minutos adicionales
    # duración total = días + horas + minutos (combinables)
    descuento_porcentaje = Column(Integer, default=0)   # 0..100, 0 = sin descuento
    items_gratis_por_ciclo = Column(Integer, default=0) # 0 = sin ítems gratis
    chat_ia = Column(Boolean, default=False)
    # True = al aprobar el plan, se habilita chat con IA por el tiempo del plan
    ia_prompt = Column(Text, nullable=True)
    # personalidad/tema de la IA para este plan (ej: técnico, gastronómico...)
    ia_modelo = Column(String, nullable=True)
    # modelo de OpenRouter a usar (si vacío, usa el configurado por defecto)
    ia_inmersivo = Column(Boolean, default=False)
    # True = personaje 100% inmersivo: el system prompt es SOLO ia_prompt (más una
    # única línea legal de honestidad). NO se le pegan las "Pautas" genéricas de
    # asistente ni el contexto comercial (compras/suscripciones). Para personajes
    # de chat/rolplay donde las pautas de asesor rompen el personaje.
    ia_negative_prompt = Column(Text, nullable=True)
    # "negative prompt": lo que la IA NUNCA debe hacer (prohibiciones/límites
    # duros). Se agrega al system con prioridad, aparte del prompt positivo.
    # --- MEMBRESÍA PAGA DE GRUPO (v57) ---
    canal_acceso_id = Column(Integer, ForeignKey("canales.id"), nullable=True)
    # None = plan normal (no da acceso a ningún grupo).
    # Con valor = quien compre este plan entra a ESE grupo, y sale al vencer.
    orden = Column(Integer, default=0)
    activo = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class SuscripcionUsuario(Base):
    """Suscripción concreta de un cliente a un plan, con su ciclo y beneficios usados."""
    __tablename__ = "suscripciones_usuario"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)
    plan_id = Column(Integer, ForeignKey("planes_suscripcion.id"), nullable=False)
    estado = Column(String, default="pendiente_pago", index=True)
    # pendiente_pago -> activa -> vencida / cancelada
    fecha_inicio = Column(DateTime, nullable=True)
    fecha_vencimiento = Column(DateTime, nullable=True)
    aviso_previo_enviado = Column(Boolean, default=False)  # recordatorio pre-vencimiento
    aviso_vencido_enviado = Column(Boolean, default=False) # aviso al vencer
    items_gratis_usados = Column(Integer, default=0)   # en el ciclo actual
    comprobante_file_id = Column(String, nullable=True)
    # --- MEMBRESÍA PAGA DE GRUPO (v57) ---
    acceso_otorgado = Column(Boolean, default=False)
    # True = ya se le mandó el enlace de ingreso al grupo (no se manda dos veces)
    acceso_revocado = Column(Boolean, default=False)
    # True = ya se le sacó del grupo al vencer (no se intenta expulsar en loop)
    motivo_rechazo = Column(String, nullable=True)  # v78: por qué se rechazó el comprobante
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class CodigoSesionIA(Base):
    """
    Código único que conecta una suscripción con chat IA al sistema de clon.
    El código es aleatorio (no secuencial) para no revelar cuántos se han emitido.
    Prefijo configurable por negocio (ej: 'PA-', 'TEC-').
    """
    __tablename__ = "codigos_sesion_ia"

    id = Column(Integer, primary_key=True)
    codigo = Column(String, nullable=False, unique=True)   # ej: "PA-A3F9K2QP"
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)
    plan_id = Column(Integer, ForeignKey("planes_suscripcion.id"), nullable=True)
    suscripcion_id = Column(Integer,
        ForeignKey("suscripciones_usuario.id"), nullable=True)
    usado = Column(Boolean, default=False)       # se marca al primer uso
    activo = Column(Boolean, default=True)        # False = revocado
    fecha_creacion = Column(DateTime, default=_now)
    fecha_uso = Column(DateTime, nullable=True)   # cuándo se usó por primera vez


class EtiquetaProducto(Base):
    """
    Etiqueta libre asociada a un producto, definida por el dueño del negocio.
    Sirve para que la IA recomiende cruzando lo que dice el cliente con estas
    etiquetas. Genérico: 'romance', 'keto', 'cinematográfico', 'nivel-básico'...
    """
    __tablename__ = "etiquetas_producto"

    id = Column(Integer, primary_key=True)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)
    etiqueta = Column(String, nullable=False)     # texto libre, normalizado a minúscula
    created_at = Column(DateTime, default=_now)


class MensajeChatIA(Base):
    """
    Historial persistente del chat IA de suscripción de un cliente.

    A diferencia del historial en memoria (context.user_data), esto sobrevive al
    reinicio del bot y permite que la IA sea coherente entre sesiones distintas:
    puede recordar de qué se habló antes, no solo lo de la conversación actual.

    Solo se guarda el chat de SUSCRIPCIÓN (no el asistente de ventas genérico).
    Por privacidad (Ley 21.719 en Chile): el cliente debe estar avisado de que se
    guardan las conversaciones (ver config 'aviso_privacidad_chat'), y el dueño
    puede borrar el historial de un cliente a pedido (repo.borrar_historial_chat).
    """
    __tablename__ = "mensajes_chat_ia"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)
    rol = Column(String, nullable=False)          # "user" | "assistant"
    contenido = Column(Text, nullable=False)
    codigo_sesion = Column(String, nullable=True) # código con que se abrió (si aplica)
    plan_id = Column(Integer, ForeignKey("planes_suscripcion.id"), nullable=True)
    origen = Column(String, nullable=True)        # "ia" | "humano" (quién respondió)
    created_at = Column(DateTime, default=_now)


class IntervencionChat(Base):
    """
    Estado de intervención humana de la conversación de un cliente.

    Cuando 'activa' es True, el dueño (o su equipo) tomó el control del chat de
    ese cliente: sus mensajes ya NO los responde la IA, sino que se reenvían al
    admin, y lo que el admin escribe le llega al cliente. Se persiste en la BD
    del negocio para sobrevivir reinicios del bot.

    Transparencia (Ley 21.719): el cliente es avisado UNA vez, al entrar al chat,
    de que un miembro del equipo puede revisar o sumarse a la conversación
    (config 'aviso_intervencion_chat', que el dueño redacta). El cambio puntual
    IA↔humano no se notifica en cada transición: es un traspaso fluido de soporte,
    no un engaño sobre si alguien puede leer (eso ya se avisó de entrada).
    """
    __tablename__ = "intervencion_chat"

    user_id = Column(Integer, primary_key=True)   # cliente cuya conversación es
    activa = Column(Boolean, default=False)       # True = la maneja un humano
    tomada_en = Column(DateTime, nullable=True)   # cuándo se tomó
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class ArchivoDigital(Base):
    """
    Un archivo dentro de un producto digital tipo pack. Un producto puede tener
    varios (PDF + fotos + video + audio) que se entregan todos juntos al aprobar
    el pago. El campo tipo dice cómo reenviarlo por Telegram.
    """
    __tablename__ = "archivos_digitales"

    id = Column(Integer, primary_key=True)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)
    file_id = Column(String, nullable=False)      # file_id de Telegram
    tipo = Column(String, nullable=False)         # "documento"|"foto"|"video"|"audio"
    nombre = Column(String, nullable=True)        # nombre visible
    proteger_descarga = Column(Boolean, default=False)
    # True = se entrega con protect_content: bloquea reenvío y guardado en Telegram
    orden = Column(Integer, default=0)            # orden de entrega
    created_at = Column(DateTime, default=_now)


class MetodoPago(Base):
    """
    Método de pago editable desde /admin, por negocio.

    Reemplaza al viejo campo único 'instrucciones_pago' por una lista: el dueño
    puede ofrecer varias formas (transferencia, Mercado Pago, Flow, otra) y el
    cliente elige en el checkout. En esta fase el bot ENTREGA los datos/link que
    el dueño pega (pago manual por comprobante); el cobro automático con webhook
    es la Fase 4 y requiere credenciales de API que el dueño configura aparte.
    """
    __tablename__ = "metodos_pago"

    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False)       # ej: "Mercado Pago", "Transferencia"
    tipo = Column(String, default="otro")         # transferencia|mercadopago|flow|otro
    datos = Column(Text, nullable=True)           # link o instrucciones que pega el dueño
    # credenciales de API del PROPIO dueño (access token de MP/Flow), para el
    # cobro automático de la Fase 4. Las pega el dueño desde /admin; se muestran
    # SIEMPRE enmascaradas y el mensaje se borra del chat al guardar. En esta
    # fase se almacenan pero aún no se usan (falta el webhook, que necesita VPS).
    credenciales = Column(Text, nullable=True)
    activo = Column(Boolean, default=True)
    orden = Column(Integer, default=0)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Canal(Base):
    """
    Un canal o grupo de Telegram que el bot administra, por negocio.

    El bot debe ser ADMINISTRADOR del canal/grupo para publicar. Guardamos su
    chat_id (negativo para canales/grupos) y cómo se opera:
      - tipo: 'difusion' (canal, solo publicar) o 'conversacion' (grupo, la IA
        puede responder; requiere desactivar privacy mode del bot en BotFather).
      - modo: 'programado' (mensajes con hora fija), 'ia' (la IA genera y publica
        en ventanas horarias) o 'hibrido' (ambos).
      - ia_prompt: personalidad/tema para la IA de este canal.
      - ia_hora_inicio / ia_hora_fin: ventana (0-23) en que la IA puede publicar.
        Fuera de esa franja, la IA no toma control.
    """
    __tablename__ = "canales"

    id = Column(Integer, primary_key=True)
    chat_id = Column(String, nullable=False)      # id de Telegram del canal/grupo
    nombre = Column(String, nullable=True)        # nombre visible para el admin
    tipo = Column(String, default="difusion")     # difusion | conversacion
    modo = Column(String, default="programado")   # programado | ia | hibrido
    ia_prompt = Column(Text, nullable=True)
    ia_hora_inicio = Column(Integer, default=9)   # hora (0-23) inicio ventana IA
    # v49 — Botones bajo las publicaciones del canal.
    # La barra persistente (ReplyKeyboard) que ve el cliente en privado NO existe
    # en canales/grupos: Telegram no la soporta ahí (es personal de cada usuario).
    # Lo que SÍ funciona son botones INLINE pegados bajo el mensaje. Estos campos
    # controlan si cada publicación del canal lleva esos botones abajo.
    botones_activos = Column(Boolean, default=False)   # interruptor maestro
    botones_ids = Column(Text, nullable=True)
    # IDs de los botones (de la tabla `botones`) a mostrar, separados por comas.
    # None/vacío = usar TODOS los botones activos del negocio.
    ia_hora_fin = Column(Integer, default=22)     # hora (0-23) fin ventana IA
    # v84 — cada cuántas horas publica la IA en ESTE canal. Antes estaba
    # hardcodeado en el runner (MIN_ENTRE_IA = 3600) y el dueño no lo podía tocar.
    ia_freq_horas = Column(Integer, default=6)
    # v89 — hora de la última publicación automática, para que el espaciado
    # sobreviva a los reinicios. Antes el reloj vivía solo en memoria (en el
    # runner): al reiniciar el bot se borraba y re-posteaba al instante,
    # ignorando la frecuencia. Cada modo lleva su propio reloj:
    #   ia_ultima_pub   -> posts de TEXTO que escribe la IA
    #   foto_ultima_pub -> banco de fotos (cadencia propia foto_banco_horas)
    ia_ultima_pub = Column(DateTime, nullable=True)
    foto_ultima_pub = Column(DateTime, nullable=True)
    activo = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class MensajeProgramado(Base):
    """
    Un mensaje en la cola de publicación programada de un canal.

    Soporta texto + una media opcional (foto o video) por su file_id de Telegram.
    dia_semana (0=lunes..6=domingo) es solo para agrupar la vista por semana en
    el admin; el disparo real usa fecha_hora. 'enviado' evita reenvíos: el loop
    del runner lo marca True apenas lo publica.
    """
    __tablename__ = "mensajes_programados"

    id = Column(Integer, primary_key=True)
    canal_id = Column(Integer, ForeignKey("canales.id"), nullable=False)
    contenido = Column(Text, nullable=True)       # texto del mensaje (opcional si hay media)
    media_file_id = Column(String, nullable=True) # file_id de foto/video (opcional)
    media_tipo = Column(String, nullable=True)    # "foto" | "video" | None
    fecha_hora = Column(DateTime, nullable=False) # cuándo se debe publicar (UTC)
    dia_semana = Column(Integer, nullable=True)   # 0=lun..6=dom (solo para la vista)
    enviado = Column(Boolean, default=False)
    created_at = Column(DateTime, default=_now)

class EventoMembresia(Base):
    """
    Registro de altas/bajas de miembros de un canal o grupo, para las métricas
    de crecimiento del panel (últimas 24h / semana / mes / total).

    Dos fuentes según lo que Telegram permite:
      - GRUPOS: evento real por persona. Telegram avisa cada join/leave via
        ChatMemberHandler, así que 'tipo' es "join" o "leave" y hay una fila por
        persona. 'delta' es +1 o -1.
      - CANALES: Telegram NO entrega joins/leaves individuales por privacidad.
        Se guarda un snapshot periódico del total de suscriptores; 'tipo' es
        "snapshot" y 'total' lleva el conteo. La variación se calcula comparando
        snapshots (no hay desglose alta/baja, solo el neto).

    Diseño genérico: sirve para cualquier rubro; solo cuenta membresía, no toca
    datos personales del miembro (no guardamos quién, solo el hecho y la fecha).
    """
    __tablename__ = "eventos_membresia"

    id = Column(Integer, primary_key=True)
    canal_id = Column(Integer, ForeignKey("canales.id"), nullable=False, index=True)
    tipo = Column(String, nullable=False)         # "join" | "leave" | "snapshot"
    delta = Column(Integer, default=0)            # +1 alta, -1 baja, 0 snapshot
    total = Column(Integer, nullable=True)        # total de miembros (solo snapshot)
    created_at = Column(DateTime, default=_now, index=True)

class ConsumoIA(Base):
    """
    Registro de cada llamada a la IA, para auditoría y reportes de costo.

    Vive en la BD de CADA negocio (el aislamiento por tenant/admin_id se
    mantiene intacto: nadie ve el consumo de otro negocio). Guarda los tokens
    de entrada/salida y el costo en USD que reporta OpenRouter en 'usage'.
    origen: 'asistente' (ventas), 'chat' (suscripción), 'bridge' (código),
    'canal' (publicación automática).
    """
    __tablename__ = "consumo_ia"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=True)      # cliente que gatilló la llamada
    modelo = Column(String, nullable=True)
    origen = Column(String, default="chat")
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    costo_usd = Column(Float, default=0.0)
    created_at = Column(DateTime, default=_now, index=True)


class Cupon(Base):
    """
    Cupón de descuento del negocio, editable desde /admin.

    Feature estándar de tiendas (promo codes): el dueño crea un código
    (ej: 'PROMO10'), define si descuenta un porcentaje o un monto fijo,
    cuántas veces se puede usar en total y hasta cuándo. El cliente lo
    escribe en el checkout y el total baja al instante.

      - tipo: "porcentaje" (valor = 0..100) o "monto" (valor = CLP fijo).
      - usos_max: tope total de usos (None = ilimitado).
      - usos: cuántas veces ya se usó (se suma al CREAR el pedido).
      - vence: fecha límite (None = no vence).
    """
    __tablename__ = "cupones"

    id = Column(Integer, primary_key=True)
    codigo = Column(String, nullable=False, unique=True)  # se guarda en MAYÚSCULA
    tipo = Column(String, default="porcentaje")           # porcentaje | monto
    valor = Column(Integer, default=0)
    usos_max = Column(Integer, nullable=True)             # None = ilimitado
    usos = Column(Integer, default=0)
    vence = Column(DateTime, nullable=True)               # None = no vence
    activo = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class FotoBanco(Base):
    """
    v83 — BANCO DE FOTOS: el dueño carga fotos y la IA las va publicando de a
    poco, escribiéndole a cada una un texto que le pegue.

    La IA NO inventa imágenes: publica SOLO lo que el dueño subió. Eso es
    deliberado — es su cara, su marca y su responsabilidad legal. La IA aporta
    el copy y el timing, no el material.

    Es MULTIRUBRO por diseño: sirve igual para una creadora de contenido que
    para PapelArte publicando agendas. Lo que cambia es el `contexto` que el
    dueño le da a cada foto y el prompt del canal.

      - file_id: el archivo YA vive en los servidores de Telegram. No se guarda
        el binario: se guarda la referencia. (Ojo: un file_id es válido solo
        para el bot que lo recibió — por eso el banco es por tenant.)
      - contexto: lo que el dueño le cuenta a la IA sobre ESTA foto
        ("agenda 2026 tapa dura", "sesión en la playa"). Opcional pero es lo
        que separa un caption genérico de uno que vende.
      - caption_fijo: si el dueño YA sabe qué texto quiere, lo escribe y la IA
        no toca nada. El banco funciona sin IA si así lo quiere.
      - publicada / fecha_publicada: para no repetir. El ciclo recorre el banco
        y cuando se acaba, vuelve a empezar (si `reciclar` está encendido).
      - veces_publicada: cuántas vueltas lleva. Al reciclar se elige siempre la
        menos publicada, para que el feed no se sienta repetido.
      - orden: si el dueño quiere una secuencia concreta. 0 = da lo mismo.
      - activa: soft-delete. Una foto retirada no se borra: deja de salir.
    """
    __tablename__ = "fotos_banco"

    id = Column(Integer, primary_key=True)
    canal_id = Column(Integer, ForeignKey("canales.id"), nullable=True)
    file_id = Column(String, nullable=False)
    tipo = Column(String, default="foto")          # foto | video
    contexto = Column(Text, nullable=True)         # lo que el dueño le cuenta a la IA
    # v92 — momento/categoría de la foto (buenos_dias, almuerzo, tarde, noche,
    # casual, especial, u otra que escriba el dueño). Sirve para dos cosas:
    #   1) que la publicación calce con la hora real (foto de "buenos días" a la
    #      mañana, "noche" de noche);
    #   2) alternar formato sin repetir. La puede poner el dueño a mano o
    #      proponerla la IA mirando la foto (con revisión del dueño).
    etiqueta = Column(String, nullable=True)
    caption_fijo = Column(Text, nullable=True)     # si lo define, la IA no escribe
    caption_generado = Column(Text, nullable=True) # lo último que escribió la IA
    publicada = Column(Boolean, default=False)
    veces_publicada = Column(Integer, default=0)
    fecha_publicada = Column(DateTime, nullable=True)
    orden = Column(Integer, default=0)
    activa = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class FechaClave(Base):
    """
    v83 — FECHAS CLAVE del negocio (Día del Padre, Navidad, Black Friday...).

    Idea de Álvaro, y es la que hace esto MULTIRUBRO de verdad: la IA no sabe
    sola qué fechas le importan a TU negocio. Acá el dueño las declara, y
    cuando la fecha se acerca, la IA lo sabe y ajusta el discurso: empuja la
    agenda de regalo si viene el Día del Padre, o lo que corresponda.

      - dia / mes: la fecha (sin año: se repite todos los años).
      - dias_antes: cuántos días antes empieza a "estar cerca" (default 14).
      - enfasis: lo que el dueño quiere que la IA empuje en esos días
        ("las agendas de tapa dura, ideal para regalo").
    """
    __tablename__ = "fechas_clave"

    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False)        # "Día del Padre"
    dia = Column(Integer, nullable=False)
    mes = Column(Integer, nullable=False)
    dias_antes = Column(Integer, default=14)
    enfasis = Column(Text, nullable=True)          # qué empujar en esos días
    activa = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)


class VigilanciaCanal(Base):
    """
    Configuración de vigilancia (moderación automática) de UN canal/grupo.

    Nace del problema real del grupo de comentarios ligado a un canal: Telegram
    lo deja semi-abierto y se llena de spam y publicidad de otros canales. Cada
    canal/grupo tiene su propia config: lo que sirve para un grupo de clientes no
    sirve para uno cerrado.

    Reglas (todas opcionales, se prenden por separado):
      - cerrado: "acá no entra nadie". Quien se una es expulsado de inmediato.
        Pensado para el grupo de comentarios que debe quedar solo con los que ya
        están. Los admins nunca son expulsados.
      - bloquear_enlaces: borra mensajes con http/t.me/@usuario/invitaciones. Es
        lo que mata la publicidad de otros grupos.
      - bloquear_reenvios: borra mensajes reenviados desde otros canales (el
        spam típico llega así).
      - palabras_prohibidas: lista separada por comas, definida por el dueño.
      - antiflood_mensajes / antiflood_segundos: si alguien manda N mensajes en
        M segundos, se le aplica la sanción. 0 = apagado.
      - accion: qué hacer ante una infracción.
          "advertir"  -> borra el mensaje, advierte, y expulsa al reincidir
                         (por defecto, es lo que pidió Alvaro)
          "borrar"    -> solo borra el mensaje
          "silenciar" -> borra y silencia (mute) sin expulsar
          "expulsar"  -> borra y expulsa de inmediato
      - max_advertencias: cuántos strikes aguanta antes de expulsar (si
        accion="advertir").
    """
    __tablename__ = "vigilancia_canal"

    canal_id = Column(Integer, ForeignKey("canales.id"), primary_key=True)
    activa = Column(Boolean, default=False)        # interruptor maestro
    cerrado = Column(Boolean, default=False)       # "acá no entra nadie"
    bloquear_enlaces = Column(Boolean, default=True)
    bloquear_reenvios = Column(Boolean, default=True)
    palabras_prohibidas = Column(Text, nullable=True)   # "spam,promo,gratis"
    antiflood_mensajes = Column(Integer, default=0)     # 0 = apagado
    antiflood_segundos = Column(Integer, default=10)
    accion = Column(String, default="advertir")
    max_advertencias = Column(Integer, default=2)
    responder_en_grupo = Column(Boolean, default=False)
    # v48 — "Solo comentarios": el grupo enlazado a un canal deja de servir como
    # sala de chat, pero SIGUE permitiendo comentar los posts del canal.
    #
    # Por qué existe: en Telegram, comentar un post del canal y "ser miembro del
    # grupo" son LA MISMA COSA. Expulsar a alguien del grupo le quita también la
    # capacidad de comentar. Por eso "Grupo cerrado" no sirve para este caso.
    # La distinción que SÍ se puede hacer es a nivel de MENSAJE: un comentario
    # legítimo cuelga del hilo del post (Telegram lo marca con
    # is_topic_message / reply_to_message al post reenviado); un mensaje suelto
    # de chat, no. Ese es el que se borra.
    solo_comentarios = Column(Boolean, default=False)
    aviso_solo_comentarios = Column(Text, nullable=True)  # None = texto por defecto
    aviso_segundos = Column(Integer, default=20)  # 0 = el aviso NO se autoborra
    # v76 — avisar AL ENTRAR, sin esperar a que el recién llegado escriba algo
    # suelto y se lo tengan que borrar. Reportado por Álvaro para el grupo de
    # comentarios de PapelArte.
    avisar_al_entrar = Column(Boolean, default=False)
    # False (default) = en este grupo el bot SOLO VIGILA: no responde /start,
    #   /estado, botones ni el asistente de ventas. Es lo que se quiere en el
    #   grupo de comentarios de un canal (el bot cuida la puerta y se calla).
    # True = el bot también atiende ahí como si fuera un chat privado.
    # Los chats privados NO se ven afectados por este interruptor: ahí el bot
    # siempre atiende normal.
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class AdvertenciaUsuario(Base):
    """
    Strikes acumulados de un usuario en un canal/grupo. Persistente: sobrevive al
    reinicio del bot, así el reincidente no se salva reiniciando nada.
    """
    __tablename__ = "advertencias_usuario"

    id = Column(Integer, primary_key=True)
    canal_id = Column(Integer, ForeignKey("canales.id"), nullable=False, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    cantidad = Column(Integer, default=0)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class LogModeracion(Base):
    """
    Registro de cada acción automática del bot (borró, advirtió, silenció,
    expulsó) con su motivo. Es lo que el dueño ve en "📜 Registro": le da
    transparencia sobre qué está haciendo el bot en su grupo, y le sirve de
    respaldo si alguien reclama que lo echaron.

    No guarda el contenido del mensaje infractor completo: solo un extracto corto
    para que el dueño entienda el contexto.
    """
    __tablename__ = "log_moderacion"

    id = Column(Integer, primary_key=True)
    canal_id = Column(Integer, ForeignKey("canales.id"), nullable=False, index=True)
    user_id = Column(Integer, nullable=True)
    nombre_usuario = Column(String, nullable=True)
    accion = Column(String, nullable=False)     # borrado|advertido|silenciado|expulsado
    motivo = Column(String, nullable=True)      # enlace|reenvio|palabra|flood|cerrado
    extracto = Column(String, nullable=True)    # primeros caracteres del mensaje
    created_at = Column(DateTime, default=_now, index=True)


class SolicitudPendiente(Base):
    """
    v59 — Solicitud de ingreso a un grupo que quedó EN ESPERA porque el cliente
    pagó pero nunca confirmó ser mayor de 18.

    Por qué existe: el middleware de edad solo corre en chats privados, así que
    una solicitud de ingreso a un grupo nunca pasaba por él. Antes se podía
    entrar al grupo sin haber confirmado la edad jamás.

    Cómo funciona: la solicitud NO se rechaza (rechazarla obligaría al cliente a
    pedir entrar de nuevo). Se deja pendiente en Telegram, se guarda acá, y el
    bot le escribe por privado con el botón de confirmación. Apenas confirma la
    edad, se le aprueba la entrada sola.

    Persistente a propósito: si el bot se reinicia entremedio, la solicitud sigue
    esperando en Telegram y nosotros seguimos sabiendo de ella.
    """
    __tablename__ = "solicitudes_pendientes"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    chat_id = Column(String, nullable=False)   # grupo al que pidió entrar
    canal_id = Column(Integer, ForeignKey("canales.id"), nullable=True)
    resuelta = Column(Boolean, default=False)  # True = ya se aprobó/descartó
    created_at = Column(DateTime, default=_now)


class VistaProducto(Base):
    """
    v88 — Registro de qué CONTENIDO miró cada cliente (abrir la ficha de un
    producto). Sirve para la vista del dueño "qué miró cada uno": cuántos videos,
    fotos, PDFs, etc. abrió una persona, y sus nombres.

    UNA fila por (usuario, producto): la primera vista la crea; las siguientes
    suben `veces` y actualizan `ultima_vez`. Así el conteo de productos distintos
    vistos es directo y la tabla no crece sin control (máx usuarios × productos).

    `producto_id` NO lleva ForeignKey a propósito: si el dueño borra el producto,
    el registro sobrevive con su `nombre_producto` (snapshot del nombre al mirarlo).
    """
    __tablename__ = "vistas_producto"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)
    producto_id = Column(Integer, nullable=True, index=True)
    tipo = Column(String, nullable=False, index=True)   # video|foto|documento|audio|pack|otro
    nombre_producto = Column(String, nullable=True)     # snapshot del nombre al mirarlo
    veces = Column(Integer, default=1)                  # cuántas veces lo abrió
    created_at = Column(DateTime, default=_now)         # primera vez que lo miró
    ultima_vez = Column(DateTime, default=_now)


# Tablas que viven en la BD de CADA negocio (aislamiento total).
TABLAS_TIENDA = [
    Usuario.__table__, Categoria.__table__, Producto.__table__,
    Variante.__table__, Pedido.__table__, PedidoItem.__table__,
    Config.__table__, Boton.__table__,
    PlanSuscripcion.__table__, SuscripcionUsuario.__table__,
    CodigoSesionIA.__table__, EtiquetaProducto.__table__,
    ArchivoDigital.__table__, MensajeChatIA.__table__,
    MetodoPago.__table__, Canal.__table__, MensajeProgramado.__table__,
    ConsumoIA.__table__, IntervencionChat.__table__,
    EventoMembresia.__table__,
    VigilanciaCanal.__table__, AdvertenciaUsuario.__table__,
    LogModeracion.__table__, Cupon.__table__,
    SolicitudPendiente.__table__,
    # v83 — banco de fotos + fechas clave. OJO: create_all recibe esta lista
    # EXPLÍCITA, así que una tabla que no esté acá NO se crea nunca (y falla
    # mudo: recién revienta al primer query). Toda tabla nueva se suma aquí.
    FotoBanco.__table__, FechaClave.__table__,
    VistaProducto.__table__,   # v88 — qué contenido miró cada cliente
]


def init_engine(db_path="tienda.db"):
    """BD de un negocio individual. Crea solo las tablas de tienda."""
    engine = create_engine(f"sqlite:///{db_path}", future=True)
    Base.metadata.create_all(engine, tables=TABLAS_TIENDA)
    _migrar_columnas(engine)
    return engine


def _migrar_columnas(engine):
    """
    Migraciones ligeras para BDs creadas con versiones anteriores.
    Agrega columnas nuevas que create_all no añade a tablas existentes.
    """
    from sqlalchemy import text, inspect
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("botones")}
    if "url" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE botones ADD COLUMN url VARCHAR"))
    if "enlace_en_barra" not in cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE botones ADD COLUMN enlace_en_barra BOOLEAN DEFAULT 0"))
    pcols = {c["name"] for c in insp.get_columns("productos")}
    if "url" not in pcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE productos ADD COLUMN url VARCHAR"))
    if "cantidad_fija" not in pcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE productos ADD COLUMN cantidad_fija BOOLEAN DEFAULT 0"))
    # producto digital (Fase 3): entrega automática al aprobar
    if "entrega_tipo" not in pcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE productos ADD COLUMN entrega_tipo VARCHAR"))
    if "archivo_file_id" not in pcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE productos ADD COLUMN archivo_file_id VARCHAR"))
    if "archivo_nombre" not in pcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE productos ADD COLUMN archivo_nombre VARCHAR"))
    if "archivo_tipo" not in pcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE productos ADD COLUMN archivo_tipo VARCHAR"))
    if "contenido_texto" not in pcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE productos ADD COLUMN contenido_texto TEXT"))
    if "es_gratis" not in pcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE productos ADD COLUMN es_gratis BOOLEAN DEFAULT 0"))
    if "proteger_descarga" not in pcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE productos ADD COLUMN proteger_descarga BOOLEAN DEFAULT 0"))
    # archivos de pack: protección por archivo individual
    acols = {c["name"] for c in insp.get_columns("archivos_digitales")}
    if "proteger_descarga" not in acols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE archivos_digitales ADD COLUMN proteger_descarga BOOLEAN DEFAULT 0"))
    plcols = {c["name"] for c in insp.get_columns("planes_suscripcion")}
    if "horas_duracion" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion ADD COLUMN horas_duracion INTEGER DEFAULT 0"))
    if "minutos_duracion" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion ADD COLUMN minutos_duracion INTEGER DEFAULT 0"))
    if "chat_ia" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion ADD COLUMN chat_ia BOOLEAN DEFAULT 0"))
    # --- membresía paga de grupo (v57) ---
    if "canal_acceso_id" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion ADD COLUMN canal_acceso_id INTEGER"))
    sucols = {c["name"] for c in insp.get_columns("suscripciones_usuario")}
    if "acceso_otorgado" not in sucols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE suscripciones_usuario "
                "ADD COLUMN acceso_otorgado BOOLEAN DEFAULT 0"))
    if "acceso_revocado" not in sucols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE suscripciones_usuario "
                "ADD COLUMN acceso_revocado BOOLEAN DEFAULT 0"))
    if "ia_prompt" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion ADD COLUMN ia_prompt TEXT"))
    if "ia_modelo" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion ADD COLUMN ia_modelo VARCHAR"))
    if "ia_inmersivo" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion "
                "ADD COLUMN ia_inmersivo BOOLEAN DEFAULT 0"))
    if "ia_negative_prompt" not in plcols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE planes_suscripcion "
                "ADD COLUMN ia_negative_prompt TEXT"))
    # --- envío físico (v58) ---
    # se re-inspecciona la tabla: 'pcols' se leyó mucho antes y puede estar viejo
    pcols_envio = {c["name"] for c in insp.get_columns("productos")}
    if "requiere_envio" not in pcols_envio:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE productos ADD COLUMN requiere_envio BOOLEAN DEFAULT 0"))
    if "peso_gramos" not in pcols_envio:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE productos ADD COLUMN peso_gramos INTEGER"))
    scols = {c["name"] for c in insp.get_columns("suscripciones_usuario")}
    if "aviso_previo_enviado" not in scols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE suscripciones_usuario ADD COLUMN aviso_previo_enviado BOOLEAN DEFAULT 0"))
    if "aviso_vencido_enviado" not in scols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE suscripciones_usuario ADD COLUMN aviso_vencido_enviado BOOLEAN DEFAULT 0"))

    # Tabla metodos_pago (feature nueva): create_all es idempotente, solo la
    # crea si falta en una BD vieja; si ya existe, no hace nada.
    if not insp.has_table("metodos_pago"):
        Base.metadata.create_all(engine, tables=[MetodoPago.__table__])
    else:
        mcols = {c["name"] for c in insp.get_columns("metodos_pago")}
        if "credenciales" not in mcols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE metodos_pago ADD COLUMN credenciales TEXT"))

    # verificación de edad (middleware): columnas nuevas en usuarios
    ucols = {c["name"] for c in insp.get_columns("usuarios")}
    if "edad_verificada" not in ucols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE usuarios ADD COLUMN edad_verificada BOOLEAN DEFAULT 0"))
    if "edad_verificada_en" not in ucols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE usuarios ADD COLUMN edad_verificada_en DATETIME"))

    # Tabla consumo_ia (auditoría de tokens/costo por negocio): idempotente.
    if not insp.has_table("consumo_ia"):
        Base.metadata.create_all(engine, tables=[ConsumoIA.__table__])

    # Intervención humana: columna 'origen' en el historial + tabla de estado.
    if insp.has_table("mensajes_chat_ia"):
        mcols = {c["name"] for c in insp.get_columns("mensajes_chat_ia")}
        if "origen" not in mcols:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE mensajes_chat_ia ADD COLUMN origen VARCHAR"))
    if not insp.has_table("intervencion_chat"):
        Base.metadata.create_all(engine, tables=[IntervencionChat.__table__])

    # Tablas de administración de canal/grupo (feature nueva): idempotente.
    if not insp.has_table("canales"):
        Base.metadata.create_all(engine, tables=[Canal.__table__])
    if not insp.has_table("mensajes_programados"):
        Base.metadata.create_all(engine, tables=[MensajeProgramado.__table__])

    # Vigilancia de canales/grupos (moderación automática): tablas nuevas, se
    # crean solas en las BDs viejas. create_all es idempotente: si ya existen,
    # no hace nada. No hay que borrar data/.
    for tabla_obj, nombre_tabla in (
            (VigilanciaCanal.__table__, "vigilancia_canal"),
            (AdvertenciaUsuario.__table__, "advertencias_usuario"),
            (LogModeracion.__table__, "log_moderacion"),
            (Cupon.__table__, "cupones")):
        if not insp.has_table(nombre_tabla):
            Base.metadata.create_all(engine, tables=[tabla_obj])

    # v45: interruptor "responder en el grupo" por canal. En BDs que ya tenían
    # la tabla vigilancia_canal, la columna hay que agregarla con ALTER TABLE
    # (create_all no toca tablas existentes). Default 0 = solo vigila, no habla.
    # v49: botones inline bajo las publicaciones del canal
    if insp.has_table("canales"):
        ccols = {c["name"] for c in insp.get_columns("canales")}
        # v84: ia_freq_horas — cada cuántas horas publica la IA en este canal.
        # v89: ia_ultima_pub / foto_ultima_pub — marca del último post, para que
        #      el espaciado sobreviva al reinicio (antes vivía solo en memoria).
        for col, tipo in (("botones_activos", "BOOLEAN DEFAULT 0"),
                          ("botones_ids", "TEXT"),
                          ("ia_freq_horas", "INTEGER DEFAULT 6"),
                          ("ia_ultima_pub", "DATETIME"),
                          ("foto_ultima_pub", "DATETIME")):
            if col not in ccols:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE canales ADD COLUMN {col} {tipo}"))

    # v92 — etiqueta/momento por foto del banco (buenos días, almuerzo, noche…).
    # create_all no la agrega a la tabla que ya existe; ALTER TABLE la suma sin
    # borrar data/.
    if insp.has_table("fotos_banco"):
        fcols = {c["name"] for c in insp.get_columns("fotos_banco")}
        if "etiqueta" not in fcols:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE fotos_banco ADD COLUMN etiqueta VARCHAR"))

    if insp.has_table("vigilancia_canal"):
        vcols = {c["name"] for c in insp.get_columns("vigilancia_canal")}
        nuevas = {
            "responder_en_grupo": "BOOLEAN DEFAULT 0",
            "solo_comentarios": "BOOLEAN DEFAULT 0",
            "aviso_solo_comentarios": "TEXT",
            "aviso_segundos": "INTEGER DEFAULT 20",
            "avisar_al_entrar": "BOOLEAN DEFAULT 0",   # v76
        }
        for col, tipo in nuevas.items():
            if col not in vcols:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE vigilancia_canal ADD COLUMN {col} {tipo}"))

    # v60 — marca de agua por comprador + propinas: columnas nuevas en productos
    pcols_v60 = {c["name"] for c in insp.get_columns("productos")}
    for col in ("marca_agua", "marca_agua_video", "es_propina"):
        if col not in pcols_v60:
            with engine.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE productos ADD COLUMN {col} BOOLEAN DEFAULT 0"))

    # v63 — intensidad de la marca de agua. Es TEXT, no BOOLEAN, por eso va
    # aparte. Las BDs que ya existen se quedan en 'media' (el default), que es
    # el nivel calibrado: se lee sobre claro y sobre oscuro sin tapar la foto.
    if "marca_agua_intensidad" not in pcols_v60:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE productos ADD COLUMN marca_agua_intensidad "
                "TEXT DEFAULT 'media'"))

    # v65 — teaser (muestra gratis + gancho diferido)
    for col, tipo in (("teaser_file_id", "TEXT"),
                      ("teaser_tipo", "TEXT"),
                      ("teaser_texto", "TEXT"),
                      ("teaser_segundos", "INTEGER DEFAULT 0")):
        if col not in pcols_v60:
            with engine.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE productos ADD COLUMN {col} {tipo}"))

    # v59 — solicitudes de ingreso en espera de confirmación de edad.
    # Tabla nueva: se crea sola en las BDs viejas. No hay que borrar data/.
    if not insp.has_table("solicitudes_pendientes"):
        Base.metadata.create_all(
            engine, tables=[SolicitudPendiente.__table__])

    # v78 — motivo de rechazo del comprobante (pedidos y suscripciones), para
    # que "❌ Rechazar" pueda avisarle al cliente POR QUÉ, no solo que se rechazó.
    pedcols_v78 = {c["name"] for c in insp.get_columns("pedidos")}
    if "motivo_rechazo" not in pedcols_v78:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE pedidos ADD COLUMN motivo_rechazo TEXT"))
    sucols_v78 = {c["name"] for c in insp.get_columns("suscripciones_usuario")}
    if "motivo_rechazo" not in sucols_v78:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE suscripciones_usuario ADD COLUMN motivo_rechazo TEXT"))

    # IMPORTANTE: el `insp` de arriba se tomó una sola foto de la BD al entrar a
    # esta función. Si en el camino creamos tablas nuevas (consumo_ia, canales,
    # etc.), ese inspector viejo NO las ve. Lo refrescamos antes de crear índices
    # para no chocar contra tablas que create_all recién agregó.
    insp = inspect(engine)

    # Índices sobre columnas "calientes" (las que más se filtran/ordenan). En
    # SQLite, CREATE INDEX IF NOT EXISTS es idempotente y barato; en BDs nuevas
    # ya vienen de los Column(index=True), y en BDs viejas los agrega aquí sin
    # tener que borrar data/. Cada índice acelera las vistas de consumo IA,
    # métricas de miembros, historial de chat y el loop de vencimientos.
    _INDICES = [
        ("ix_consumo_ia_created_at", "consumo_ia", "created_at"),
        ("ix_mensajes_chat_ia_user_id", "mensajes_chat_ia", "user_id"),
        ("ix_eventos_membresia_canal_id", "eventos_membresia", "canal_id"),
        ("ix_eventos_membresia_created_at", "eventos_membresia", "created_at"),
        ("ix_codigos_sesion_ia_user_id", "codigos_sesion_ia", "user_id"),
        ("ix_suscripciones_usuario_user_id", "suscripciones_usuario", "user_id"),
        ("ix_suscripciones_usuario_estado", "suscripciones_usuario", "estado"),
        ("ix_pedidos_user_id", "pedidos", "user_id"),
        ("ix_pedidos_estado", "pedidos", "estado"),
        ("ix_advertencias_usuario_canal_id", "advertencias_usuario", "canal_id"),
        ("ix_advertencias_usuario_user_id", "advertencias_usuario", "user_id"),
        ("ix_log_moderacion_canal_id", "log_moderacion", "canal_id"),
        ("ix_log_moderacion_created_at", "log_moderacion", "created_at"),
    ]
    with engine.begin() as conn:
        for nombre_idx, tabla, columna in _INDICES:
            if insp.has_table(tabla):
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {nombre_idx} "
                    f"ON {tabla} ({columna})"))


def init_central(db_path="central.db"):
    """BD central: registro de negocios (tenants) + log de accesos de auditoría."""
    engine = create_engine(f"sqlite:///{db_path}", future=True)
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, AccesoAuditoria.__table__,
                        TenantConfig.__table__, TenantEliminado.__table__])
    _migrar_columnas_central(engine)
    return engine


def _migrar_columnas_central(engine):
    """
    v69 — Igual que _migrar_columnas, pero para la BD CENTRAL. Las centrales que
    ya existen no tienen las columnas nuevas y create_all no las agrega a una
    tabla que ya está creada. Sin esto, un central.db viejo revienta al arrancar.
    """
    from sqlalchemy import text, inspect
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("accesos_auditoria")}
    if "tipo" not in cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE accesos_auditoria ADD COLUMN tipo VARCHAR "
                "DEFAULT 'chat'"))

    # v69 — Sellar la marca de agua alta de ids. Si esta central ya venía de una
    # versión anterior, pudo haber borrado negocios sin dejar rastro: el id más
    # alto que existió alguna vez se perdió. No podemos recuperarlo de la tabla
    # tenants, pero SÍ de los archivos que quedaron en data/: cada tienda_N.db
    # es la prueba de que el id N se usó. Los sembramos como "quemados" para que
    # crear_tenant nunca los vuelva a entregar.
    from pathlib import Path
    import re as _re
    vivos = set()
    quemados = set()
    with engine.begin() as conn:
        for (i,) in conn.execute(text("SELECT id FROM tenants")):
            vivos.add(int(i))
        for (i,) in conn.execute(text("SELECT tenant_id FROM tenants_eliminados")):
            quemados.add(int(i))
        for db in Path("data").glob("tienda_*.db") if Path("data").exists() else []:
            m = _re.fullmatch(r"tienda_(\d+)", db.stem)
            if not m:
                continue
            tid = int(m.group(1))
            if tid in vivos or tid in quemados:
                continue
            conn.execute(
                text("INSERT INTO tenants_eliminados "
                     "(tenant_id, nombre_negocio, bd_archivada, created_at) "
                     "VALUES (:t, :n, :p, :f)"),
                {"t": tid, "n": "(negocio anterior, id recuperado de data/)",
                 "p": str(db), "f": _now()})


def make_session(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)
