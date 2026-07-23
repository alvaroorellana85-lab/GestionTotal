"""
Capa de acceso a datos. Todas las queries pasan por aquí para mantener
los handlers limpios. Cada función recibe una session activa.
"""
import secrets
from datetime import datetime, timezone
from sqlalchemy import select, func, and_, or_, cast, String
from datetime import timedelta
from .. import cifrado
from .models import (
    Usuario, Categoria, Producto, Variante, Pedido, PedidoItem, Config,
    Boton, PlanSuscripcion, SuscripcionUsuario, CodigoSesionIA,
    EtiquetaProducto, ArchivoDigital, MensajeChatIA, MetodoPago,
    Canal, MensajeProgramado, ConsumoIA, IntervencionChat, EventoMembresia,
    VigilanciaCanal, AdvertenciaUsuario, LogModeracion, Cupon,
    SolicitudPendiente, FotoBanco, FechaClave, VistaProducto,
    _aware
)


# Claves de la tabla `config` cuyo VALOR es un secreto (API keys). Se cifran al
# guardar y se descifran al leer, de forma transparente, si hay clave maestra en
# el .env (TIENDA_SECRET_KEY). Sin clave maestra, se comportan como texto plano
# de siempre (retrocompatible). El resto de las configs (textos, datos de pago
# públicos) NO se tocan: no son secretos.
CLAVES_SECRETAS = {"ia_api_key", "ia_api_key_canal"}


def _now():
    return datetime.now(timezone.utc)


# ---------- USUARIOS ----------

def get_or_create_usuario(s, user_id, username=None, nombre=None):
    u = s.get(Usuario, user_id)
    if u is None:
        u = Usuario(id=user_id, username=username, nombre=nombre)
        s.add(u)
        s.commit()
    else:
        if username and u.username != username:
            u.username = username
            s.commit()
    return u


def actualizar_datos_cliente(s, user_id, nombre=None, email=None, telefono=None):
    u = s.get(Usuario, user_id)
    if u is None:
        return None
    if nombre is not None:
        u.nombre = nombre
    if email is not None:
        u.email = email
    if telefono is not None:
        u.telefono = telefono
    s.commit()
    return u


def edad_verificada(s, user_id):
    """True si el usuario ya confirmó ser mayor de edad en este negocio."""
    u = s.get(Usuario, user_id)
    return bool(u and u.edad_verificada)


def marcar_edad_verificada(s, user_id, username=None, nombre=None):
    """Registra la confirmación de mayoría de edad (persiste en usuarios)."""
    u = get_or_create_usuario(s, user_id, username, nombre)
    u.edad_verificada = True
    u.edad_verificada_en = _now()
    s.commit()
    return u


# ---------- CATEGORIAS (árbol anidado) ----------

MAX_NIVELES = 7


def listar_categorias(s, solo_activas=True):
    """Todas las categorías (plano). Se usa para el catálogo del asistente IA."""
    stmt = select(Categoria)
    if solo_activas:
        stmt = stmt.where(Categoria.activa.is_(True))
    stmt = stmt.order_by(Categoria.orden, Categoria.nombre)
    return list(s.scalars(stmt))


def listar_subcategorias(s, parent_id=None, solo_activas=True):
    """
    Categorías hijas directas de parent_id.
    parent_id=None devuelve las categorías raíz (primer nivel).
    """
    stmt = select(Categoria).where(Categoria.parent_id.is_(parent_id) if parent_id is None
                                   else Categoria.parent_id == parent_id)
    if solo_activas:
        stmt = stmt.where(Categoria.activa.is_(True))
    stmt = stmt.order_by(Categoria.orden, Categoria.nombre)
    return list(s.scalars(stmt))


def get_categoria(s, cat_id):
    return s.get(Categoria, cat_id)


def profundidad_categoria(s, cat_id):
    """Cuántos niveles hay por encima (raíz = 1)."""
    nivel = 1
    c = s.get(Categoria, cat_id)
    while c and c.parent_id is not None:
        nivel += 1
        c = s.get(Categoria, c.parent_id)
        if nivel > 20:  # seguro anti-bucle
            break
    return nivel


def ruta_categoria(s, cat_id):
    """Lista de categorías desde la raíz hasta cat_id (para el breadcrumb)."""
    cadena = []
    c = s.get(Categoria, cat_id)
    while c is not None:
        cadena.append(c)
        c = s.get(Categoria, c.parent_id) if c.parent_id else None
        if len(cadena) > 20:
            break
    return list(reversed(cadena))


def crear_categoria(s, nombre, emoji="📦", descripcion=None, orden=0, parent_id=None):
    c = Categoria(nombre=nombre, emoji=emoji, descripcion=descripcion,
                  orden=orden, parent_id=parent_id)
    s.add(c)
    s.commit()
    return c


def actualizar_categoria(s, cat_id, **campos):
    c = s.get(Categoria, cat_id)
    if not c:
        return None
    for k, v in campos.items():
        if hasattr(c, k):
            setattr(c, k, v)
    s.commit()
    return c


def eliminar_categoria(s, cat_id):
    """Soft-delete si tiene productos o subcategorías; hard-delete si está vacía."""
    c = s.get(Categoria, cat_id)
    if not c:
        return False
    tiene_productos = s.scalar(
        select(func.count()).select_from(Producto)
        .where(Producto.categoria_id == cat_id)
    )
    tiene_hijas = s.scalar(
        select(func.count()).select_from(Categoria)
        .where(Categoria.parent_id == cat_id)
    )
    if tiene_productos or tiene_hijas:
        c.activa = False
        s.commit()
        return "soft"
    s.delete(c)
    s.commit()
    return "hard"


def categoria_tiene_contenido(s, cat_id, solo_activas=True):
    """True si la categoría tiene subcategorías o productos visibles."""
    subs = listar_subcategorias(s, cat_id, solo_activas)
    if subs:
        return True
    prods = listar_productos(s, cat_id, solo_activas)
    return bool(prods)


# ---------- PRODUCTOS ----------

def listar_productos(s, categoria_id, solo_activos=True):
    stmt = select(Producto).where(Producto.categoria_id == categoria_id)
    if solo_activos:
        stmt = stmt.where(Producto.activo.is_(True))
    stmt = stmt.order_by(Producto.orden, Producto.nombre)
    prods = list(s.scalars(stmt))
    if solo_activos:
        # ocultar agotados (stock == 0); None = ilimitado
        prods = [p for p in prods if p.stock is None or p.stock > 0]
    return prods


def get_producto(s, prod_id):
    return s.get(Producto, prod_id)


def crear_producto(s, categoria_id, nombre, precio_base=0,
                   tipo_producto="simple", descripcion=None, stock=None,
                   url=None, cantidad_fija=False):
    p = Producto(
        categoria_id=categoria_id, nombre=nombre, precio_base=precio_base,
        tipo_producto=tipo_producto, descripcion=descripcion, stock=stock,
        url=url, cantidad_fija=cantidad_fija,
    )
    s.add(p)
    s.commit()
    return p


def actualizar_producto(s, prod_id, **campos):
    p = s.get(Producto, prod_id)
    if not p:
        return None
    for k, v in campos.items():
        if hasattr(p, k):
            setattr(p, k, v)
    s.commit()
    return p


def eliminar_producto(s, prod_id):
    """
    Elimina un producto del catálogo.

    - Si NUNCA tuvo pedidos: hard-delete (se borra la fila y sus hijos).
    - Si YA tuvo pedidos (aunque sea uno en el carrito o vendido): soft-delete.
      La fila queda oculta (activo=False) pero NO se borra, para que el historial
      de ventas siga íntegro (un "Pedido #5: Libro X" no puede apuntar a la nada).
      El cliente deja de verlo, y si lo tenía en el carro e intenta comprarlo, el
      checkout le avisa que ya no está disponible.

    Nunca falla ni obliga a resetear datos: siempre desaparece del catálogo.
    """
    p = s.get(Producto, prod_id)
    if not p:
        return False
    tiene_pedidos = s.scalar(
        select(func.count()).select_from(PedidoItem)
        .where(PedidoItem.producto_id == prod_id)
    )
    if tiene_pedidos:
        p.activo = False
        s.commit()
        return "soft"
    # sin historial: se puede borrar de verdad. Limpiar hijos antes de la fila.
    for e in s.scalars(select(EtiquetaProducto)
                       .where(EtiquetaProducto.producto_id == prod_id)):
        s.delete(e)
    for a in s.scalars(select(ArchivoDigital)
                       .where(ArchivoDigital.producto_id == prod_id)):
        s.delete(a)
    for v in s.scalars(select(Variante)
                       .where(Variante.producto_id == prod_id)):
        s.delete(v)
    s.delete(p)
    s.commit()
    return "hard"


def producto_disponible(s, prod_id):
    """
    True si el producto existe, está activo y (si maneja stock) tiene unidades.
    Se usa en el carrito/checkout para no dejar comprar algo que el dueño ocultó
    o que se agotó desde que el cliente lo agregó al carro."""
    p = s.get(Producto, prod_id)
    if not p or not p.activo:
        return False
    if p.stock is not None and p.stock <= 0:
        return False
    return True


# ---------- PRODUCTO DIGITAL (entrega automática) ----------

def marcar_producto_digital(s, prod_id, entrega_tipo, archivo_file_id=None,
                            archivo_nombre=None, contenido_texto=None,
                            archivo_tipo=None):
    """
    Convierte un producto en digital. entrega_tipo: 'archivo' o 'texto'.
    - 'archivo': guarda el file_id de Telegram (+ nombre y tipo del archivo).
      archivo_tipo: 'documento'|'foto'|'video'|'audio' (para reenviar bien).
    - 'texto': guarda el contenido (código, link, clave de licencia...).
    Conserva el flag es_gratis si ya estaba puesto.
    """
    p = s.get(Producto, prod_id)
    if not p:
        return None
    p.tipo_producto = "digital"
    p.entrega_tipo = entrega_tipo
    if entrega_tipo == "archivo":
        p.archivo_file_id = archivo_file_id
        p.archivo_nombre = archivo_nombre
        p.archivo_tipo = archivo_tipo
        p.contenido_texto = None
        # v65 — si el negocio pidió "proteger por defecto", nace protegido.
        if proteccion_por_defecto(s):
            p.proteger_descarga = True
    elif entrega_tipo == "texto":
        p.contenido_texto = contenido_texto
        p.archivo_file_id = None
        p.archivo_nombre = None
        p.archivo_tipo = None
    s.commit()
    return p


def marcar_gratis(s, prod_id, gratis=True):
    """Marca (o desmarca) un producto digital como de entrega gratuita."""
    p = s.get(Producto, prod_id)
    if not p:
        return None
    p.es_gratis = bool(gratis)
    s.commit()
    return p


def toggle_proteger_producto(s, prod_id):
    """
    Alterna la protección de descarga del archivo único de un producto.
    Con protección ON, el archivo se entrega con protect_content: Telegram
    bloquea que el cliente lo reenvíe o lo guarde. Devuelve el nuevo estado.
    """
    p = s.get(Producto, prod_id)
    if not p:
        return None
    p.proteger_descarga = not bool(p.proteger_descarga)
    s.commit()
    return p.proteger_descarga


def toggle_marca_agua(s, prod_id):
    """
    Enciende/apaga la marca de agua por comprador de un producto (v60).
    Con esto ON, cada comprador recibe las IMÁGENES con su código estampado:
    si el material se filtra, el código dice quién lo compró.
    Devuelve el nuevo estado.
    """
    p = s.get(Producto, prod_id)
    if not p:
        return None
    p.marca_agua = not bool(p.marca_agua)
    s.commit()
    return p.marca_agua


INTENSIDADES_MARCA = ("discreta", "media", "fuerte")


# ---------- PROTECCIÓN (v65) ----------
#
# LÍMITES REALES de protect_content, que es lo ÚNICO que da Telegram:
#   SÍ bloquea: reenviar, guardar, descargar. Y en Android oficial, la captura.
#   NO bloquea: captura en iPhone (Telegram no puede), Telegram Web/Desktop,
#               clientes no oficiales que ignoran el flag, ni la cámara de otro
#               celular apuntando a la pantalla.
# O sea: sube el costo de filtrar, no lo impide. Lo que SÍ identifica al que
# filtra es la marca de agua (v63), porque sobrevive al pantallazo.
# Esto va escrito en la guía del dueño y se acepta UNA vez al activarlo.

def proteccion_por_defecto(s):
    """¿Todo lo que se suba nace protegido? (config del negocio)"""
    return get_config(s, "proteger_por_defecto", "0") == "1"


def set_proteccion_por_defecto(s, valor):
    set_config(s, "proteger_por_defecto", "1" if valor else "0")
    return bool(valor)


def proteger_todo_producto(s, prod_id, valor=True):
    """
    v65 — EL BOTÓN MAESTRO: protege (o desprotege) el producto Y todos los
    archivos de su pack de una sola vez.

    Antes solo se podía proteger un producto de entrega 'archivo' único, y los
    packs había que candadearlos archivo por archivo. Con un pack de 30 fotos
    eso era inviable: en la práctica quedaban desprotegidas.

    Devuelve cuántos archivos quedaron afectados (producto + archivos del pack).
    """
    p = s.get(Producto, prod_id)
    if not p:
        return None
    val = bool(valor)
    p.proteger_descarga = val
    n = 1
    for a in s.query(ArchivoDigital).filter(ArchivoDigital.producto_id == prod_id).all():
        a.proteger_descarga = val
        n += 1
    s.commit()
    return n


def producto_todo_protegido(s, prod_id):
    """True si el producto y TODOS los archivos de su pack están protegidos."""
    p = s.get(Producto, prod_id)
    if not p:
        return False
    if not p.proteger_descarga:
        return False
    faltan = s.query(ArchivoDigital).filter(
        ArchivoDigital.producto_id == prod_id,
        ArchivoDigital.proteger_descarga.is_(False)).count()
    return faltan == 0


# ---------- TEASER (v65) ----------

TEASER_TEXTO_DEFAULT = "🔓 ¿Lo quieres completo? Pincha aquí 👇"


def set_teaser(s, prod_id, file_id=None, tipo=None, segundos=None, texto=None):
    """
    v65 — la muestra GRATIS y el gancho que la sigue.

    El bot NO corta el video: el dueño sube el corte ya hecho (los 35s de los
    5 min). El bot lo entrega gratis y, N segundos DESPUÉS DE ENVIARLO, manda
    el gancho con el botón de compra.

    OJO con `segundos`: el reloj arranca cuando el bot ENVÍA, no cuando el
    cliente REPRODUCE. Telegram no avisa "va por el segundo 34" — ese evento no
    existe en la API. Si el cliente deja el video sin abrir, el gancho igual le
    llega. Con segundos=0 no se manda gancho diferido (solo el botón fijo).
    """
    p = s.get(Producto, prod_id)
    if not p:
        return None
    if file_id is not None:
        p.teaser_file_id = file_id or None
        p.teaser_tipo = tipo
    if segundos is not None:
        p.teaser_segundos = max(0, min(int(segundos), 600))   # techo: 10 min
    if texto is not None:
        p.teaser_texto = (texto or "").strip() or None
    s.commit()
    return p


def quitar_teaser(s, prod_id):
    p = s.get(Producto, prod_id)
    if not p:
        return None
    p.teaser_file_id = None
    p.teaser_tipo = None
    p.teaser_segundos = 0
    p.teaser_texto = None
    s.commit()
    return p


def texto_teaser(p):
    return (getattr(p, "teaser_texto", None) or "").strip() or TEASER_TEXTO_DEFAULT


def intensidad_marca(p):
    """Lee la intensidad de un producto, cayendo a 'media' si viene rara o vacía
    (productos creados antes de la v63 tienen la columna en NULL)."""
    v = (getattr(p, "marca_agua_intensidad", None) or "").strip().lower()
    return v if v in INTENSIDADES_MARCA else "media"


def ciclar_intensidad_marca(s, prod_id):
    """
    v63 — rota discreta -> media -> fuerte -> discreta.

    La v60 estampaba con un ajuste único tan agresivo que tapaba la foto (letra
    enorme + borde negro más opaco que el propio texto). Ahora el dueño elige
    cuánto se nota. Devuelve la intensidad nueva, o None si el producto no está.
    """
    p = s.get(Producto, prod_id)
    if not p:
        return None
    actual = intensidad_marca(p)
    i = INTENSIDADES_MARCA.index(actual)
    p.marca_agua_intensidad = INTENSIDADES_MARCA[(i + 1) % len(INTENSIDADES_MARCA)]
    s.commit()
    return p.marca_agua_intensidad


def toggle_proteger_archivo(s, archivo_id):
    """Alterna la protección de descarga de un archivo de pack. Devuelve el nuevo estado."""
    a = s.get(ArchivoDigital, archivo_id)
    if not a:
        return None
    a.proteger_descarga = not bool(a.proteger_descarga)
    s.commit()
    return a.proteger_descarga


def producto_entregable(p, s=None):
    """
    ¿Este producto está listo para entregarse solo? True si es digital y tiene
    contenido: un archivo suelto, un texto, o al menos un archivo de pack.
    Si se pasa la sesión s, también considera los archivos de pack.
    """
    if not p or p.tipo_producto != "digital":
        return False
    if p.archivo_file_id:
        return True
    if p.contenido_texto:
        return True
    if s is not None:
        if contar_archivos_pack(s, p.id) > 0:
            return True
    return False


def datos_entrega(p, s=None):
    """
    Devuelve qué mandarle al cliente al aprobar el pago:
      {'tipo': 'pack', 'archivos': [...], 'texto': str|None, 'nombre': ...}
    o None si el producto no es entregable. Un pack puede traer archivos y/o
    texto juntos. Requiere la sesión s para leer los archivos del pack.
    """
    if not p or p.tipo_producto != "digital":
        return None

    # v60 — la marca de agua se define A NIVEL DE PRODUCTO (no por archivo):
    # si está encendida, TODAS las imágenes de ese pack se estampan.
    marcar = bool(getattr(p, "marca_agua", False))
    # v63 — la intensidad viaja junto con el flag: sin esto, el estampador no se
    # entera de qué eligió el dueño y siempre usaría el default.
    intens = intensidad_marca(p)

    archivos = []
    if s is not None:
        for a in listar_archivos_pack(s, p.id):
            archivos.append({"file_id": a.file_id, "archivo_tipo": a.tipo,
                             "nombre": a.nombre or "archivo",
                             "proteger": bool(a.proteger_descarga),
                             "marca_agua": marcar,
                             "marca_agua_intensidad": intens})
    # archivo suelto (compat con productos de 1 solo archivo)
    if p.archivo_file_id and not archivos:
        archivos.append({"file_id": p.archivo_file_id,
                         "archivo_tipo": p.archivo_tipo or "documento",
                         "nombre": p.archivo_nombre or "archivo",
                         "proteger": bool(p.proteger_descarga),
                         "marca_agua": marcar,
                         "marca_agua_intensidad": intens})

    texto = p.contenido_texto or None
    if not archivos and not texto:
        return None
    # v66 — LA DESCRIPCIÓN NUNCA VIAJABA. El caption de entrega era solo el
    # nombre del producto, así que el dueño escribía una descripción y el cliente
    # NO LA VEÍA JAMÁS: no es que se perdiera, es que nunca se enviaba.
    return {"tipo": "pack", "archivos": archivos, "texto": texto,
            "nombre": p.nombre,
            "descripcion": (p.descripcion or "").strip() or None}


# ---------- ETIQUETAS (para recomendación por IA) ----------

def agregar_etiqueta(s, producto_id, etiqueta):
    """Agrega una etiqueta libre a un producto (normalizada, sin duplicar)."""
    et = (etiqueta or "").strip().lower()
    if not et:
        return None
    ya = s.scalar(
        select(EtiquetaProducto).where(
            EtiquetaProducto.producto_id == producto_id,
            EtiquetaProducto.etiqueta == et))
    if ya:
        return ya
    e = EtiquetaProducto(producto_id=producto_id, etiqueta=et)
    s.add(e)
    s.commit()
    return e


def listar_etiquetas(s, producto_id):
    """Etiquetas (texto) de un producto."""
    stmt = (select(EtiquetaProducto)
            .where(EtiquetaProducto.producto_id == producto_id)
            .order_by(EtiquetaProducto.etiqueta))
    return [e.etiqueta for e in s.scalars(stmt)]


def quitar_etiqueta(s, producto_id, etiqueta):
    et = (etiqueta or "").strip().lower()
    e = s.scalar(
        select(EtiquetaProducto).where(
            EtiquetaProducto.producto_id == producto_id,
            EtiquetaProducto.etiqueta == et))
    if e:
        s.delete(e)
        s.commit()
        return True
    return False


# ---------- ARCHIVOS DE UN PACK DIGITAL ----------

def agregar_archivo_pack(s, producto_id, file_id, tipo, nombre=None):
    """
    Agrega un archivo al pack de un producto digital. El producto queda marcado
    como digital tipo 'archivo' (aunque tenga varios) para que sea entregable.

    v65 — si el negocio tiene "proteger por defecto" activado, el archivo NACE
    protegido. Antes cada archivo nacía desprotegido y había que candadearlo a
    mano uno por uno: con un pack de 30 fotos, en la práctica quedaban abiertas.
    """
    p = s.get(Producto, producto_id)
    if not p:
        return None
    # cuántos ya hay, para el orden
    n = s.scalar(select(func.count()).select_from(ArchivoDigital)
                 .where(ArchivoDigital.producto_id == producto_id)) or 0
    a = ArchivoDigital(producto_id=producto_id, file_id=file_id, tipo=tipo,
                       nombre=nombre, orden=n,
                       proteger_descarga=proteccion_por_defecto(s))
    s.add(a)
    # asegurar que el producto es digital y entregable por archivo
    p.tipo_producto = "digital"
    if p.entrega_tipo not in ("archivo", "texto"):
        p.entrega_tipo = "archivo"
    s.commit()
    return a


def listar_archivos_pack(s, producto_id):
    """Archivos del pack, en orden. Lista de objetos ArchivoDigital."""
    stmt = (select(ArchivoDigital)
            .where(ArchivoDigital.producto_id == producto_id)
            .order_by(ArchivoDigital.orden, ArchivoDigital.id))
    return list(s.scalars(stmt))


def contar_archivos_pack(s, producto_id):
    return s.scalar(select(func.count()).select_from(ArchivoDigital)
                    .where(ArchivoDigital.producto_id == producto_id)) or 0


def quitar_archivo_pack(s, archivo_id):
    a = s.get(ArchivoDigital, archivo_id)
    if a:
        s.delete(a)
        s.commit()
        return True
    return False


def productos_digitales_con_etiquetas(s):
    """
    Lista de productos digitales entregables con sus etiquetas, para que la IA
    recomiende desde el catálogo real (no inventado). Devuelve lista de dicts.
    """
    stmt = (select(Producto)
            .where(Producto.tipo_producto == "digital",
                   Producto.activo.is_(True))
            .order_by(Producto.orden, Producto.nombre))
    out = []
    for p in s.scalars(stmt):
        if not producto_entregable(p, s):
            continue  # no ofrecer lo que no se puede entregar
        out.append({
            "id": p.id,
            "nombre": p.nombre,
            "descripcion": p.descripcion or "",
            "precio": p.precio_base,
            "etiquetas": listar_etiquetas(s, p.id),
        })
    return out


# ---------- VARIANTES ----------

def listar_variantes(s, producto_id, solo_activas=True):
    stmt = select(Variante).where(Variante.producto_id == producto_id)
    if solo_activas:
        stmt = stmt.where(Variante.activa.is_(True))
    stmt = stmt.order_by(Variante.orden, Variante.id)
    return list(s.scalars(stmt))


def get_variante(s, var_id):
    return s.get(Variante, var_id)


def crear_variante(s, producto_id, nombre, valor, precio_adicional=0, orden=0):
    v = Variante(producto_id=producto_id, nombre=nombre, valor=valor,
                 precio_adicional=precio_adicional, orden=orden)
    s.add(v)
    s.commit()
    return v


def actualizar_variante(s, var_id, **campos):
    v = s.get(Variante, var_id)
    if not v:
        return None
    for k, val in campos.items():
        if hasattr(v, k):
            setattr(v, k, val)
    s.commit()
    return v


def eliminar_variante(s, var_id):
    v = s.get(Variante, var_id)
    if not v:
        return False
    s.delete(v)
    s.commit()
    return True


# ---------- PEDIDOS ----------

def crear_pedido(s, user_id, items, precio_total, datos_cliente,
                 comprobante_file_id=None):
    """
    items: lista de dicts con producto_id, nombre, cantidad,
           variantes_seleccionadas, precio_unitario, subtotal
    """
    p = Pedido(
        user_id=user_id,
        estado="pendiente_pago",
        items_json=items,
        precio_total=precio_total,
        datos_cliente=datos_cliente,
        comprobante_file_id=comprobante_file_id,
    )
    s.add(p)
    s.flush()  # obtener p.id antes de crear items

    for it in items:
        s.add(PedidoItem(
            pedido_id=p.id,
            producto_id=it.get("producto_id"),
            nombre_producto=it.get("nombre", ""),
            cantidad=it.get("cantidad", 1),
            variantes_seleccionadas=it.get("variantes_seleccionadas") or {},
            precio_unitario=it.get("precio_unitario", 0),
            subtotal=it.get("subtotal", 0),
        ))
        # descontar stock (None = ilimitado; no baja de 0)
        prod = s.get(Producto, it.get("producto_id")) if it.get("producto_id") else None
        if prod is not None and prod.stock is not None:
            prod.stock = max(0, prod.stock - it.get("cantidad", 1))
    s.commit()
    return p


def get_pedido(s, pedido_id):
    return s.get(Pedido, pedido_id)


def listar_pedidos_por_estado(s, estado=None):
    stmt = select(Pedido)
    if estado:
        stmt = stmt.where(Pedido.estado == estado)
    stmt = stmt.order_by(Pedido.created_at.desc())
    return list(s.scalars(stmt))


def pedidos_de_usuario(s, user_id):
    stmt = (select(Pedido).where(Pedido.user_id == user_id)
            .order_by(Pedido.created_at.desc()))
    return list(s.scalars(stmt))


def cambiar_estado_pedido(s, pedido_id, nuevo_estado, motivo_rechazo=None):
    p = s.get(Pedido, pedido_id)
    if not p:
        return None
    p.estado = nuevo_estado
    if nuevo_estado == "pago_recibido":
        p.fecha_pago_confirmado = _now()
    if motivo_rechazo is not None:
        p.motivo_rechazo = motivo_rechazo
    s.commit()
    return p


# ---------- CONFIG ----------

def get_config(s, clave, default=None):
    c = s.get(Config, clave)
    if not c:
        return default
    valor = c.valor
    # las claves secretas se guardan cifradas: se descifran al leer. Si el
    # descifrado falla (clave maestra ausente o cambiada), cifrado.descifrar
    # devuelve None, que el resto del código trata como "sin secreto" (modo demo).
    if clave in CLAVES_SECRETAS and valor:
        valor = cifrado.descifrar(valor)
    return valor if valor is not None else default


def set_config(s, clave, valor):
    # las claves secretas se cifran ANTES de tocar la BD (si hay clave maestra;
    # si no, cifrado.cifrar devuelve el texto tal cual). El valor en disco queda
    # como "enc:v1:…"; nadie que copie el .db lo puede leer sin la clave del .env.
    if clave in CLAVES_SECRETAS and valor:
        valor = cifrado.cifrar(valor)
    c = s.get(Config, clave)
    if c:
        c.valor = valor
    else:
        c = Config(clave=clave, valor=valor)
        s.add(c)
    s.commit()
    return c


# ---------- ESTADISTICAS ----------

def estadisticas(s):
    total_usuarios = s.scalar(select(func.count()).select_from(Usuario))
    por_estado = dict(
        s.execute(
            select(Pedido.estado, func.count()).group_by(Pedido.estado)
        ).all()
    )
    total_pedidos = s.scalar(select(func.count()).select_from(Pedido)) or 0
    # clientes únicos que han hecho al menos un pedido
    clientes_con_pedido = s.scalar(
        select(func.count(func.distinct(Pedido.user_id)))
    ) or 0
    ingresos = s.scalar(
        select(func.coalesce(func.sum(Pedido.precio_total), 0))
        .where(Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]))
    )
    mas_vendidos = s.execute(
        select(PedidoItem.nombre_producto, func.sum(PedidoItem.cantidad).label("q"))
        .group_by(PedidoItem.nombre_producto)
        .order_by(func.sum(PedidoItem.cantidad).desc())
        .limit(5)
    ).all()
    return {
        "total_usuarios": max(total_usuarios or 0, clientes_con_pedido),
        "total_pedidos": total_pedidos,
        "por_estado": por_estado,
        "ingresos": ingresos,
        "mas_vendidos": mas_vendidos,
        "subs_activas": _contar_subs_activas(s),
        "subs_pendientes": s.scalar(
            select(func.count()).select_from(SuscripcionUsuario)
            .where(SuscripcionUsuario.estado == "pendiente_pago")) or 0,
        "codigos_generados": s.scalar(
            select(func.count()).select_from(CodigoSesionIA)) or 0,
        "codigos_usados": s.scalar(
            select(func.count()).select_from(CodigoSesionIA)
            .where(CodigoSesionIA.usado.is_(True))) or 0,
    }


def _contar_subs_activas(s):
    """Suscripciones activas y no vencidas."""
    ahora = _now()
    subs = s.scalars(
        select(SuscripcionUsuario).where(SuscripcionUsuario.estado == "activa")
    ).all()
    n = 0
    for sub in subs:
        v = _aware(sub.fecha_vencimiento)
        if v is None or v > ahora:
            n += 1
    return n


def listar_clientes(s, limite=20):
    """
    Lista clientes con resumen: nº de pedidos y total gastado. Ordenados por
    total gastado (los mejores clientes primero). No incluye al admin (user_id
    grande sintético de códigos generados a mano).
    """
    filas = s.execute(
        select(
            Pedido.user_id,
            func.count(func.distinct(Pedido.id)).label("n_pedidos"),
            func.coalesce(func.sum(Pedido.precio_total), 0).label("total"),
        )
        .where(Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]))
        .group_by(Pedido.user_id)
        .order_by(func.coalesce(func.sum(Pedido.precio_total), 0).desc())
        .limit(limite)
    ).all()
    resultado = []
    for user_id, n_pedidos, total in filas:
        u = s.scalar(select(Usuario).where(Usuario.id == user_id))
        resultado.append({
            "user_id": user_id,
            "nombre": (u.nombre if u else None) or "(sin nombre)",
            "username": u.username if u else None,
            "n_pedidos": n_pedidos,
            "total": total,
        })
    return resultado


def listar_todos_los_usuarios(s, limite=20, offset=0, excluir_id=None):
    """
    Lista TODOS los que interactuaron con el bot (no solo compradores), del más
    reciente al más antiguo. A diferencia de listar_clientes (que filtra por
    pedido pagado), aquí entra todo el que hizo /start: la tabla `usuarios` se
    llena en el primer contacto.

    Devuelve (items, total):
      - items: la página pedida. Cada uno: {user_id, nombre, username,
        created_at, compro} (compro=True si tiene al menos un pedido pagado).
      - total: cuántos hay en total (para paginar).

    excluir_id: normalmente el admin, para que el dueño no se liste a sí mismo.
    """
    cond = []
    if excluir_id is not None:
        cond.append(Usuario.id != excluir_id)
    total = s.scalar(
        select(func.count()).select_from(Usuario).where(*cond)) or 0
    filas = list(s.scalars(
        select(Usuario).where(*cond)
        .order_by(Usuario.created_at.desc(), Usuario.id.desc())
        .limit(limite).offset(offset)))
    # set de compradores (pago confirmado) en UNA query, para marcar cada fila
    compradores = set(s.scalars(
        select(func.distinct(Pedido.user_id))
        .where(Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]))
    ).all())
    items = [{
        "user_id": u.id,
        "nombre": u.nombre or "(sin nombre)",
        "username": u.username,
        "created_at": u.created_at,
        "compro": u.id in compradores,
    } for u in filas]
    return items, total


def buscar_usuarios(s, query, limite=20, offset=0, excluir_id=None):
    """
    Busca usuarios por nombre/apellido, @usuario o UID. Devuelve (items, total)
    con el MISMO formato que listar_todos_los_usuarios (para reusar el render).

    Coincidencia (sin distinguir mayúsculas):
      - nombre: por PALABRA que empiece con la query (así 'alv' encuentra
        'Alvaro' y 'Juan Alvarez', pero no 'Salvador'). Cubre nombre y apellido
        porque el nombre de Telegram guarda ambos en el mismo campo.
      - @usuario: que empiece con la query.
      - UID: que empiece con los dígitos de la query.
    """
    q = (query or "").strip().lower()
    if not q:
        return listar_todos_los_usuarios(s, limite, offset, excluir_id)
    like_ini = f"{q}%"          # empieza con q
    like_palabra = f"% {q}%"    # una palabra posterior empieza con q
    cond_busqueda = or_(
        func.lower(Usuario.nombre).like(like_ini),
        func.lower(Usuario.nombre).like(like_palabra),
        func.lower(Usuario.username).like(like_ini),
        cast(Usuario.id, String).like(like_ini),
    )
    cond = [cond_busqueda]
    if excluir_id is not None:
        cond.append(Usuario.id != excluir_id)
    total = s.scalar(
        select(func.count()).select_from(Usuario).where(*cond)) or 0
    filas = list(s.scalars(
        select(Usuario).where(*cond)
        .order_by(Usuario.created_at.desc(), Usuario.id.desc())
        .limit(limite).offset(offset)))
    compradores = set(s.scalars(
        select(func.distinct(Pedido.user_id))
        .where(Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]))
    ).all())
    items = [{
        "user_id": u.id,
        "nombre": u.nombre or "(sin nombre)",
        "username": u.username,
        "created_at": u.created_at,
        "compro": u.id in compradores,
    } for u in filas]
    return items, total


# ---------- VISTAS DE CONTENIDO (qué miró cada cliente) ----------
#
# v88 — Se registra cuando un cliente ABRE la ficha de un producto (cb_producto).
# El dueño ve, por persona: cuántos videos/fotos/PDFs/packs miró, y sus nombres.
# Empieza a contar desde que existe la tabla: no hay historial retroactivo.

# Cómo se muestra cada tipo: (emoji, singular, plural). "documento" se ve "PDF".
TIPO_CONTENIDO_LABEL = {
    "video":     ("🎥", "video", "videos"),
    "foto":      ("📷", "foto", "fotos"),
    "documento": ("📄", "PDF", "PDFs"),
    "audio":     ("🎧", "audio", "audios"),
    "pack":      ("📦", "pack", "packs"),
    "otro":      ("🔹", "producto", "productos"),
}
# Orden en que se muestran los botones de tipo en la ficha.
ORDEN_TIPOS_CONTENIDO = ["video", "foto", "documento", "audio", "pack", "otro"]


def _clasificar_tipo_producto(s, producto):
    """
    Devuelve el 'tipo de contenido' de un producto para la vista de vistas:
    video|foto|documento|audio si TODOS sus archivos son de un mismo tipo;
    'pack' si mezcla tipos; 'otro' si no tiene archivos (físico, enlace, propina).
    """
    tipos = {t for t in s.scalars(
        select(ArchivoDigital.tipo).where(
            ArchivoDigital.producto_id == producto.id)).all() if t}
    if not tipos:
        return "otro"
    if len(tipos) == 1:
        return next(iter(tipos))
    return "pack"


def registrar_vista_producto(s, user_id, producto):
    """
    Anota que `user_id` miró `producto`. Upsert por (usuario, producto): la
    primera vez inserta; las siguientes suben `veces` y refrescan `ultima_vez`.
    No falla si el producto es None.
    """
    if producto is None:
        return None
    tipo = _clasificar_tipo_producto(s, producto)
    get_or_create_usuario(s, user_id)   # asegura la FK a usuarios
    fila = s.scalar(select(VistaProducto).where(
        VistaProducto.user_id == user_id,
        VistaProducto.producto_id == producto.id))
    if fila is None:
        fila = VistaProducto(
            user_id=user_id, producto_id=producto.id, tipo=tipo,
            nombre_producto=producto.nombre, veces=1)
        s.add(fila)
    else:
        fila.veces = (fila.veces or 0) + 1
        fila.ultima_vez = _now()
        fila.tipo = tipo                       # por si cambió su composición
        fila.nombre_producto = producto.nombre  # y por si lo renombraron
    s.commit()
    return fila


def resumen_vistas_usuario(s, user_id):
    """
    {tipo: n} con cuántos productos DISTINTOS de cada tipo miró el usuario.
    (Una fila por producto, así que contar filas = productos distintos.)
    """
    filas = s.execute(
        select(VistaProducto.tipo, func.count())
        .where(VistaProducto.user_id == user_id)
        .group_by(VistaProducto.tipo)).all()
    return {tipo: n for tipo, n in filas}


def vistas_usuario_por_tipo(s, user_id, tipo, limite=100):
    """
    Nombres de los productos de un tipo que miró el usuario, del más reciente al
    más antiguo. Cada uno: {nombre, veces, ultima_vez}.
    """
    filas = s.scalars(
        select(VistaProducto)
        .where(VistaProducto.user_id == user_id, VistaProducto.tipo == tipo)
        .order_by(VistaProducto.ultima_vez.desc(), VistaProducto.id.desc())
        .limit(limite)).all()
    return [{"nombre": v.nombre_producto or "(sin nombre)",
             "veces": v.veces or 1, "ultima_vez": v.ultima_vez} for v in filas]


def ficha_cliente(s, user_id):
    """Detalle de un cliente: sus pedidos y suscripciones."""
    u = s.scalar(select(Usuario).where(Usuario.id == user_id))
    pedidos = s.scalars(
        select(Pedido).where(Pedido.user_id == user_id)
        .order_by(Pedido.created_at.desc()).limit(10)
    ).all()
    subs = s.scalars(
        select(SuscripcionUsuario).where(SuscripcionUsuario.user_id == user_id)
        .order_by(SuscripcionUsuario.created_at.desc()).limit(10)
    ).all()
    return {"usuario": u, "pedidos": pedidos, "suscripciones": subs}


def historial_suscripciones(s, limite=15):
    """
    Historial de suscripciones ya resueltas (activadas o rechazadas), lo más
    reciente primero. Para llevar orden y resolver disputas.
    """
    subs = s.scalars(
        select(SuscripcionUsuario)
        .where(SuscripcionUsuario.estado.in_(
            ["activa", "rechazada", "vencida", "renovada"]))
        .order_by(SuscripcionUsuario.updated_at.desc())
        .limit(limite)
    ).all()
    return list(subs)


# ==================== BOTONES DE LA BARRA ====================

def listar_botones(s, solo_activos=True):
    stmt = select(Boton)
    if solo_activos:
        stmt = stmt.where(Boton.activo.is_(True))
    stmt = stmt.order_by(Boton.orden, Boton.id)
    return list(s.scalars(stmt))


def get_boton(s, boton_id):
    return s.get(Boton, boton_id)


def mover_boton(s, boton_id, direccion):
    """
    Intercambia el 'orden' de este botón con su vecino en la dirección dada.
    direccion: "subir" (aparece antes) o "bajar" (aparece después).
    Normaliza primero los órdenes para que siempre haya con qué intercambiar.
    """
    todos = list(s.scalars(select(Boton).order_by(Boton.orden, Boton.id)))
    # normalizar: 0,1,2,3... según el orden actual
    for i, b in enumerate(todos):
        b.orden = i
    s.flush()
    idx = next((i for i, b in enumerate(todos) if b.id == boton_id), None)
    if idx is None:
        s.commit()
        return None
    if direccion == "subir" and idx > 0:
        vecino = idx - 1
    elif direccion == "bajar" and idx < len(todos) - 1:
        vecino = idx + 1
    else:
        s.commit()
        return todos[idx]  # ya está en el extremo
    todos[idx].orden, todos[vecino].orden = todos[vecino].orden, todos[idx].orden
    s.commit()
    return todos[idx]


def asegurar_boton_suscripciones(s, texto="⭐ Planes"):
    """
    v75 — Crea el botón de "planes" si el negocio no tiene ninguno con esa
    acción. Se llama al crear un plan.

    Reportado por Álvaro: "creé una suscripción llamada plan mensual, pero con
    /start no aparece". Y tenía razón: /start solo pinta los BOTONES que el
    dueño configuró a mano, y crear un plan no creaba ninguno. El plan existía
    y era invisible — el cliente no tenía cómo llegar a él. Una tienda que no
    muestra lo que vende no sirve de nada, así que ahora el botón se crea solo.

    Devuelve el Boton (el nuevo o el que ya estaba). Idempotente.
    """
    ya = s.query(Boton).filter(Boton.accion == "suscripciones").first()
    if ya:
        return ya
    ultimo = s.query(Boton).order_by(Boton.orden.desc()).first()
    orden = (ultimo.orden + 1) if ultimo and ultimo.orden is not None else 0
    return crear_boton(s, texto, accion="suscripciones", orden=orden)


def crear_boton(s, texto, accion="abrir_menu", categoria_id=None, orden=0):
    b = Boton(texto=texto, accion=accion, categoria_id=categoria_id, orden=orden)
    s.add(b)
    s.commit()
    return b


def actualizar_boton(s, boton_id, **campos):
    b = s.get(Boton, boton_id)
    if not b:
        return None
    for k, v in campos.items():
        if hasattr(b, k):
            setattr(b, k, v)
    s.commit()
    return b


def eliminar_boton(s, boton_id):
    b = s.get(Boton, boton_id)
    if not b:
        return False
    s.delete(b)
    s.commit()
    return True


# ==================== PLANES DE SUSCRIPCIÓN ====================

def listar_planes(s, solo_activos=True):
    stmt = select(PlanSuscripcion)
    if solo_activos:
        stmt = stmt.where(PlanSuscripcion.activo.is_(True))
    stmt = stmt.order_by(PlanSuscripcion.orden, PlanSuscripcion.id)
    return list(s.scalars(stmt))


def get_plan(s, plan_id):
    return s.get(PlanSuscripcion, plan_id)


def crear_plan(s, nombre, precio=0, dias_duracion=30, descripcion=None,
               descuento_porcentaje=0, items_gratis_por_ciclo=0, orden=0,
               horas_duracion=0, minutos_duracion=0,
               chat_ia=False, ia_prompt=None, ia_modelo=None):
    p = PlanSuscripcion(
        nombre=nombre, precio=precio, dias_duracion=dias_duracion,
        horas_duracion=horas_duracion, minutos_duracion=minutos_duracion,
        descripcion=descripcion, descuento_porcentaje=descuento_porcentaje,
        items_gratis_por_ciclo=items_gratis_por_ciclo, orden=orden,
        chat_ia=chat_ia, ia_prompt=ia_prompt, ia_modelo=ia_modelo)
    s.add(p)
    s.commit()
    return p


def actualizar_plan(s, plan_id, **campos):
    p = s.get(PlanSuscripcion, plan_id)
    if not p:
        return None
    for k, v in campos.items():
        if hasattr(p, k):
            setattr(p, k, v)
    s.commit()
    return p


def agregar_a_prompt_plan(s, plan_id, texto, campo):
    """
    Anexa UNA instrucción (una línea) al prompt de un plan, para el modo
    entrenamiento: el dueño chatea con la IA y la va corrigiendo en vivo, y
    cada corrección se guarda al toque.

    campo: "ia_prompt" (personalidad/positivo) o "ia_negative_prompt"
    (prohibiciones/negativo). La línea se agrega como viñeta al FINAL (lo más
    reciente pesa más para el modelo) y el total se acota a 4000 caracteres.
    Anexar al positivo activa el chat IA del plan (igual que editar el prompt).

    Devuelve el texto NUEVO completo del campo, o None si el plan no existe o
    el campo no es válido.
    """
    if campo not in ("ia_prompt", "ia_negative_prompt"):
        return None
    p = s.get(PlanSuscripcion, plan_id)
    if not p:
        return None
    texto = (texto or "").strip()
    actual = (getattr(p, campo, "") or "").strip()
    if not texto:
        return actual  # nada que agregar: devuelve lo que ya había
    nuevo = (actual + "\n- " + texto) if actual else ("- " + texto)
    nuevo = nuevo[:4000]
    setattr(p, campo, nuevo)
    # anexar personalidad implica que el plan tiene chat IA (mismo criterio que
    # editar el prompt desde el panel).
    if campo == "ia_prompt":
        p.chat_ia = True
    s.commit()
    return nuevo


def eliminar_plan(s, plan_id):
    """
    Elimina un plan de suscripción del catálogo.

    - Si NUNCA tuvo suscriptores: hard-delete (se borra la fila).
    - Si YA tuvo suscriptores: soft-delete (activo=False). El plan desaparece
      para nuevos clientes, pero las suscripciones ACTIVAS siguen vigentes hasta
      su vencimiento: nadie pierde lo que pagó. La vigencia depende del estado y
      la fecha de cada suscripción, no de si el plan sigue visible, así que no
      hay que tocar nada más.

    Nunca falla ni obliga a resetear datos.
    """
    p = s.get(PlanSuscripcion, plan_id)
    if not p:
        return False
    tiene = s.scalar(
        select(func.count()).select_from(SuscripcionUsuario)
        .where(SuscripcionUsuario.plan_id == plan_id))
    if tiene:
        p.activo = False
        s.commit()
        return "soft"
    s.delete(p)
    s.commit()
    return "hard"


# ==================== MÉTODOS DE PAGO ====================
# Formas de pago editables desde /admin (transferencia, Mercado Pago, Flow,
# otra). El cliente elige una en el checkout y el bot le muestra sus datos/link.

# Tipos soportados y su etiqueta amigable para el admin/cliente.
TIPOS_METODO_PAGO = {
    "transferencia": "🏦 Transferencia bancaria",
    "mercadopago": "💙 Mercado Pago",
    "flow": "🌊 Flow",
    "otro": "💳 Otro",
}


def listar_metodos_pago(s, solo_activos=False):
    stmt = select(MetodoPago)
    if solo_activos:
        stmt = stmt.where(MetodoPago.activo.is_(True))
    stmt = stmt.order_by(MetodoPago.orden, MetodoPago.id)
    return list(s.scalars(stmt))


def get_metodo_pago(s, metodo_id):
    return s.get(MetodoPago, metodo_id)


def crear_metodo_pago(s, nombre, tipo="otro", datos=None, orden=0):
    if tipo not in TIPOS_METODO_PAGO:
        tipo = "otro"
    m = MetodoPago(nombre=nombre, tipo=tipo, datos=datos, orden=orden)
    s.add(m)
    s.commit()
    return m


def editar_metodo_pago(s, metodo_id, **campos):
    m = s.get(MetodoPago, metodo_id)
    if not m:
        return None
    # 'credenciales' es el access token del comercio (secreto): se cifra en
    # reposo si hay clave maestra en el .env. 'datos' NO se cifra: son las
    # instrucciones/link públicos que el cliente ve para pagar.
    if "credenciales" in campos and campos["credenciales"]:
        campos["credenciales"] = cifrado.cifrar(campos["credenciales"])
    for k, v in campos.items():
        if hasattr(m, k):
            setattr(m, k, v)
    s.commit()
    return m


def leer_credenciales_metodo(m):
    """
    Devuelve las credenciales de un método de pago DESCIFRADAS, listas para usar
    (ej: llamar a la API de Mercado Pago/Flow en la Fase 4). Si están en texto
    plano (BD vieja) las devuelve tal cual; si el descifrado falla, devuelve None.
    """
    if m is None or not m.credenciales:
        return None
    return cifrado.descifrar(m.credenciales)


def toggle_metodo_pago(s, metodo_id):
    """Activa/desactiva un método. Devuelve el nuevo estado (bool) o None."""
    m = s.get(MetodoPago, metodo_id)
    if not m:
        return None
    m.activo = not m.activo
    s.commit()
    return m.activo


def borrar_metodo_pago(s, metodo_id):
    m = s.get(MetodoPago, metodo_id)
    if not m:
        return False
    s.delete(m)
    s.commit()
    return True


# ==================== CANALES / GRUPOS ADMINISTRADOS ====================
# El bot publica en canales/grupos donde es admin. Modo programado (cola con
# hora), IA (genera y publica en ventana horaria) o híbrido (ambos).

TIPOS_CANAL = {
    "difusion": "📢 Difusión (solo publicar)",
    "conversacion": "💬 Conversación (grupo con IA)",
}
MODOS_CANAL = {
    "programado": "🗓️ Programado",
    "ia": "🤖 IA",
    "hibrido": "🔀 Híbrido",
}


def listar_canales(s, solo_activos=False):
    stmt = select(Canal)
    if solo_activos:
        stmt = stmt.where(Canal.activo.is_(True))
    stmt = stmt.order_by(Canal.id)
    return list(s.scalars(stmt))


def get_canal(s, canal_id):
    return s.get(Canal, canal_id)


def get_canal_por_chat_id(s, chat_id):
    """Busca un canal/grupo por su chat_id de Telegram (string). None si no existe."""
    return s.scalars(
        select(Canal).where(Canal.chat_id == str(chat_id)).limit(1)).first()


def crear_canal(s, chat_id, nombre=None, tipo="difusion", modo="programado"):
    if tipo not in TIPOS_CANAL:
        tipo = "difusion"
    if modo not in MODOS_CANAL:
        modo = "programado"
    c = Canal(chat_id=str(chat_id), nombre=nombre, tipo=tipo, modo=modo)
    s.add(c)
    s.commit()
    return c


def editar_canal(s, canal_id, **campos):
    c = s.get(Canal, canal_id)
    if not c:
        return None
    for k, v in campos.items():
        if hasattr(c, k):
            setattr(c, k, v)
    s.commit()
    return c


def toggle_canal(s, canal_id):
    c = s.get(Canal, canal_id)
    if not c:
        return None
    c.activo = not c.activo
    s.commit()
    return c.activo


def borrar_canal(s, canal_id):
    """Borra el canal y toda su cola de mensajes programados."""
    c = s.get(Canal, canal_id)
    if not c:
        return False
    s.query(MensajeProgramado).filter(
        MensajeProgramado.canal_id == canal_id).delete()
    s.delete(c)
    s.commit()
    return True


def canal_ia_en_ventana(canal, ahora=None, offset=0):
    """
    ¿La IA de este canal puede publicar en este momento?

    v84 — `offset` = horas de desfase del negocio (Chile = -4). ANTES esto
    comparaba contra UTC pelado: el dueño ponía "no publiques de 00 a 07" y en
    Chile la IA le posteaba a las 4 de la mañana igual, porque 04:00 en Chile es
    08:00 UTC y caía DENTRO de la ventana permitida. La hora que el dueño
    escribe es la de SU reloj, no la de Greenwich.
    """
    if canal.modo not in ("ia", "hibrido"):
        return False
    ahora = ahora or _now()
    h = (ahora.hour + int(offset or 0)) % 24
    ini, fin = canal.ia_hora_inicio, canal.ia_hora_fin
    if ini == fin:
        return True  # ventana de 24h
    if ini < fin:
        return ini <= h < fin
    return h >= ini or h < fin  # cruza medianoche


# ---- cola de mensajes programados ----

def crear_mensaje_programado(s, canal_id, fecha_hora, contenido=None,
                             media_file_id=None, media_tipo=None):
    dia = fecha_hora.weekday() if fecha_hora else None
    m = MensajeProgramado(
        canal_id=canal_id, contenido=contenido, media_file_id=media_file_id,
        media_tipo=media_tipo, fecha_hora=fecha_hora, dia_semana=dia)
    s.add(m)
    s.commit()
    return m


def listar_mensajes_programados(s, canal_id, incluir_enviados=False):
    stmt = select(MensajeProgramado).where(
        MensajeProgramado.canal_id == canal_id)
    if not incluir_enviados:
        stmt = stmt.where(MensajeProgramado.enviado.is_(False))
    stmt = stmt.order_by(MensajeProgramado.fecha_hora)
    return list(s.scalars(stmt))


def get_mensaje_programado(s, mensaje_id):
    return s.get(MensajeProgramado, mensaje_id)


def borrar_mensaje_programado(s, mensaje_id):
    m = s.get(MensajeProgramado, mensaje_id)
    if not m:
        return False
    s.delete(m)
    s.commit()
    return True


def mensajes_por_enviar(s, ahora=None):
    """
    Mensajes programados cuya hora ya llegó y no se han enviado.
    Los usa el loop del runner para despacharlos. Devuelve los datos crudos
    (no objetos ORM atados a la sesión) para poder cerrar la sesión antes de
    enviar por Telegram.
    """
    ahora = ahora or _now()
    stmt = (select(MensajeProgramado)
            .where(MensajeProgramado.enviado.is_(False),
                   MensajeProgramado.fecha_hora <= ahora)
            .order_by(MensajeProgramado.fecha_hora))
    return list(s.scalars(stmt))


def marcar_mensaje_enviado(s, mensaje_id):
    m = s.get(MensajeProgramado, mensaje_id)
    if m:
        m.enviado = True
        s.commit()
    return m


def marcar_pub_canal(s, canal_id, tipo="ia"):
    """
    v89 — Guarda en la BD la hora de la última publicación automática del canal,
    para que el espaciado sobreviva a los reinicios (antes el reloj vivía solo en
    memoria en el runner y el bot re-posteaba en cada arranque).

    tipo: "ia"   -> posts de texto que escribe la IA (columna ia_ultima_pub)
          "foto" -> banco de fotos (columna foto_ultima_pub), con su propio reloj
    """
    c = s.get(Canal, canal_id)
    if not c:
        return None
    if tipo == "foto":
        c.foto_ultima_pub = datetime.now(timezone.utc)
    else:
        c.ia_ultima_pub = datetime.now(timezone.utc)
    s.commit()
    return c


# ==================== SUSCRIPCIONES DE USUARIO ====================

def suscripcion_activa(s, user_id):
    """Devuelve la suscripción activa y NO vencida del usuario, o None."""
    stmt = (select(SuscripcionUsuario)
            .where(SuscripcionUsuario.user_id == user_id,
                   SuscripcionUsuario.estado == "activa")
            .order_by(SuscripcionUsuario.fecha_vencimiento.desc()))
    sub = s.scalars(stmt).first()
    if not sub:
        return None
    # verificar vencimiento
    if sub.fecha_vencimiento and _aware(sub.fecha_vencimiento) < _now():
        sub.estado = "vencida"
        s.commit()
        return None
    return sub


def plan_ia_activo(s, user_id):
    """
    Si el usuario tiene una suscripción vigente cuyo plan tiene chat_ia=True,
    devuelve (suscripcion, plan). Si no, devuelve (None, None).
    """
    sub = suscripcion_activa(s, user_id)
    if not sub:
        return None, None
    plan = s.get(PlanSuscripcion, sub.plan_id)
    if plan and plan.chat_ia:
        return sub, plan
    return None, None


def crear_suscripcion_pendiente(s, user_id, plan_id, comprobante_file_id=None):
    """El cliente subió comprobante; queda pendiente de aprobación del admin."""
    sub = SuscripcionUsuario(
        user_id=user_id, plan_id=plan_id, estado="pendiente_pago",
        comprobante_file_id=comprobante_file_id)
    s.add(sub)
    s.commit()
    return sub


def aprobar_suscripcion(s, sub_id):
    """El admin aprueba: activa la suscripción y calcula el vencimiento."""
    sub = s.get(SuscripcionUsuario, sub_id)
    if not sub:
        return None
    plan = s.get(PlanSuscripcion, sub.plan_id)
    if plan:
        dur = timedelta(days=plan.dias_duracion or 0,
                        hours=plan.horas_duracion or 0,
                        minutes=plan.minutos_duracion or 0)
    else:
        dur = timedelta(days=30)
    # si por error quedó todo en 0, usar 30 días como respaldo
    if dur.total_seconds() <= 0:
        dur = timedelta(days=30)
    sub.estado = "activa"
    sub.fecha_inicio = _now()
    sub.fecha_vencimiento = _now() + dur
    sub.items_gratis_usados = 0
    sub.aviso_previo_enviado = False
    sub.aviso_vencido_enviado = False
    s.commit()
    return sub


def suscripciones_pendientes(s):
    stmt = (select(SuscripcionUsuario)
            .where(SuscripcionUsuario.estado == "pendiente_pago")
            .order_by(SuscripcionUsuario.created_at))
    return list(s.scalars(stmt))


# --- motivos preestablecidos para rechazar un comprobante de pago (v78) ---
# Sirve tanto para pedidos como para suscripciones: mismo problema (comprobante
# de transferencia que no sirve), mismo menú. "otro" NO va en esta lista: la
# arma aparte la UI como botón siempre presente para texto libre.
MOTIVOS_RECHAZO_PAGO = [
    ("ilegible", "Comprobante ilegible o incompleto"),
    ("monto", "El monto no coincide"),
    ("cuenta", "La cuenta o el destinatario no coincide"),
    ("repetido", "Este comprobante ya fue usado antes"),
    ("no_llego", "El pago no llegó a la cuenta"),
]


def rechazar_suscripcion(s, sub_id, motivo=None):
    """El admin rechaza el comprobante: la suscripción queda como rechazada."""
    sub = s.get(SuscripcionUsuario, sub_id)
    if not sub:
        return None
    sub.estado = "rechazada"
    if motivo is not None:
        sub.motivo_rechazo = motivo
    s.commit()
    return sub


def _duracion_plan(plan):
    """timedelta del ciclo de un plan, con respaldo de 30 días si queda en 0."""
    if plan:
        dur = timedelta(days=plan.dias_duracion or 0,
                        hours=plan.horas_duracion or 0,
                        minutes=plan.minutos_duracion or 0)
    else:
        dur = timedelta(days=30)
    if dur.total_seconds() <= 0:
        dur = timedelta(days=30)
    return dur


def crear_renovacion_pendiente(s, sub_id, comprobante_file_id=None):
    """
    El cliente pidió renovar su suscripción y subió comprobante.
    Crea una NUEVA suscripción pendiente del mismo plan, marcada como renovación
    de la anterior (se enlaza por plan_id + user_id). Queda a la espera de que el
    admin la apruebe con el mismo botón ✅ de siempre.
    """
    sub = s.get(SuscripcionUsuario, sub_id)
    if not sub:
        return None
    nueva = SuscripcionUsuario(
        user_id=sub.user_id, plan_id=sub.plan_id, estado="pendiente_pago",
        comprobante_file_id=comprobante_file_id)
    s.add(nueva)
    s.commit()
    return nueva


def aprobar_renovacion(s, sub_id):
    """
    Aprueba una suscripción-renovación pendiente. A diferencia de aprobar normal,
    si el cliente TODAVÍA tiene una suscripción vigente del mismo plan, el tiempo
    nuevo se SUMA al saldo restante (renovar temprano no castiga). Si ya venció,
    parte desde ahora.
    """
    sub = s.get(SuscripcionUsuario, sub_id)
    if not sub:
        return None
    plan = s.get(PlanSuscripcion, sub.plan_id)
    dur = _duracion_plan(plan)

    # ¿hay una suscripción vigente previa del mismo plan y usuario? (que no sea esta)
    stmt = (select(SuscripcionUsuario)
            .where(SuscripcionUsuario.user_id == sub.user_id,
                   SuscripcionUsuario.plan_id == sub.plan_id,
                   SuscripcionUsuario.estado == "activa",
                   SuscripcionUsuario.id != sub.id,
                   SuscripcionUsuario.fecha_vencimiento.is_not(None))
            .order_by(SuscripcionUsuario.fecha_vencimiento.desc()))
    previa = s.scalars(stmt).first()

    base = _now()
    if previa and _aware(previa.fecha_vencimiento) > _now():
        # sigue vigente: partir del vencimiento restante y cerrar la anterior
        base = _aware(previa.fecha_vencimiento)
        previa.estado = "renovada"

    sub.estado = "activa"
    sub.fecha_inicio = _now()
    sub.fecha_vencimiento = base + dur
    sub.items_gratis_usados = 0
    sub.aviso_previo_enviado = False
    sub.aviso_vencido_enviado = False
    # membresía de grupo (v57): si lo habían sacado del grupo, hay que poder
    # volver a darle el acceso. El loop ve acceso_otorgado=False y le manda el
    # enlace de nuevo en el siguiente ciclo.
    sub.acceso_otorgado = False
    sub.acceso_revocado = False
    s.commit()
    return sub


def enmascarar_secreto(valor):
    """Muestra un secreto de forma segura: 'sk-or-...a3f9'. Nunca completo."""
    if not valor:
        return "(no configurada)"
    v = valor.strip()
    if len(v) <= 10:
        return "•" * len(v)
    return f"{v[:6]}...{v[-4:]}"


def parece_api_key_openrouter(valor):
    """Validación barata de forma: las keys de OpenRouter empiezan con 'sk-or-'."""
    if not valor:
        return False
    v = valor.strip()
    return v.startswith("sk-or-") and len(v) >= 20 and " " not in v


def estado_onboarding(s):
    """
    Devuelve qué le falta configurar a un negocio nuevo, para el asistente de
    bienvenida. Cada clave es True si YA está lista.

    v74 — el PAÍS es el primer paso y va antes que todo lo demás: define la
    moneda con la que se van a cargar los precios. Si el dueño carga productos
    y recién después elige el país, hay que reescalarle todo (cambiar_pais lo
    hace, pero es mejor no llegar ahí).
    """
    pais = bool((get_config(s, "pais", "") or "").strip())
    pago = repo_tiene_valor(get_config(s, "instrucciones_pago", ""))
    bienvenida = repo_tiene_valor(get_config(s, "texto_bienvenida", ""))
    tiene_cats = bool(s.query(Categoria).first())
    tiene_prods = bool(s.query(Producto).first())
    tiene_planes = bool(s.query(PlanSuscripcion).first())
    return {
        "pais": pais,
        "pago": pago,
        "bienvenida": bienvenida,
        "catalogo": tiene_cats or tiene_prods or tiene_planes,
        "completo": pais and pago and bienvenida
                    and (tiene_cats or tiene_prods or tiene_planes),
    }


def repo_tiene_valor(v):
    """True si un config tiene contenido real (no vacío ni placeholder por defecto)."""
    if not v:
        return False
    t = v.strip()
    if not t:
        return False
    # placeholders que pone el runner al crear el negocio: no cuentan como configurado
    if "(configura en /admin)" in t or "(número)" in t:
        return False
    return True


def registrar_item_gratis_usado(s, sub_id, cantidad=1):
    sub = s.get(SuscripcionUsuario, sub_id)
    if not sub:
        return None
    sub.items_gratis_usados = (sub.items_gratis_usados or 0) + cantidad
    s.commit()
    return sub


def items_gratis_restantes(s, user_id):
    """Cuántos ítems gratis le quedan al usuario en el ciclo actual."""
    sub = suscripcion_activa(s, user_id)
    if not sub:
        return 0
    plan = s.get(PlanSuscripcion, sub.plan_id)
    if not plan:
        return 0
    return max(0, (plan.items_gratis_por_ciclo or 0) - (sub.items_gratis_usados or 0))


def fmt_duracion(dias=0, horas=0, minutos=0):
    """Texto legible de una duración. Ej: '1 día 30 min', '2 horas'."""
    partes = []
    if dias:
        partes.append(f"{dias} día" + ("s" if dias != 1 else ""))
    if horas:
        partes.append(f"{horas} h")
    if minutos:
        partes.append(f"{minutos} min")
    return " ".join(partes) if partes else "sin duración"


def toca_avisar_vencimiento(duracion_total_min, restante_min):
    """
    FUNCIÓN PURA (v60). ¿Ya es hora de avisarle al cliente que se le vence?

    EL PROBLEMA QUE ARREGLA: antes se avisaba SIEMPRE 60 minutos antes. Para un
    plan mensual eso es inútil — nadie decide renovar con una hora de aviso, y
    para cuando lo lee ya está afuera del grupo. Y al revés: para un plan de 2
    horas, avisar 3 días antes sería avisar antes de que lo compre.

    La regla: se avisa cuando queda ~15% del plan, con topes sensatos.
      - Plan de 30 días -> avisa a los ~4 días (tope: 3 días)
      - Plan de 7 días  -> avisa a las ~25 horas
      - Plan de 1 día   -> avisa a las ~3.6 horas
      - Plan de 2 horas -> avisa a los ~18 min (piso: 15 min)
    """
    if not duracion_total_min or duracion_total_min <= 0:
        return restante_min <= 60
    umbral = duracion_total_min * 0.15
    umbral = max(15, min(umbral, 3 * 24 * 60))   # piso 15 min, techo 3 días
    return 0 < restante_min <= umbral


def suscripciones_por_vencer(s, minutos_antes=60):
    """
    Suscripciones activas cuyo vencimiento cae dentro de los próximos
    'minutos_antes' minutos y a las que aún no se les mandó el recordatorio.
    """
    # v60 — La ventana de SQL se abre AMPLIA (hasta 3 días) y la decisión fina la
    # toma toca_avisar_vencimiento(), que es proporcional a lo que dura el plan.
    # Antes, el aviso salía siempre 60 min antes: para un plan mensual eso llega
    # tarde (nadie renueva con una hora de aviso) y el cliente se entera cuando
    # ya lo sacaron del grupo.
    ventana = max(minutos_antes, 3 * 24 * 60)
    limite = _now() + timedelta(minutes=ventana)
    stmt = (select(SuscripcionUsuario)
            .where(SuscripcionUsuario.estado == "activa",
                   SuscripcionUsuario.aviso_previo_enviado.is_(False),
                   SuscripcionUsuario.fecha_vencimiento.is_not(None),
                   SuscripcionUsuario.fecha_vencimiento <= limite,
                   SuscripcionUsuario.fecha_vencimiento > _now()))
    ahora = _now()
    out = []
    for sub in s.scalars(stmt):
        plan = s.get(PlanSuscripcion, sub.plan_id)
        if plan is None:
            continue
        total_min = (int(plan.dias_duracion or 0) * 24 * 60
                     + int(plan.horas_duracion or 0) * 60
                     + int(plan.minutos_duracion or 0))
        restante = (_aware(sub.fecha_vencimiento) - ahora).total_seconds() / 60
        if toca_avisar_vencimiento(total_min, restante):
            out.append(sub)
    return out


def metricas_negocio(s, dias=7):
    """
    v60 — El resumen que le importa a quien vive de esto: ¿estoy creciendo o
    cayendo? Compara los últimos `dias` contra los `dias` anteriores.

    Devuelve ingresos, pedidos, suscriptores nuevos, bajas, y la variación en %
    contra el período anterior. Todo de ESTE negocio (BD aislada por tenant).
    """
    ahora = _now()
    corte = ahora - timedelta(days=dias)
    corte_previo = ahora - timedelta(days=dias * 2)

    def _ingresos(desde, hasta):
        return int(s.scalar(
            select(func.coalesce(func.sum(Pedido.precio_total), 0)).where(
                Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]),
                Pedido.created_at >= desde,
                Pedido.created_at < hasta)) or 0)

    def _pedidos(desde, hasta):
        return int(s.scalar(
            select(func.count(Pedido.id)).where(
                Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]),
                Pedido.created_at >= desde,
                Pedido.created_at < hasta)) or 0)

    def _nuevas_subs(desde, hasta):
        return int(s.scalar(
            select(func.count(SuscripcionUsuario.id)).where(
                SuscripcionUsuario.estado == "activa",
                SuscripcionUsuario.fecha_inicio >= desde,
                SuscripcionUsuario.fecha_inicio < hasta)) or 0)

    ing_hoy = _ingresos(corte, ahora)
    ing_antes = _ingresos(corte_previo, corte)
    ped_hoy = _pedidos(corte, ahora)
    subs_nuevas = _nuevas_subs(corte, ahora)

    bajas = int(s.scalar(
        select(func.count(SuscripcionUsuario.id)).where(
            SuscripcionUsuario.estado.in_(["vencida", "cancelada"]),
            SuscripcionUsuario.fecha_vencimiento >= corte,
            SuscripcionUsuario.fecha_vencimiento < ahora)) or 0)

    activas = int(s.scalar(
        select(func.count(SuscripcionUsuario.id)).where(
            SuscripcionUsuario.estado == "activa")) or 0)

    top = s.execute(
        select(PedidoItem.nombre_producto,
               func.sum(PedidoItem.cantidad).label("n"))
        .join(Pedido, Pedido.id == PedidoItem.pedido_id)
        .where(Pedido.estado.in_(["pago_recibido", "en_preparacion", "entregado"]),
               Pedido.created_at >= corte)
        .group_by(PedidoItem.nombre_producto)
        .order_by(func.sum(PedidoItem.cantidad).desc())
        .limit(3)).all()

    return {
        "dias": dias,
        "ingresos": ing_hoy,
        "ingresos_previos": ing_antes,
        "variacion": variacion_pct(ing_antes, ing_hoy),
        "pedidos": ped_hoy,
        "subs_nuevas": subs_nuevas,
        "bajas": bajas,
        "subs_activas": activas,
        "top": [(n, int(c)) for n, c in top],
    }


def variacion_pct(antes, ahora):
    """
    FUNCIÓN PURA. Cuánto subió o bajó, en %. None si no hay con qué comparar
    (la primera semana no se compara contra cero: sería siempre +infinito%).
    """
    if not antes:
        return None
    return round((ahora - antes) / antes * 100)


def texto_cuanto_queda(vence_en):
    """
    FUNCIÓN PURA (v60). "vence en 2 días", "vence en 5 horas", "vence en 20 min".

    Antes el aviso decía «Vence: 14/07/2026 03:22 UTC». Nadie en Chile sabe qué
    hora es esa, y encima obliga al cliente a hacer la resta mental. Lo que
    quiere saber es UNA cosa: cuánto le queda.
    """
    if vence_en is None:
        return "está por vencer"
    minutos = (_aware(vence_en) - _now()).total_seconds() / 60
    if minutos <= 0:
        return "ya venció"
    if minutos < 60:
        n = max(1, int(minutos))
        return f"vence en {n} minuto{'s' if n != 1 else ''}"
    horas = minutos / 60
    if horas < 48:
        n = max(1, int(horas))
        return f"vence en {n} hora{'s' if n != 1 else ''}"
    n = int(horas / 24)
    return f"vence en {n} día{'s' if n != 1 else ''}"


def suscripciones_recien_vencidas(s):
    """
    Suscripciones cuya fecha ya pasó y a las que aún no se avisó el vencimiento.
    Las marca como 'vencida' y devuelve la lista para notificar.
    """
    stmt = (select(SuscripcionUsuario)
            .where(SuscripcionUsuario.estado.in_(["activa", "vencida"]),
                   SuscripcionUsuario.aviso_vencido_enviado.is_(False),
                   SuscripcionUsuario.fecha_vencimiento.is_not(None),
                   SuscripcionUsuario.fecha_vencimiento <= _now()))
    subs = list(s.scalars(stmt))
    for sub in subs:
        sub.estado = "vencida"
    s.commit()
    return subs


def marcar_aviso_previo(s, sub_id):
    sub = s.get(SuscripcionUsuario, sub_id)
    if sub:
        sub.aviso_previo_enviado = True
        s.commit()
    return sub


def marcar_aviso_vencido(s, sub_id):
    sub = s.get(SuscripcionUsuario, sub_id)
    if sub:
        sub.aviso_vencido_enviado = True
        s.commit()
    return sub


# ---------- CÓDIGOS DE SESIÓN IA ----------

# alfabeto sin caracteres ambiguos (nada de O/0, I/1, L)
_ALFABETO_CODIGO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _generar_texto_codigo(prefijo=""):
    """8 caracteres aleatorios; con prefijo opcional del negocio."""
    cuerpo = "".join(secrets.choice(_ALFABETO_CODIGO) for _ in range(8))
    return f"{prefijo}{cuerpo}" if prefijo else cuerpo


def generar_codigo_sesion(s, user_id, plan_id=None, suscripcion_id=None):
    """
    Crea un código único para el cliente. Lee el prefijo de la config del
    negocio (clave 'prefijo_codigo'). Reintenta si por azar sale repetido.
    """
    prefijo = get_config(s, "prefijo_codigo", "") or ""
    if prefijo:
        prefijo = prefijo.strip().upper().rstrip("-") + "-"   # normaliza a "PA-"
    for _ in range(10):                        # 10 intentos, imposible agotar
        texto = _generar_texto_codigo(prefijo)
        existe = s.query(CodigoSesionIA).filter_by(codigo=texto).first()
        if not existe:
            cod = CodigoSesionIA(
                codigo=texto, user_id=user_id,
                plan_id=plan_id, suscripcion_id=suscripcion_id)
            s.add(cod)
            s.commit()
            return cod
    raise RuntimeError("No se pudo generar un código único")


def validar_codigo_sesion(s, codigo):
    """Devuelve el CodigoSesionIA si existe, está activo y no revocado; si no, None."""
    if not codigo:
        return None
    cod = s.query(CodigoSesionIA).filter_by(
        codigo=codigo.strip().upper(), activo=True).first()
    return cod


def marcar_sesion_usada(s, codigo):
    """Marca el código como usado (registra la primera vez)."""
    cod = validar_codigo_sesion(s, codigo)
    if not cod:
        return None
    if not cod.usado:
        cod.usado = True
        cod.fecha_uso = _now()
        s.commit()
    return cod


def parece_codigo_sesion(texto):
    """
    Heurística barata para detectar si un texto TIENE PINTA de código de sesión,
    sin tocar la BD. Sirve para no confundir un mensaje normal ('hola') con un
    código. La validación real (que exista y esté activo) la hace
    validar_codigo_sesion.

    Reconoce:
      - 8 caracteres del alfabeto (sin prefijo): "A3F9K2QP"
      - PREFIJO-8caracteres: "PA-A3F9K2QP", "TEC-7XM4RH2N"
    Ignora espacios alrededor. No distingue mayúsculas/minúsculas.
    """
    if not texto:
        return False
    t = texto.strip().upper()
    if " " in t:               # un código no lleva espacios
        return False
    cuerpo = t
    if "-" in t:
        partes = t.split("-")
        if len(partes) != 2:
            return False
        prefijo, cuerpo = partes
        # prefijo: 1..6 alfanuméricos
        if not (1 <= len(prefijo) <= 6) or not prefijo.isalnum() or not prefijo.isascii():
            return False
    # cuerpo: exactamente 8 caracteres del alfabeto sin ambiguos
    if len(cuerpo) != 8:
        return False
    return all(c in _ALFABETO_CODIGO for c in cuerpo)


def codigo_inequivoco(texto):
    """
    ¿El texto es INEQUÍVOCAMENTE un intento de código, y no una palabra normal?

    parece_codigo_sesion() es una heurística amplia: un token de 8 letras sin
    espacios (ej. "PREGUNTA", "ENTREGAS", "MENSAJES", "DESCARGA") también pasa,
    porque tiene la MISMA forma que un código sin prefijo. Eso hacía que un
    cliente que escribía esas palabras en el chat recibiera "código no válido"
    en vez de que le respondiera la IA.

    Esta función es más estricta: sirve para decidir, cuando un texto con pinta
    de código NO existe en la BD, si conviene avisar "código no válido" (fue un
    intento real de canje) o tratarlo como charla normal (que responda la IA).

    Es inequívoco solo si:
      - trae PREFIJO (ej. "PA-A3F9K2QP"): nadie escribe eso sin querer, o
      - el cuerpo trae al menos un DÍGITO: las palabras normales no llevan
        números, y un código generado casi siempre tiene alguno.

    La validación REAL (que el código exista y esté activo) la sigue haciendo
    validar_codigo_sesion; esto es solo para el mensaje de error, no para activar.
    """
    if not parece_codigo_sesion(texto):
        return False
    t = texto.strip().upper()
    if "-" in t:
        return True
    return any(c.isdigit() for c in t)


# ---------- HISTORIAL DE CHAT IA (memoria persistente del cliente) ----------
#
# Solo para el chat de SUSCRIPCIÓN. Da coherencia entre sesiones: la IA recuerda
# de qué se habló antes, no solo lo de la conversación actual.
#
# Privacidad (Ley 21.719): el cliente debe estar avisado (config
# 'aviso_privacidad_chat') y el dueño puede borrar el historial (borrar_historial_chat).

# Ventana y tope acordados para lo que entra al prompt de la IA.
CHAT_VENTANA_DIAS = 30
CHAT_TOPE_INTERCAMBIOS = 25   # un intercambio = 1 mensaje user + 1 assistant


def guardar_mensaje_chat(s, user_id, rol, contenido, codigo_sesion=None,
                         plan_id=None, origen=None):
    """
    Persiste un mensaje del chat de suscripción. rol: 'user' o 'assistant'.
    origen (opcional): 'ia' o 'humano' cuando rol='assistant', para saber quién
    respondió (útil en la auditoría de conversaciones intervenidas).
    No borra nada viejo: solo agrega. Lo antiguo simplemente no entra al prompt.
    """
    if not contenido:
        return None
    m = MensajeChatIA(
        user_id=user_id, rol=rol, contenido=contenido,
        codigo_sesion=(codigo_sesion or None), plan_id=plan_id, origen=origen)
    s.add(m)
    s.commit()
    return m


# ---------- INTERVENCIÓN HUMANA (takeover del chat) ----------

def intervencion_activa(s, user_id):
    """True si la conversación de este cliente la maneja un humano ahora."""
    iv = s.get(IntervencionChat, user_id)
    return bool(iv and iv.activa)


def tomar_conversacion(s, user_id):
    """El humano toma el control del chat de este cliente."""
    iv = s.get(IntervencionChat, user_id)
    if iv is None:
        iv = IntervencionChat(user_id=user_id)
        s.add(iv)
    iv.activa = True
    iv.tomada_en = _now()
    s.commit()
    return iv


def soltar_conversacion(s, user_id):
    """El humano devuelve el chat a la IA."""
    iv = s.get(IntervencionChat, user_id)
    if iv is not None:
        iv.activa = False
        s.commit()
    return iv


def conversaciones_intervenidas(s):
    """Lista de user_ids con conversación tomada por un humano ahora mismo."""
    filas = s.execute(
        select(IntervencionChat.user_id).where(IntervencionChat.activa.is_(True))
    ).all()
    return [f[0] for f in filas]


def cargar_historial_chat(s, user_id, dias=CHAT_VENTANA_DIAS,
                          tope_intercambios=CHAT_TOPE_INTERCAMBIOS):
    """
    Historial reciente del cliente para inyectar al prompt, en formato
    [{'role': 'user'|'assistant', 'content': ...}, ...] ordenado del más viejo
    al más nuevo (como espera la API de chat).

    Filtra por ventana de tiempo (últimos 'dias') y aplica un tope de mensajes
    (tope_intercambios * 2, porque cada intercambio son 2 mensajes). Si hay más,
    se quedan los MÁS RECIENTES.
    """
    desde = _now() - timedelta(days=dias)
    tope_mensajes = max(2, tope_intercambios * 2)
    # traer los más recientes dentro de la ventana, luego invertir a orden cronológico
    stmt = (select(MensajeChatIA)
            .where(MensajeChatIA.user_id == user_id,
                   MensajeChatIA.created_at >= desde)
            .order_by(MensajeChatIA.created_at.desc(), MensajeChatIA.id.desc())
            .limit(tope_mensajes))
    filas = list(s.scalars(stmt))
    filas.reverse()   # de vuelta a cronológico (viejo -> nuevo)
    return [{"role": m.rol, "content": m.contenido} for m in filas]


def borrar_historial_chat(s, user_id):
    """
    Borra TODO el historial de chat de un cliente (derecho de supresión).
    Devuelve cuántos mensajes se borraron.
    """
    filas = list(s.scalars(
        select(MensajeChatIA).where(MensajeChatIA.user_id == user_id)))
    n = len(filas)
    for m in filas:
        s.delete(m)
    s.commit()
    return n


def contar_mensajes_chat(s, user_id):
    """Cuántos mensajes de chat guardados tiene un cliente (para el panel)."""
    return s.scalar(select(func.count()).select_from(MensajeChatIA)
                    .where(MensajeChatIA.user_id == user_id)) or 0


def historial_chat_completo(s, user_id):
    """
    TODO el historial de chat de un cliente, cronológico (viejo -> nuevo), con
    su marca de tiempo. Para VER/DESCARGAR la conversación entera desde el panel,
    a diferencia de cargar_historial_chat, que va acotado por ventana y tope
    (ese es para inyectar contexto al prompt, no para exportar).

    Devuelve lista de dicts: {'rol', 'contenido', 'created_at'}.
    """
    filas = list(s.scalars(
        select(MensajeChatIA)
        .where(MensajeChatIA.user_id == user_id)
        .order_by(MensajeChatIA.created_at.asc(), MensajeChatIA.id.asc())))
    return [{"rol": m.rol, "contenido": m.contenido, "created_at": m.created_at}
            for m in filas]


def contar_mensajes_totales(s):
    """Total de mensajes de chat guardados en el negocio (para el menú de reset)."""
    return s.scalar(select(func.count()).select_from(MensajeChatIA)) or 0


def resumen_hechos_cliente(s, user_id, dias=CHAT_VENTANA_DIAS, tope=CHAT_TOPE_INTERCAMBIOS):
    """
    Resumen en texto de la historia REAL del cliente para darle contexto a la IA:
    qué compró (pedidos pagados) y qué suscripciones tuvo. Ventana de 'dias' y
    tope de items, lo más reciente primero. Devuelve un string listo para el
    prompt, o "" si no hay nada relevante.

    Es memoria de HECHOS (barata y sólida), complementa el historial de diálogo.
    """
    desde = _now() - timedelta(days=dias)
    lineas = []

    # --- compras (items de pedidos pagados) ---
    estados_ok = ["pago_recibido", "en_preparacion", "entregado"]
    stmt_ped = (select(Pedido)
                .where(Pedido.user_id == user_id,
                       Pedido.estado.in_(estados_ok),
                       Pedido.created_at >= desde)
                .order_by(Pedido.created_at.desc()))
    compras = []
    for p in s.scalars(stmt_ped):
        for it in (p.items_json or []):
            nombre = it.get("nombre")
            if nombre:
                compras.append(nombre)
        if len(compras) >= tope:
            break
    if compras:
        vistos = list(dict.fromkeys(compras))[:tope]   # sin duplicar, respeta orden
        lineas.append("Compras del cliente: " + "; ".join(vistos) + ".")

    # --- suscripciones (actuales y pasadas) ---
    stmt_sub = (select(SuscripcionUsuario)
                .where(SuscripcionUsuario.user_id == user_id,
                       SuscripcionUsuario.created_at >= desde)
                .order_by(SuscripcionUsuario.created_at.desc())
                .limit(tope))
    subs_txt = []
    for sub in s.scalars(stmt_sub):
        plan = s.get(PlanSuscripcion, sub.plan_id)
        nombre_plan = plan.nombre if plan else "plan"
        estado = sub.estado
        subs_txt.append(f"{nombre_plan} ({estado})")
    if subs_txt:
        vistos = list(dict.fromkeys(subs_txt))
        lineas.append("Suscripciones del cliente: " + "; ".join(vistos) + ".")

    return "\n".join(lineas)


# ---------- AUDITORÍA (para el super admin / dueño de la plataforma) ----------
#
# Estas funciones sirven al panel de auditoría del super admin, para revisar el
# contenido de un negocio y poder reportar a la autoridad algo que no cumpla la
# ley. El acceso está enmarcado en los términos que el comercio acepta al
# contratar el servicio (no es vigilancia encubierta). Devuelven RESÚMENES de
# texto/estructura; los archivos en sí se subieron a Telegram (aquí hay file_ids).

def auditoria_resumen(s):
    """
    Conteos rápidos del contenido de un negocio, para el encabezado del panel.

    v69 — 'archivos' contaba SOLO los de pack (ArchivoDigital). No contaba el
    archivo único del producto ni el teaser, así que el encabezado decía
    "0 archivos" en un negocio lleno de contenido y daba la falsa impresión de
    que no había nada que auditar.
    """
    packs = s.scalar(select(func.count()).select_from(ArchivoDigital)) or 0
    unicos = s.scalar(select(func.count()).select_from(Producto)
                      .where(Producto.archivo_file_id.is_not(None))) or 0
    teasers = s.scalar(select(func.count()).select_from(Producto)
                       .where(Producto.teaser_file_id.is_not(None))) or 0
    return {
        "categorias": s.scalar(select(func.count()).select_from(Categoria)) or 0,
        "productos": s.scalar(select(func.count()).select_from(Producto)) or 0,
        "archivos": packs + unicos + teasers,   # total real
        "archivos_pack": packs,
        "archivos_unicos": unicos,
        "teasers": teasers,
        "gratis": s.scalar(select(func.count()).select_from(Producto)
                           .where(Producto.es_gratis.is_(True))) or 0,
        "mensajes_chat": s.scalar(select(func.count()).select_from(MensajeChatIA)) or 0,
        "clientes": s.scalar(select(func.count()).select_from(Usuario)) or 0,
    }


def auditoria_productos(s, limite=100):
    """
    Lista de productos del negocio con su contenido, para revisión. Incluye
    descripción, etiquetas, si es gratis, y cuántos archivos tiene (con tipos).
    Devuelve lista de dicts, lo más reciente primero.
    """
    stmt = select(Producto).order_by(Producto.id.desc()).limit(limite)
    out = []
    for p in s.scalars(stmt):
        archivos = listar_archivos_pack(s, p.id)
        tipos = [a.tipo for a in archivos]
        out.append({
            "id": p.id,
            "nombre": p.nombre,
            "descripcion": p.descripcion or "",
            "tipo": p.tipo_producto,
            "precio": p.precio_base,
            "es_gratis": bool(p.es_gratis),
            "entrega_tipo": p.entrega_tipo,
            "texto": p.contenido_texto or "",
            "archivo_unico_tipo": p.archivo_tipo,
            "n_archivos": len(archivos),
            "tipos_archivos": tipos,
            # v69 — el teaser es contenido que se reparte GRATIS a cualquiera:
            # tiene que verse en la ficha de auditoría, no quedar escondido.
            "tiene_teaser": bool(p.teaser_file_id),
            "teaser_tipo": p.teaser_tipo,
            "etiquetas": listar_etiquetas(s, p.id),
            "activo": bool(p.activo),
        })
    return out


def auditoria_clientes(s, limite=100):
    """
    Lista de clientes del negocio que tienen actividad relevante para auditoría
    (hicieron pedidos o tienen chats guardados). Para el panel del super admin:
    primero eliges negocio, luego cliente. Nunca un volcado de todos los chats.

    v69 — El corte se hacía ANTES de ordenar, y sobre un set (orden arbitrario):
    `list(ids_chat | ids_ped)[:limite]`. Con más clientes que el límite, te
    quedabas con 30 cualquiera y recién ahí los ordenabas por actividad. Los
    clientes más activos —justo los que buscas al auditar— podían no aparecer
    nunca. Ahora se arman todos, se ordenan, y recién ahí se corta.
    """
    # clientes con al menos un mensaje de chat o un pedido
    ids_chat = set(s.scalars(select(MensajeChatIA.user_id).distinct()).all())
    ids_ped = set(s.scalars(select(Pedido.user_id).distinct()).all())
    out = []
    for uid in (ids_chat | ids_ped):
        u = s.get(Usuario, uid)
        n_msg = s.scalar(select(func.count()).select_from(MensajeChatIA)
                         .where(MensajeChatIA.user_id == uid)) or 0
        n_ped = s.scalar(select(func.count()).select_from(Pedido)
                         .where(Pedido.user_id == uid)) or 0
        out.append({
            "user_id": uid,
            "nombre": (u.nombre if u else None) or "(sin nombre)",
            "username": u.username if u else None,
            "n_mensajes": n_msg,
            "n_pedidos": n_ped,
        })
    # los de más actividad primero, y RECIÉN AHÍ se corta
    out.sort(key=lambda c: (c["n_mensajes"] + c["n_pedidos"], c["user_id"]),
             reverse=True)
    return out[:limite]


def auditoria_chats_cliente(s, user_id, limite=200):
    """
    Chats de UN cliente puntual (no de todos). Acceso por causa: el super admin
    llega aquí eligiendo primero el negocio y luego este cliente específico.
    Devuelve lista de dicts (rol, contenido, fecha), lo más reciente primero.
    """
    stmt = (select(MensajeChatIA)
            .where(MensajeChatIA.user_id == user_id)
            .order_by(MensajeChatIA.created_at.desc(), MensajeChatIA.id.desc())
            .limit(limite))
    return [{"rol": m.rol, "contenido": m.contenido, "fecha": m.created_at}
            for m in s.scalars(stmt)]


def auditoria_file_ids(s, limite=300):
    """
    file_ids de TODO el contenido subido, para que el super admin pueda pedir que
    el bot se los reenvíe y revisar el material real.

    v69 — Dos agujeros que tapamos acá:

    1) EL TEASER NO ERA AUDITABLE. La muestra gratis (v65) vive en
       Producto.teaser_file_id, y esta función solo miraba archivo_file_id y los
       packs. O sea: el único archivo que el negocio reparte GRATIS a cualquiera
       que toque el botón —el de mayor exposición y por lejos el de mayor riesgo
       legal— era justo el que no podías revisar desde el panel.

    2) EL ORDEN DEJABA LOS PACKS FUERA. Antes salían primero TODOS los productos
       y después TODOS los packs. El panel muestra los primeros N botones: con 12
       productos de archivo único, ningún archivo de pack alcanzaba a tener botón.
       Ahora se recorre PRODUCTO POR PRODUCTO (el más nuevo primero) y de cada uno
       se listan su teaser, su archivo único y sus archivos de pack juntos.
    """
    out = []
    stmt = select(Producto).order_by(Producto.id.desc()).limit(limite)
    for p in s.scalars(stmt):
        del_producto = []
        if p.teaser_file_id:
            del_producto.append({"origen": "teaser", "producto": p.nombre,
                                 "producto_id": p.id,
                                 "file_id": p.teaser_file_id,
                                 "tipo": p.teaser_tipo or "documento",
                                 "gratis": True})   # el teaser SIEMPRE es gratis
        if p.archivo_file_id:
            del_producto.append({"origen": "producto", "producto": p.nombre,
                                 "producto_id": p.id,
                                 "file_id": p.archivo_file_id,
                                 "tipo": p.archivo_tipo or "documento",
                                 "gratis": bool(p.es_gratis)})
        # v71 — Los archivos de pack se numeran DENTRO de su producto. Sin esto,
        # las 3 fotos de un mismo pack generaban 3 botones con el texto idéntico
        # ("📥 foto: Pack X") y no había forma de saber cuál era cuál.
        packs = listar_archivos_pack(s, p.id)
        for n, a in enumerate(packs, start=1):
            del_producto.append({"origen": "pack", "producto": p.nombre,
                                 "producto_id": p.id,
                                 "file_id": a.file_id, "tipo": a.tipo,
                                 "gratis": bool(p.es_gratis),
                                 "n_en_pack": n, "total_en_pack": len(packs)})
        out.extend(del_producto)
    return out


def auditoria_todos_los_chats(s, limite=50000):
    """
    v69 — TODOS los chats del negocio, para el ZIP de evidencia.

    Ojo con esta función: es lo contrario del acceso puntual que hace el resto
    del panel (elegir negocio -> elegir cliente). Solo la usa la descarga de
    evidencia completa, que exige motivo y queda registrada en el log. Es la
    herramienta pesada: se usa cuando ya hay una sospecha concreta, no para
    pasearse.
    """
    stmt = (select(MensajeChatIA)
            .order_by(MensajeChatIA.user_id, MensajeChatIA.created_at.asc(),
                      MensajeChatIA.id.asc())
            .limit(limite))
    out = []
    for m in s.scalars(stmt):
        out.append({"user_id": m.user_id, "rol": m.rol,
                    "contenido": m.contenido, "fecha": m.created_at})
    return out


# ---------- CONSUMO DE IA (auditoría de tokens y costo) ----------

def registrar_consumo_ia(s, user_id, modelo, prompt_tokens=0,
                         completion_tokens=0, costo_usd=0.0, origen="chat"):
    """Guarda una llamada a la IA con sus tokens y costo (USD, de OpenRouter)."""
    c = ConsumoIA(
        user_id=user_id, modelo=modelo, origen=origen,
        prompt_tokens=int(prompt_tokens or 0),
        completion_tokens=int(completion_tokens or 0),
        costo_usd=float(costo_usd or 0.0))
    s.add(c)
    s.commit()
    return c


def consumo_ia_desde(s, desde):
    """Totales de consumo IA desde una fecha. Dict con llamadas/tokens/costo."""
    fila = s.execute(
        select(
            func.count(),
            func.coalesce(func.sum(ConsumoIA.prompt_tokens), 0),
            func.coalesce(func.sum(ConsumoIA.completion_tokens), 0),
            func.coalesce(func.sum(ConsumoIA.costo_usd), 0.0),
        ).where(ConsumoIA.created_at >= desde)).one()
    return {"llamadas": fila[0], "prompt_tokens": fila[1],
            "completion_tokens": fila[2], "costo_usd": fila[3]}


def consumo_ia_por_modelo(s, desde):
    """Consumo agrupado por modelo desde una fecha. Lista de dicts."""
    filas = s.execute(
        select(
            ConsumoIA.modelo,
            func.count(),
            func.coalesce(func.sum(ConsumoIA.prompt_tokens), 0),
            func.coalesce(func.sum(ConsumoIA.completion_tokens), 0),
            func.coalesce(func.sum(ConsumoIA.costo_usd), 0.0),
        ).where(ConsumoIA.created_at >= desde)
        .group_by(ConsumoIA.modelo)).all()
    return [{"modelo": m or "(desconocido)", "llamadas": n,
             "prompt_tokens": pt, "completion_tokens": ct, "costo_usd": c}
            for m, n, pt, ct, c in filas]


# ---------- RESET (limpiar datos de prueba antes de producción) ----------
#
# Operaciones DESTRUCTIVAS e irreversibles. La confirmación de dos pasos la maneja
# la interfaz (admin/superadmin). Aquí solo ejecutamos el borrado respetando el
# orden de llaves foráneas: primero los hijos, luego los padres.

def reset_pedidos(s):
    """
    Borra pedidos e ítems de pedido (las ventas). NO toca el catálogo ni las
    suscripciones. Deja las estadísticas de ventas en 0.
    Devuelve cuántos pedidos se borraron.
    """
    n = s.scalar(select(func.count()).select_from(Pedido)) or 0
    for it in s.scalars(select(PedidoItem)):
        s.delete(it)
    for p in s.scalars(select(Pedido)):
        s.delete(p)
    s.commit()
    return n


def reset_chats(s):
    """Borra todos los mensajes de chat IA guardados. Devuelve cuántos se borraron."""
    n = s.scalar(select(func.count()).select_from(MensajeChatIA)) or 0
    for m in s.scalars(select(MensajeChatIA)):
        s.delete(m)
    s.commit()
    return n


def reset_suscripciones(s):
    """
    Borra suscripciones de usuario y los códigos de sesión IA asociados.
    NO toca los planes (esos son catálogo). Devuelve cuántas se borraron.
    """
    n = s.scalar(select(func.count()).select_from(SuscripcionUsuario)) or 0
    for c in s.scalars(select(CodigoSesionIA)):
        s.delete(c)
    for sub in s.scalars(select(SuscripcionUsuario)):
        s.delete(sub)
    s.commit()
    return n


def reset_clientes(s):
    """
    Borra los usuarios (clientes). Requiere que antes se hayan borrado pedidos,
    suscripciones y chats (sus hijos), o fallará por llave foránea. Se usa dentro
    del reset total. Devuelve cuántos se borraron.
    """
    n = s.scalar(select(func.count()).select_from(Usuario)) or 0
    for u in s.scalars(select(Usuario)):
        s.delete(u)
    s.commit()
    return n


def reset_catalogo(s):
    """
    Borra el catálogo completo: productos (con sus archivos, etiquetas, variantes),
    categorías, planes y botones. NO toca la config del negocio (textos, datos de
    pago). Se usa dentro del reset total.
    """
    for tabla in (ArchivoDigital, EtiquetaProducto, Variante):
        for row in s.scalars(select(tabla)):
            s.delete(row)
    for p in s.scalars(select(Producto)):
        s.delete(p)
    for c in s.scalars(select(Categoria)):
        s.delete(c)
    for pl in s.scalars(select(PlanSuscripcion)):
        s.delete(pl)
    for b in s.scalars(select(Boton)):
        s.delete(b)
    s.commit()


def reset_total(s):
    """
    Reset TOTAL del negocio: borra TODO el contenido transaccional y el catálogo.
    Deja solo la config (textos, datos de pago, API key). Queda como negocio
    recién creado pero con su configuración base. IRREVERSIBLE.
    Devuelve un dict con los conteos borrados.
    """
    n_ped = reset_pedidos(s)
    n_chat = reset_chats(s)
    n_sub = reset_suscripciones(s)
    reset_catalogo(s)
    n_cli = reset_clientes(s)
    return {"pedidos": n_ped, "chats": n_chat, "suscripciones": n_sub,
            "clientes": n_cli}


# ---------- MÉTRICAS DE MEMBRESÍA (altas/bajas de canal/grupo) ----------

def registrar_evento_membresia(s, canal_id, tipo, delta=0, total=None):
    """
    Guarda un evento de membresía.
      - tipo "join"/"leave": una alta/baja real de grupo (delta +1/-1).
      - tipo "snapshot": foto del total de suscriptores de un canal (total=N).
    """
    ev = EventoMembresia(canal_id=canal_id, tipo=tipo, delta=delta, total=total)
    s.add(ev)
    s.commit()
    return ev


def _rango_desde(dias):
    """Fecha límite hacia atrás desde ahora (para las ventanas 24h/semana/mes)."""
    return _now() - timedelta(days=dias)


def primer_evento_membresia_fecha(s, canal_id):
    """
    Fecha del PRIMER evento de membresía registrado para un canal/grupo (el
    primer join/leave real o el primer snapshot). Sirve para avisar 'datos desde
    X': cuando el bot lleva pocos días, un 'neto del mes' puede confundir si no
    se sabe que solo hay 3 días de historia. Devuelve datetime aware o None.
    """
    fila = s.execute(
        select(EventoMembresia.created_at).where(
            EventoMembresia.canal_id == canal_id).order_by(
            EventoMembresia.created_at.asc()).limit(1)).first()
    return _aware(fila[0]) if fila else None


def metricas_grupo(s, canal_id):
    """
    Altas y bajas REALES de un grupo, contadas por evento, en tres ventanas
    (24h, 7 días, 30 días) más el total histórico. Devuelve un dict listo para
    mostrar. Solo cuenta eventos join/leave (los de grupo).
    """
    def _contar(desde=None):
        q_alta = select(func.count()).select_from(EventoMembresia).where(
            EventoMembresia.canal_id == canal_id,
            EventoMembresia.tipo == "join")
        q_baja = select(func.count()).select_from(EventoMembresia).where(
            EventoMembresia.canal_id == canal_id,
            EventoMembresia.tipo == "leave")
        if desde is not None:
            q_alta = q_alta.where(EventoMembresia.created_at >= desde)
            q_baja = q_baja.where(EventoMembresia.created_at >= desde)
        altas = s.execute(q_alta).scalar() or 0
        bajas = s.execute(q_baja).scalar() or 0
        return {"altas": altas, "bajas": bajas, "neto": altas - bajas}

    return {
        "dia": _contar(_rango_desde(1)),
        "semana": _contar(_rango_desde(7)),
        "mes": _contar(_rango_desde(30)),
        "total": _contar(None),
        "desde": primer_evento_membresia_fecha(s, canal_id),
    }


def metricas_canal(s, canal_id):
    """
    Variación NETA de suscriptores de un canal, calculada comparando snapshots
    del total (Telegram no entrega altas/bajas individuales de canales).

    Para cada ventana: toma el snapshot más antiguo dentro de la ventana y el
    más reciente, y devuelve la diferencia. Si no hay snapshot dentro de la
    ventana, el neto es 0 (aún no hay historial suficiente). 'actual' es el
    último total conocido.
    """
    def _snap_mas_reciente(desde=None):
        q = select(EventoMembresia.total, EventoMembresia.created_at).where(
            EventoMembresia.canal_id == canal_id,
            EventoMembresia.tipo == "snapshot",
            EventoMembresia.total.isnot(None)).order_by(
            EventoMembresia.created_at.desc())
        if desde is not None:
            q = q.where(EventoMembresia.created_at >= desde)
        return s.execute(q.limit(1)).first()

    def _snap_mas_antiguo(desde=None):
        q = select(EventoMembresia.total, EventoMembresia.created_at).where(
            EventoMembresia.canal_id == canal_id,
            EventoMembresia.tipo == "snapshot",
            EventoMembresia.total.isnot(None)).order_by(
            EventoMembresia.created_at.asc())
        if desde is not None:
            q = q.where(EventoMembresia.created_at >= desde)
        return s.execute(q.limit(1)).first()

    ultimo = _snap_mas_reciente(None)
    actual = ultimo[0] if ultimo else None

    def _neto(dias):
        desde = _rango_desde(dias)
        viejo = _snap_mas_antiguo(desde)
        nuevo = _snap_mas_reciente(None)
        if not viejo or not nuevo:
            return 0
        return (nuevo[0] or 0) - (viejo[0] or 0)

    def _neto_total():
        viejo = _snap_mas_antiguo(None)
        nuevo = _snap_mas_reciente(None)
        if not viejo or not nuevo:
            return 0
        return (nuevo[0] or 0) - (viejo[0] or 0)

    return {
        "actual": actual,
        "dia": _neto(1),
        "semana": _neto(7),
        "mes": _neto(30),
        "total": _neto_total(),
        "desde": primer_evento_membresia_fecha(s, canal_id),
    }


# ==================== VIGILANCIA DE CANALES/GRUPOS ====================
#
# Moderación automática del grupo de comentarios / grupos del negocio. El
# problema real: el grupo ligado a un canal queda semi-abierto por diseño de
# Telegram y se llena de spam y de publicidad de OTROS canales.
#
# Diseño: la decisión de "¿este mensaje infringe?" vive en `analizar_mensaje`,
# que es una función PURA (no toca la BD ni Telegram). Así se puede probar de
# verdad en el smoke test, y los handlers quedan tontos: preguntan y ejecutan.

import re

# Motivos posibles de una infracción (se guardan en el log de moderación).
MOTIVO_ENLACE = "enlace"
MOTIVO_REENVIO = "reenvio"
MOTIVO_PALABRA = "palabra"
MOTIVO_FLOOD = "flood"
MOTIVO_CERRADO = "cerrado"
MOTIVO_CHAT_SUELTO = "chat_suelto"   # v48: mensaje que no comenta ningún post

AVISO_SOLO_COMENTARIOS = (
    "👋 Este grupo es solo para comentar las publicaciones del canal.\n"
    "Para participar, responde directamente bajo una publicación."
)

# Acciones que puede tomar el bot ante una infracción.
ACCIONES_VIGILANCIA = {
    "advertir": "⚠️ Borrar + advertir (expulsa al reincidir)",
    "borrar": "🧹 Solo borrar el mensaje",
    "silenciar": "🔇 Borrar + silenciar",
    "expulsar": "🚫 Borrar + expulsar de inmediato",
}

# Detección de enlaces y publicidad de otros canales. Cubre los formatos con que
# realmente llega el spam: links pelados, dominios sin http, invitaciones de
# Telegram y menciones de @canales.
_RE_ENLACES = [
    re.compile(r"https?://", re.I),            # http:// o https://
    re.compile(r"\bt\.me/", re.I),             # t.me/loquesea (invitación TG)
    re.compile(r"\btelegram\.me/", re.I),
    re.compile(r"\bwww\.", re.I),              # www.algo.com
    re.compile(r"\b[\w\-]+\.(com|net|org|cl|xyz|io|me|link|shop|store|info|ru|top)\b", re.I),
    re.compile(r"@[A-Za-z0-9_]{4,}"),          # @usuario / @canal (publicidad)
]


def _texto_tiene_enlace(texto):
    """True si el texto contiene un enlace, dominio o mención tipo @canal."""
    if not texto:
        return False
    return any(rx.search(texto) for rx in _RE_ENLACES)


def _texto_tiene_palabra_prohibida(texto, palabras):
    """
    True si el texto contiene alguna de las palabras prohibidas. Compara en
    minúsculas y como subcadena (así 'promo' pilla 'PROMOCIÓN').
    """
    if not texto or not palabras:
        return False
    t = texto.lower()
    return any(p and p in t for p in palabras)


def parsear_palabras(texto_palabras):
    """
    Convierte el texto guardado ('spam, promo , GRATIS') en una lista limpia
    ['spam','promo','gratis']. Tolera espacios y comas de más.
    """
    if not texto_palabras:
        return []
    return [p.strip().lower() for p in str(texto_palabras).split(",") if p.strip()]


def analizar_mensaje(texto, vig, es_reenvio=False):
    """
    FUNCIÓN PURA: decide si un mensaje infringe las reglas de vigilancia.

    No toca la BD ni Telegram: recibe el texto, la config (`vig`) y si el mensaje
    venía reenviado. Devuelve el MOTIVO (string) de la infracción, o None si el
    mensaje está limpio. Esto la hace 100% testeable en el smoke test.

    Nota: el anti-flood NO se evalúa aquí porque depende del tiempo y del
    historial reciente del usuario (ver `flood_detectado`).
    """
    if vig is None or not vig.activa:
        return None
    if es_reenvio and vig.bloquear_reenvios:
        return MOTIVO_REENVIO
    if vig.bloquear_enlaces and _texto_tiene_enlace(texto):
        return MOTIVO_ENLACE
    palabras = parsear_palabras(vig.palabras_prohibidas)
    if _texto_tiene_palabra_prohibida(texto, palabras):
        return MOTIVO_PALABRA
    return None



def es_comentario_de_post(es_respuesta, responde_a_post_del_canal):
    """
    FUNCIÓN PURA (v48): ¿este mensaje es un COMENTARIO a una publicación del
    canal, o es alguien usando el grupo como sala de chat?

    Contexto: en el grupo enlazado a un canal, Telegram reenvía cada post del
    canal automáticamente. Cuando un suscriptor comenta desde el canal, su
    mensaje llega al grupo como RESPUESTA a ese post reenviado. En cambio, quien
    entra al grupo y escribe "hola" manda un mensaje suelto, que no responde a
    nada (o responde a otro usuario, no al post).

    Esa es la única diferencia que se puede leer de forma confiable, y es lo que
    permite lo que Alvaro quiere: dejar comentar sus publicaciones, pero que el
    grupo no funcione como chat.

      - es_respuesta: el mensaje responde a otro mensaje (reply_to_message)
      - responde_a_post_del_canal: ese mensaje al que responde es un post
        reenviado automáticamente desde el canal (is_automatic_forward)

    Devuelve True si es un comentario legítimo (NO se toca).
    """
    return bool(es_respuesta and responde_a_post_del_canal)


def texto_aviso_solo_comentarios(vig):
    """El aviso que manda el bot al borrar un mensaje suelto (editable por el dueño)."""
    if vig is not None:
        propio = (getattr(vig, "aviso_solo_comentarios", None) or "").strip()
        if propio:
            return propio
    return AVISO_SOLO_COMENTARIOS


def flood_detectado(marcas_tiempo, ahora_ts, max_mensajes, ventana_seg):
    """
    FUNCIÓN PURA de anti-flood. `marcas_tiempo` son los timestamps de los
    mensajes recientes de ESE usuario (los guarda el handler en memoria).

    Devuelve True si mandó `max_mensajes` o más dentro de `ventana_seg` segundos.
    Si el anti-flood está apagado (max_mensajes <= 0), siempre False.
    """
    if not max_mensajes or max_mensajes <= 0:
        return False
    recientes = [t for t in marcas_tiempo if ahora_ts - t <= ventana_seg]
    return len(recientes) >= max_mensajes


# ---------- CRUD de la config de vigilancia ----------

def get_vigilancia(s, canal_id):
    """
    Devuelve la config de vigilancia de un canal, creándola con los valores por
    defecto si aún no existe (así el panel siempre tiene algo que mostrar).
    Por defecto viene APAGADA (activa=False): no se moderan grupos sin que el
    dueño lo pida explícitamente.
    """
    v = s.get(VigilanciaCanal, canal_id)
    if v is None:
        v = VigilanciaCanal(canal_id=canal_id)
        s.add(v)
        s.commit()
    return v


def set_vigilancia(s, canal_id, **campos):
    """Actualiza campos de la config de vigilancia de un canal."""
    v = get_vigilancia(s, canal_id)
    for k, val in campos.items():
        if hasattr(v, k):
            setattr(v, k, val)
    s.commit()
    return v


def toggle_vigilancia(s, canal_id, campo):
    """Invierte un campo booleano de la vigilancia. Devuelve el nuevo valor."""
    v = get_vigilancia(s, canal_id)
    if not hasattr(v, campo):
        return None
    nuevo = not bool(getattr(v, campo))
    setattr(v, campo, nuevo)
    s.commit()
    return nuevo


# ---------- Advertencias (strikes) ----------

def registrar_advertencia(s, canal_id, user_id):
    """Suma un strike al usuario en ese canal. Devuelve el total acumulado."""
    a = s.scalar(
        select(AdvertenciaUsuario).where(
            AdvertenciaUsuario.canal_id == canal_id,
            AdvertenciaUsuario.user_id == user_id))
    if a is None:
        a = AdvertenciaUsuario(canal_id=canal_id, user_id=user_id, cantidad=0)
        s.add(a)
    a.cantidad = (a.cantidad or 0) + 1
    s.commit()
    return a.cantidad


def contar_advertencias(s, canal_id, user_id):
    """Strikes actuales de un usuario en un canal (0 si no tiene)."""
    a = s.scalar(
        select(AdvertenciaUsuario).where(
            AdvertenciaUsuario.canal_id == canal_id,
            AdvertenciaUsuario.user_id == user_id))
    return (a.cantidad or 0) if a else 0


def limpiar_advertencias(s, canal_id, user_id=None):
    """
    Borra los strikes: de un usuario puntual, o de TODO el canal si user_id es
    None (el botón 'perdonar a todos' del panel). Devuelve cuántos se limpiaron.
    """
    stmt = select(AdvertenciaUsuario).where(
        AdvertenciaUsuario.canal_id == canal_id)
    if user_id is not None:
        stmt = stmt.where(AdvertenciaUsuario.user_id == user_id)
    filas = list(s.scalars(stmt))
    for f in filas:
        s.delete(f)
    s.commit()
    return len(filas)


# ---------- Log de moderación ----------

def registrar_moderacion(s, canal_id, accion, user_id=None, nombre_usuario=None,
                         motivo=None, extracto=None):
    """Deja constancia de una acción automática del bot, para el panel del dueño."""
    log = LogModeracion(
        canal_id=canal_id, user_id=user_id, nombre_usuario=nombre_usuario,
        accion=accion, motivo=motivo,
        extracto=(extracto or "")[:120] or None)
    s.add(log)
    s.commit()
    return log


def listar_moderacion(s, canal_id, limite=20):
    """Últimas acciones de moderación de un canal, lo más reciente primero."""
    stmt = (select(LogModeracion)
            .where(LogModeracion.canal_id == canal_id)
            .order_by(LogModeracion.created_at.desc())
            .limit(limite))
    return list(s.scalars(stmt))


def resumen_moderacion(s, canal_id, dias=7):
    """Conteo de acciones de los últimos N días, para mostrar de un vistazo."""
    desde = _now() - timedelta(days=dias)
    filas = s.execute(
        select(LogModeracion.accion, func.count())
        .where(LogModeracion.canal_id == canal_id,
               LogModeracion.created_at >= desde)
        .group_by(LogModeracion.accion)).all()
    return {accion: n for accion, n in filas}


# ==================== CUPONES DE DESCUENTO ====================
#
# Feature estándar de tiendas (promo codes). El dueño crea códigos desde /admin
# y el cliente los escribe en el checkout. Tipos: "porcentaje" (0..100) o
# "monto" (CLP fijo). Con tope de usos y fecha de vencimiento opcionales.

TIPOS_CUPON = {
    "porcentaje": "％ Porcentaje",
    "monto": "💵 Monto fijo",
}


def crear_cupon(s, codigo, tipo="porcentaje", valor=0, usos_max=None, vence=None):
    """Crea un cupón. El código se normaliza a MAYÚSCULA sin espacios."""
    cod = (codigo or "").strip().upper().replace(" ", "")
    if not cod:
        return None
    if tipo not in TIPOS_CUPON:
        tipo = "porcentaje"
    ya = s.scalar(select(Cupon).where(Cupon.codigo == cod))
    if ya:
        return None  # código repetido: que el panel avise
    c = Cupon(codigo=cod, tipo=tipo, valor=int(valor or 0),
              usos_max=usos_max, vence=vence)
    s.add(c)
    s.commit()
    return c


def listar_cupones(s, solo_activos=False):
    stmt = select(Cupon)
    if solo_activos:
        stmt = stmt.where(Cupon.activo.is_(True))
    stmt = stmt.order_by(Cupon.created_at.desc())
    return list(s.scalars(stmt))


def get_cupon(s, cupon_id):
    return s.get(Cupon, cupon_id)


def get_cupon_por_codigo(s, codigo):
    """v82 — busca un cupón por su código (para avisar 'ese ya existe' ANTES
    de que el admin termine de armarlo, no al final)."""
    if not codigo:
        return None
    return s.query(Cupon).filter(Cupon.codigo == codigo.strip().upper()).first()


def toggle_cupon(s, cupon_id):
    c = s.get(Cupon, cupon_id)
    if not c:
        return None
    c.activo = not c.activo
    s.commit()
    return c.activo


def borrar_cupon(s, cupon_id):
    c = s.get(Cupon, cupon_id)
    if not c:
        return False
    s.delete(c)
    s.commit()
    return True


def validar_cupon(s, codigo):
    """
    Valida un código de cupón que escribió el cliente.
    Devuelve (cupon, None) si sirve, o (None, motivo_legible) si no.
    """
    cod = (codigo or "").strip().upper().replace(" ", "")
    if not cod:
        return None, "Escribe el código del cupón."
    c = s.scalar(select(Cupon).where(Cupon.codigo == cod))
    if not c or not c.activo:
        return None, "Ese cupón no existe o ya no está activo."
    if c.vence is not None and _aware(c.vence) < _now():
        return None, "Ese cupón ya venció."
    if c.usos_max is not None and (c.usos or 0) >= c.usos_max:
        return None, "Ese cupón ya alcanzó su límite de usos."
    return c, None


def aplicar_cupon(total, cupon):
    """
    FUNCIÓN PURA: aplica un cupón a un total. Devuelve (nuevo_total, descuento).
    Nunca deja el total bajo 0. No toca la BD (el uso se registra aparte).
    """
    if not cupon or total <= 0:
        return total, 0
    if cupon.tipo == "monto":
        desc = min(int(cupon.valor or 0), total)
    else:  # porcentaje
        pct = max(0, min(100, int(cupon.valor or 0)))
        desc = (total * pct) // 100
    return total - desc, desc


def usar_cupon(s, cupon_id):
    """Suma un uso al cupón (se llama al CREAR el pedido, no antes)."""
    c = s.get(Cupon, cupon_id)
    if not c:
        return None
    c.usos = (c.usos or 0) + 1
    s.commit()
    return c


# ---------- DESCUENTO POR PLAN DE SUSCRIPCIÓN ----------

def descuento_plan_activo(s, user_id):
    """
    Porcentaje de descuento (0..100) que le corresponde al usuario por su
    suscripción vigente, o 0 si no tiene. Es el beneficio prometido en el plan
    ('X% de descuento en tus compras'), que ahora sí se aplica en el checkout.
    """
    sub = suscripcion_activa(s, user_id)
    if not sub:
        return 0
    plan = s.get(PlanSuscripcion, sub.plan_id)
    if not plan:
        return 0
    return max(0, min(100, int(plan.descuento_porcentaje or 0)))


def aplicar_descuento_pct(total, pct):
    """FUNCIÓN PURA: descuenta un % de un total. Devuelve (nuevo_total, descuento)."""
    if total <= 0 or not pct:
        return total, 0
    pct = max(0, min(100, int(pct)))
    desc = (total * pct) // 100
    return total - desc, desc


# ---------- STOCK: devolución al cancelar ----------

def restaurar_stock_pedido(s, pedido_id):
    """
    Devuelve al stock las unidades de un pedido (al CANCELARLO). Solo toca
    productos que manejan stock (stock is not None). Devuelve cuántos ítems
    restauró. No re-oculta ni re-muestra nada: solo suma unidades.
    """
    filas = list(s.scalars(
        select(PedidoItem).where(PedidoItem.pedido_id == pedido_id)))
    n = 0
    for it in filas:
        if not it.producto_id:
            continue
        p = s.get(Producto, it.producto_id)
        if p is not None and p.stock is not None:
            p.stock = p.stock + (it.cantidad or 1)
            n += 1
    if n:
        s.commit()
    return n


# ---------- IDS DE CLIENTES (para la difusión del dueño) ----------

def listar_ids_usuarios(s):
    """Todos los user_id de clientes del negocio (para 📣 Difusión)."""
    return [u for (u,) in s.execute(select(Usuario.id)).all()]


# ---------- ¿EL BOT PUEDE HABLAR EN ESTE CHAT? (v45) ----------

def bot_puede_responder(s, chat_id, tipo_chat):
    """
    Decide si el bot debe ATENDER (responder /start, /estado, botones y el
    asistente de ventas) en un chat dado.

    Regla:
      - Chat PRIVADO -> siempre True. El cliente le escribe directo al bot.
      - GRUPO / SUPERGRUPO -> solo si ese grupo está registrado como canal y su
        vigilancia tiene 'responder_en_grupo' en True. Por defecto es False:
        en el grupo de comentarios de un canal, el bot solo cuida la puerta y
        se queda callado (no se pone a vender entre los comentarios).
      - Grupo NO registrado -> False. Si el dueño no lo dio de alta, el bot no
        anda hablando ahí.

    Función pura respecto a Telegram (solo lee la BD): testeable en el smoke test.
    """
    if tipo_chat == "private":
        return True
    if tipo_chat not in ("group", "supergroup"):
        return False
    canal = get_canal_por_chat_id(s, str(chat_id))
    if not canal:
        return False
    v = get_vigilancia(s, canal.id)
    return bool(v.responder_en_grupo)


# ---------- ESTADÍSTICAS DE VIGILANCIA (v47) ----------

def estadisticas_vigilancia(s, canal_id):
    """
    Números históricos de la vigilancia de un canal, para el panel del dueño.
    Responde la pregunta '¿a cuántos le he negado la entrada al grupo?'.

    Devuelve un dict con:
      - denegados_total: cuántas veces el bot expulsó a alguien que se unió a un
        grupo cerrado (motivo 'cerrado'). Son las ENTRADAS BLOQUEADAS.
      - denegados_unicos: cuántas PERSONAS distintas fueron bloqueadas (si el
        mismo porfiado vuelve 5 veces, cuenta como 1).
      - denegados_7d / denegados_30d: lo mismo, acotado a los últimos días.
      - primera / ultima: fecha del primer y último bloqueo.
      - por_motivo: conteo histórico de TODOS los motivos (cerrado, enlace,
        reenvio, palabra, flood), para ver de qué se defiende el grupo.
      - por_accion: conteo histórico por acción (borrado, advertido, expulsado).
      - top_insistentes: los que más veces intentaron entrar (nombre, veces).
    """
    base = LogModeracion.canal_id == canal_id
    cerrado = and_(base, LogModeracion.motivo == MOTIVO_CERRADO)

    total = s.scalar(select(func.count()).select_from(LogModeracion)
                     .where(cerrado)) or 0
    unicos = s.scalar(
        select(func.count(func.distinct(LogModeracion.user_id)))
        .where(cerrado)) or 0

    def _desde(dias):
        return s.scalar(
            select(func.count()).select_from(LogModeracion)
            .where(cerrado, LogModeracion.created_at >= _now() - timedelta(days=dias))
        ) or 0

    primera = s.scalar(select(func.min(LogModeracion.created_at)).where(cerrado))
    ultima = s.scalar(select(func.max(LogModeracion.created_at)).where(cerrado))

    por_motivo = {m: n for m, n in s.execute(
        select(LogModeracion.motivo, func.count())
        .where(base, LogModeracion.motivo.is_not(None))
        .group_by(LogModeracion.motivo)).all()}

    por_accion = {a: n for a, n in s.execute(
        select(LogModeracion.accion, func.count())
        .where(base).group_by(LogModeracion.accion)).all()}

    top = [(nom or str(uid), n) for nom, uid, n in s.execute(
        select(LogModeracion.nombre_usuario, LogModeracion.user_id, func.count())
        .where(cerrado)
        .group_by(LogModeracion.user_id)
        .order_by(func.count().desc())
        .limit(5)).all()]

    return {
        "denegados_total": total,
        "denegados_unicos": unicos,
        "denegados_7d": _desde(7),
        "denegados_30d": _desde(30),
        "primera": primera,
        "ultima": ultima,
        "por_motivo": por_motivo,
        "por_accion": por_accion,
        "top_insistentes": top,
    }


# ==================== BOTONES BAJO LOS POSTS DEL CANAL (v49) ====================
#
# POR QUÉ NO SE PUEDE USAR LA BARRA DE ABAJO EN CANALES
# -----------------------------------------------------
# La barra persistente (ReplyKeyboard) que el cliente ve en el chat privado NO
# existe en canales ni grupos: Telegram no la soporta ahí, porque es un teclado
# PERSONAL de cada usuario (en un grupo de 500, ¿de quién sería?). No es una
# limitación del bot.
#
# Lo que SÍ funciona son botones INLINE pegados bajo el mensaje. Se ven igual de
# bien y son los que usan todas las tiendas de Telegram.
#
# EL DETALLE FINO: los botones inline en un CANAL solo aceptan URL.
# Un botón con `callback_data` (como "abrir_menu" o "ver_carrito") no sirve en un
# canal: Telegram no entrega esos toques al bot desde ahí. La solución estándar es
# convertirlos en DEEP LINKS al bot: https://t.me/<bot>?start=<accion>. Al tocar,
# se abre el chat privado con el bot y este arranca directo en lo que el botón
# prometía. Que es justo lo que se quiere: la venta ocurre en privado.

# acciones que se convierten en deep link al bot (todo lo que no es "abrir_url")
DEEPLINK_ACCIONES = {
    "abrir_menu": "menu",
    "ver_carrito": "carrito",
    "mi_pedido": "pedido",
    "asesor": "asesor",
    "suscripciones": "planes",
}


def payload_deeplink(boton):
    """
    FUNCIÓN PURA: el payload de /start que le corresponde a un botón.
    Es lo que viaja en t.me/<bot>?start=<payload> y le dice al bot dónde llevar
    al cliente apenas abra el privado. None si el botón no necesita deep link
    (los "abrir_url" ya apuntan a su propia URL).
    """
    if boton is None:
        return None
    accion = getattr(boton, "accion", None)
    if accion == "abrir_url":
        return None
    if accion == "abrir_categoria" and getattr(boton, "categoria_id", None):
        return f"cat_{boton.categoria_id}"
    return DEEPLINK_ACCIONES.get(accion, "menu")


def parsear_ids_botones(texto):
    """FUNCIÓN PURA: '3,7,1' -> [3, 7, 1]. Vacío/None -> [] (= todos)."""
    if not texto:
        return []
    ids = []
    for parte in str(texto).replace(" ", "").split(","):
        if parte.isdigit():
            ids.append(int(parte))
    return ids


def botones_del_canal(s, canal):
    """
    Los botones que van bajo los posts de ESTE canal, en orden.

    Si el canal no tiene selección propia (botones_ids vacío), se usan TODOS los
    botones activos del negocio: así el dueño no tiene que configurar nada dos
    veces. Si eligió algunos, se respetan esos y en el orden que él los dejó.
    """
    if canal is None or not getattr(canal, "botones_activos", False):
        return []
    todos = listar_botones(s, solo_activos=True)
    ids = parsear_ids_botones(getattr(canal, "botones_ids", None))
    if not ids:
        return todos
    por_id = {b.id: b for b in todos}
    return [por_id[i] for i in ids if i in por_id]


def teclado_inline_canal(botones, bot_username):
    """
    FUNCIÓN PURA: arma las filas de botones inline para publicar en un canal.
    Devuelve una lista de filas [[(texto, url), ...], ...] — sin depender de
    telegram, para poder testearla sola. El runner la convierte a
    InlineKeyboardMarkup.

    Cada botón termina siendo una URL, porque es lo único que Telegram acepta en
    los canales:
      - "abrir_url" -> su propia URL (Instagram, TikTok, etc.)
      - el resto    -> deep link t.me/<bot>?start=<payload>, que abre el chat
                       privado con el bot ya posicionado donde corresponde.

    Se arma de a 2 por fila (como se ven en la barra), y se saltan los botones
    sin texto o con una URL rota.
    """
    pares = []
    for b in (botones or []):
        texto = (getattr(b, "texto", "") or "").strip()
        if not texto:
            continue
        if getattr(b, "accion", None) == "abrir_url":
            url = (getattr(b, "url", "") or "").strip()
            if not url:
                continue
        else:
            if not bot_username:
                continue   # sin username no se puede armar el deep link
            payload = payload_deeplink(b)
            url = f"https://t.me/{bot_username}?start={payload}"
        pares.append((texto, url))

    filas = [pares[i:i + 2] for i in range(0, len(pares), 2)]
    return filas


# ============================================================================
# IMPORTADOR DE PRODUCTOS DESDE EXCEL (v56)
# ============================================================================
#
# Problema que resuelve: cargar el catálogo a mano, producto por producto,
# es inviable apenas hay más de 20 ítems. Es lo primero que frena a un dueño
# nuevo. Con esto sube un .xlsx y queda el catálogo entero.
#
# Diseño: TODA la lógica de parseo y validación vive acá como funciones PURAS
# (reciben listas de dicts, devuelven listas de dicts). La parte que habla con
# Telegram (admin.py) solo lee el archivo y muestra el resultado. Así el smoke
# test puede probar el importador de verdad, sin bot ni Excel real.

# Nombres de columna aceptados (se normalizan: minúsculas, sin tildes, sin espacios)
COLUMNAS_IMPORT = {
    "nombre":      ["nombre", "producto", "titulo", "name"],
    "categoria":   ["categoria", "categorias", "rubro", "category"],
    "precio":      ["precio", "valor", "price", "preciobase"],
    "descripcion": ["descripcion", "detalle", "description"],
    "stock":       ["stock", "cantidad", "inventario"],
    "oculto":      ["oculto", "ocultar", "invisible"],
    "envio":       ["envio", "enviar", "tangible", "fisico", "despacho"],
}
COLUMNAS_OBLIGATORIAS = ["nombre", "categoria", "precio"]

MAX_FILAS_IMPORT = 2000   # tope de seguridad: un .xlsx gigante no cuelga el bot

SEPARADOR_CATEGORIA = ">"   # "Agendas > 2026 > A5" = categoría anidada


def _sin_tildes(t):
    """Quita tildes/ñ para comparar nombres de columna sin sorpresas."""
    tabla = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")
    return (t or "").translate(tabla)


def normalizar_encabezado(nombre):
    """'  Precio Base ' -> 'preciobase'. Para comparar contra COLUMNAS_IMPORT."""
    t = _sin_tildes(str(nombre or "")).lower()
    return "".join(c for c in t if c.isalnum())


def mapear_columnas(encabezados):
    """
    FUNCIÓN PURA: recibe la fila 1 del Excel y devuelve
    {campo_interno: índice_de_columna}. Ignora columnas que no conoce (así el
    dueño puede tener columnas extra suyas y no pasa nada).
    """
    mapa = {}
    for i, h in enumerate(encabezados or []):
        clave = normalizar_encabezado(h)
        if not clave:
            continue
        for campo, alias in COLUMNAS_IMPORT.items():
            if campo in mapa:
                continue   # ya la encontramos antes; gana la primera
            if clave in alias:
                mapa[campo] = i
                break
    return mapa


def columnas_faltantes(mapa):
    """Cuáles de las obligatorias no aparecieron. Lista vacía = todo bien."""
    return [c for c in COLUMNAS_OBLIGATORIAS if c not in mapa]


def _a_precio(valor, pais=None):
    """
    Lee el precio de una celda de Excel y lo deja como entero en la unidad
    mínima de la moneda del negocio. Devuelve None si no se entiende.

    v74 — antes esto era solo chileno y siempre trataba el punto como separador
    de MILES ('15.990' -> 15990). Eso está bien en CLP y está MAL en USD, donde
    '15.990' son quince dólares con noventa y nueve. Ahora el criterio lo pone
    el país del negocio (ver bot/moneda.py), así que la misma planilla se lee
    distinto —correctamente— según quién la suba.

    Ojo con openpyxl: si la celda es numérica entrega un float real (15990.0, o
    9.99). moneda.parse() ya sabe multiplicar eso por el factor de la moneda.
    """
    from .. import moneda as M
    if valor is None or valor == "":
        return None
    if isinstance(valor, bool):
        return None
    return M.parse(valor, pais or M.PAIS_DEFAULT)


def _a_stock(valor):
    """Vacío/'ilimitado' -> None (sin límite). Un número -> int. Basura -> None."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return max(0, int(round(float(valor))))
    t = str(valor).strip().lower()
    if t in ("", "-", "ilimitado", "infinito", "sin limite", "sin límite"):
        return None
    t2 = t.replace(".", "").replace(" ", "")
    if t2.isdigit():
        return int(t2)
    return None


VERDADEROS = ("si", "sí", "s", "yes", "y", "true", "verdadero", "1", "x")


def _a_bool(valor):
    """'sí', 'x', 'TRUE', 1 -> True. Todo lo demás (incluido vacío) -> False."""
    if valor is None or valor == "":
        return False
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return float(valor) != 0
    return _sin_tildes(str(valor)).strip().lower() in tuple(
        _sin_tildes(v) for v in VERDADEROS)


def partir_ruta_categoria(texto):
    """
    'Agendas > 2026 > A5' -> ['Agendas', '2026', 'A5'] (categorías anidadas).
    'Agendas' -> ['Agendas']. Limpia espacios y tramos vacíos.
    """
    partes = [p.strip() for p in str(texto or "").split(SEPARADOR_CATEGORIA)]
    return [p for p in partes if p]


def normalizar_fila_import(fila, mapa, n_fila, pais=None):
    """
    FUNCIÓN PURA: una fila cruda del Excel -> dict listo para crear, o error.

    Devuelve (producto|None, error|None). Nunca lanza excepción: una celda
    corrupta en la fila 300 no puede voltear una importación de 500 productos.
    """
    def celda(campo):
        i = mapa.get(campo)
        if i is None or i >= len(fila):
            return None
        v = fila[i]
        return v.strip() if isinstance(v, str) else v

    nombre = celda("nombre")
    nombre = str(nombre).strip() if nombre is not None else ""
    ruta = partir_ruta_categoria(celda("categoria"))
    precio_crudo = celda("precio")

    if not nombre and not ruta and precio_crudo in (None, ""):
        return None, None   # fila totalmente vacía: se salta en silencio

    if not nombre:
        return None, f"Fila {n_fila}: falta el nombre del producto."
    if len(nombre) > 120:
        return None, f"Fila {n_fila}: el nombre es larguísimo (máx. 120 letras)."
    if not ruta:
        return None, f"Fila {n_fila}: «{nombre}» no tiene categoría."
    if len(ruta) > MAX_NIVELES:
        return None, (f"Fila {n_fila}: «{nombre}» tiene {len(ruta)} niveles de "
                      f"categoría; el máximo es {MAX_NIVELES}.")

    precio = _a_precio(precio_crudo, pais)
    if precio is None:
        from .. import moneda as _M
        return None, (f"Fila {n_fila}: el precio de «{nombre}» no se entiende "
                      f"({precio_crudo!r}). Usa solo números, ej: "
                      f"{_M.ejemplo_input(pais or _M.PAIS_DEFAULT)}.")
    if precio < 0:
        return None, f"Fila {n_fila}: el precio de «{nombre}» es negativo."

    desc = celda("descripcion")
    desc = str(desc).strip() if desc not in (None, "") else None

    return {
        "nombre": nombre,
        "ruta_categoria": ruta,
        "precio": precio,
        "descripcion": desc,
        "stock": _a_stock(celda("stock")),
        "oculto": _a_bool(celda("oculto")),
        # envío físico (v58). Si la planilla no trae la columna, queda en False
        # (digital): las planillas viejas siguen funcionando igual.
        "requiere_envio": _a_bool(celda("envio")),
    }, None


def analizar_planilla(encabezados, filas, pais=None):
    """
    FUNCIÓN PURA: revisa la planilla ENTERA antes de tocar la base de datos.

    Devuelve un dict con:
      ok            -> bool: ¿se puede importar?
      productos     -> filas válidas, listas para crear
      errores       -> lista de textos, uno por fila mala
      avisos        -> cosas raras que NO frenan (duplicados, precio 0)
      faltantes     -> columnas obligatorias que no están

    La regla: si falta una columna obligatoria, no se importa NADA (el archivo
    está mal armado). Si hay filas malas sueltas, se importan las buenas y se
    reportan las malas — así 3 typos no bloquean 500 productos correctos.
    """
    mapa = mapear_columnas(encabezados)
    faltan = columnas_faltantes(mapa)
    if faltan:
        return {"ok": False, "productos": [], "errores": [], "avisos": [],
                "faltantes": faltan}

    productos, errores, avisos = [], [], []
    if len(filas) > MAX_FILAS_IMPORT:
        avisos.append(f"La planilla tiene {len(filas)} filas; solo se leerán "
                      f"las primeras {MAX_FILAS_IMPORT}.")
        filas = filas[:MAX_FILAS_IMPORT]

    vistos = set()
    for n, fila in enumerate(filas, start=2):   # fila 1 = encabezados
        prod, err = normalizar_fila_import(fila, mapa, n, pais)
        if err:
            errores.append(err)
            continue
        if prod is None:
            continue
        clave = (prod["nombre"].lower(), tuple(c.lower() for c in prod["ruta_categoria"]))
        if clave in vistos:
            avisos.append(f"Fila {n}: «{prod['nombre']}» está repetido en la "
                          f"misma categoría; se creará igual.")
        vistos.add(clave)
        if prod["precio"] == 0:
            avisos.append(f"Fila {n}: «{prod['nombre']}» tiene precio 0, así que "
                          f"quedará OCULTO para los clientes.")
        productos.append(prod)

    return {"ok": bool(productos), "productos": productos, "errores": errores,
            "avisos": avisos, "faltantes": []}


def asegurar_ruta_categoria(s, ruta):
    """
    Crea (o encuentra) la cadena de categorías anidadas y devuelve la hoja.

    ['Agendas', '2026'] -> busca 'Agendas' raíz; si no está, la crea. Después
    busca '2026' colgando de ella; si no está, la crea. Devuelve el id de '2026'.
    Reusa lo que ya existe: importar dos veces no duplica categorías.
    """
    parent_id = None
    for nombre in ruta:
        existente = None
        for c in listar_subcategorias(s, parent_id=parent_id, solo_activas=False):
            if (c.nombre or "").strip().lower() == nombre.strip().lower():
                existente = c
                break
        if existente is None:
            existente = crear_categoria(s, nombre=nombre, parent_id=parent_id)
        parent_id = existente.id
    return parent_id


def importar_productos(s, productos):
    """
    Escribe en la BD las filas ya validadas por analizar_planilla().

    Si un producto con el MISMO nombre ya existe en la MISMA categoría, se
    ACTUALIZA (precio, stock, descripción) en vez de duplicarse. Así el dueño
    puede corregir su Excel y volver a subirlo para actualizar precios en masa,
    que es exactamente lo que va a querer hacer.

    Devuelve {"creados": n, "actualizados": n, "categorias_nuevas": n}.
    """
    cats_antes = len(listar_categorias(s, solo_activas=False))
    creados = actualizados = 0

    for p in productos:
        cat_id = asegurar_ruta_categoria(s, p["ruta_categoria"])
        existente = None
        for viejo in listar_productos(s, cat_id, solo_activos=False):
            if (viejo.nombre or "").strip().lower() == p["nombre"].strip().lower():
                existente = viejo
                break

        activo = not p["oculto"]
        envio = bool(p.get("requiere_envio"))
        if existente is not None:
            actualizar_producto(
                s, existente.id, precio_base=p["precio"],
                descripcion=p["descripcion"], stock=p["stock"], activo=activo,
                requiere_envio=envio)
            actualizados += 1
        else:
            nuevo = crear_producto(
                s, categoria_id=cat_id, nombre=p["nombre"],
                precio_base=p["precio"], descripcion=p["descripcion"],
                stock=p["stock"])
            actualizar_producto(s, nuevo.id, requiere_envio=envio,
                                **({} if activo else {"activo": False}))
            creados += 1

    cats_despues = len(listar_categorias(s, solo_activas=False))
    return {"creados": creados, "actualizados": actualizados,
            "categorias_nuevas": max(0, cats_despues - cats_antes)}


def resumen_importacion(analisis, resultado=None):
    """
    FUNCIÓN PURA: arma el texto que ve el dueño en Telegram.
    Separada para poder probar el mensaje sin mandar nada.
    """
    L = []
    if analisis.get("faltantes"):
        L.append("❌ *No pude leer tu planilla.*")
        L.append("")
        L.append("Le faltan estas columnas obligatorias:")
        for c in analisis["faltantes"]:
            L.append(f"  • {c}")
        L.append("")
        L.append("Descarga la plantilla del menú y copia tus datos ahí.")
        return "\n".join(L)

    if resultado is None:
        L.append("📥 *Revisé tu planilla:*")
        L.append("")
        L.append(f"✅ {len(analisis['productos'])} producto(s) listos para importar.")
    else:
        L.append("✅ *Importación lista.*")
        L.append("")
        L.append(f"🆕 Creados: {resultado['creados']}")
        L.append(f"🔄 Actualizados: {resultado['actualizados']}")
        if resultado["categorias_nuevas"]:
            L.append(f"📂 Categorías nuevas: {resultado['categorias_nuevas']}")

    errores = analisis.get("errores") or []
    if errores:
        L.append("")
        L.append(f"⚠️ {len(errores)} fila(s) con problemas (se saltaron):")
        for e in errores[:10]:
            L.append(f"  • {e}")
        if len(errores) > 10:
            L.append(f"  • …y {len(errores) - 10} más.")

    avisos = analisis.get("avisos") or []
    if avisos:
        L.append("")
        L.append("💡 Ojo con esto:")
        for a in avisos[:5]:
            L.append(f"  • {a}")
        if len(avisos) > 5:
            L.append(f"  • …y {len(avisos) - 5} más.")

    return "\n".join(L)


# ============================================================================
# MEMBRESÍA PAGA DE GRUPO (v57)
# ============================================================================
#
# El caso: "paga $10.000 al mes para estar en mi grupo". El bot cobra, deja
# entrar solo al que pagó, y lo saca cuando se le vence.
#
# Mecanismo elegido: SOLICITUD DE INGRESO (join request), no link de un solo
# uso. El dueño pone su grupo en "aprobación requerida"; el bot recibe cada
# solicitud y la aprueba SOLO si esa persona tiene suscripción activa a un plan
# ligado a ese grupo. Ventaja sobre el link de un solo uso: da lo mismo cuántas
# veces se reenvíe el enlace, sin pago no entra nadie. El link de un solo uso se
# lo puede quemar un tercero antes de que el que pagó lo use.
#
# Salida al vencer: kick = ban + unban inmediato. Un ban a secas dejaría al
# cliente con la puerta cerrada para siempre, y si renueva tiene que poder volver.

def get_suscripcion(s, sub_id):
    """Una suscripción concreta por id. None si no existe."""
    return s.get(SuscripcionUsuario, sub_id)


def plan_da_acceso_a_grupo(plan):
    """FUNCIÓN PURA: ¿este plan es una membresía de grupo?"""
    return bool(plan is not None and getattr(plan, "canal_acceso_id", None))


def planes_de_membresia(s, canal_id=None, solo_activos=True):
    """Planes que dan acceso a un grupo. Si se pasa canal_id, solo los de ese grupo."""
    stmt = select(PlanSuscripcion).where(
        PlanSuscripcion.canal_acceso_id.is_not(None))
    if canal_id is not None:
        stmt = stmt.where(PlanSuscripcion.canal_acceso_id == canal_id)
    if solo_activos:
        stmt = stmt.where(PlanSuscripcion.activo.is_(True))
    return list(s.scalars(stmt.order_by(PlanSuscripcion.orden,
                                        PlanSuscripcion.precio)))


def suscripcion_activa_para_canal(s, user_id, canal_id):
    """
    La suscripción ACTIVA y no vencida de este usuario que da acceso a ESE
    grupo, o None. Es la pregunta que se hace el bot cuando alguien toca
    "Solicitar unirse".

    Ojo: se consulta por canal, no "¿tiene alguna suscripción?". Un cliente
    puede estar suscrito al plan del grupo A y no al del grupo B.
    """
    stmt = (select(SuscripcionUsuario)
            .join(PlanSuscripcion,
                  PlanSuscripcion.id == SuscripcionUsuario.plan_id)
            .where(SuscripcionUsuario.user_id == user_id,
                   SuscripcionUsuario.estado == "activa",
                   PlanSuscripcion.canal_acceso_id == canal_id)
            .order_by(SuscripcionUsuario.fecha_vencimiento.desc()))
    for sub in s.scalars(stmt):
        venc = sub.fecha_vencimiento
        if venc is None or _aware(venc) >= _now():
            return sub
        # vencida de verdad: dejarla marcada para que el loop la procese
        sub.estado = "vencida"
        s.commit()
    return None


# --- Decisión de ingreso (función pura: el corazón del control de acceso) ---

INGRESO_APROBAR = "aprobar"
INGRESO_RECHAZAR = "rechazar"
INGRESO_IGNORAR = "ignorar"   # el grupo no es de membresía: no nos metemos
INGRESO_ESPERAR_EDAD = "esperar_edad"
# pagó, pero nunca confirmó ser mayor de 18. La solicitud queda PENDIENTE (no se
# rechaza: rechazarla lo obligaría a pedir entrar de nuevo) y el bot le escribe
# por privado para que confirme. Al confirmar, se le aprueba solo.


def decidir_ingreso(canal_es_de_membresia, tiene_suscripcion_activa,
                    es_admin=False, edad_verificada=True,
                    gate_edad_activo=False):
    """
    FUNCIÓN PURA. Recibe hechos, devuelve qué hacer con la solicitud de ingreso.

    Separada de Telegram a propósito: acá vive la regla de negocio completa y el
    smoke test la puede probar sin bot, sin red y sin grupo real.

    - El grupo no tiene ningún plan ligado -> IGNORAR (que el dueño decida a mano;
      no vamos a rechazar gente de un grupo que no es de pago).
    - Es admin/dueño -> APROBAR siempre (si no, el dueño no puede entrar a su
      propio grupo, que fue un bug real en v53).
    - Tiene suscripción activa -> APROBAR.
    - No tiene -> RECHAZAR.

    v59 — PUERTA DE EDAD (18+):
    El middleware de edad solo corre en chats PRIVADOS. Una solicitud de ingreso
    a un grupo no es un chat privado, así que el gate no la veía: se podía entrar
    al grupo sin haber confirmado nunca la mayoría de edad. En un rubro para
    adultos eso no es aceptable, así que la edad entra como cuarto hecho.

    Solo aplica si el negocio tiene el gate ENCENDIDO (gate_edad_activo). El
    dueño no verificado nunca se auto-bloquea.
    """
    if not canal_es_de_membresia:
        return INGRESO_IGNORAR
    if es_admin:
        return INGRESO_APROBAR
    if not tiene_suscripcion_activa:
        return INGRESO_RECHAZAR
    # pagó. Última puerta: la edad.
    if gate_edad_activo and not edad_verificada:
        return INGRESO_ESPERAR_EDAD
    return INGRESO_APROBAR


def canal_es_de_membresia(s, canal_id):
    """¿Hay al menos un plan ACTIVO que dé acceso a este grupo?"""
    return bool(planes_de_membresia(s, canal_id=canal_id, solo_activos=True))


# --- Otorgar y revocar el acceso ---

def suscripciones_por_otorgar(s):
    """
    Suscripciones ACTIVAS, de planes de membresía, a las que todavía no se les
    mandó el acceso. Devuelve [(sub_id, user_id, canal_id, plan_nombre)].

    Se recorre en el loop en vez de hacerlo solo al aprobar el pago, para que un
    reinicio del bot en el momento justo no deje a un cliente pagado sin acceso.
    """
    stmt = (select(SuscripcionUsuario, PlanSuscripcion)
            .join(PlanSuscripcion,
                  PlanSuscripcion.id == SuscripcionUsuario.plan_id)
            .where(SuscripcionUsuario.estado == "activa",
                   PlanSuscripcion.canal_acceso_id.is_not(None),
                   SuscripcionUsuario.acceso_otorgado.is_(False)))
    out = []
    for sub, plan in s.execute(stmt):
        venc = sub.fecha_vencimiento
        if venc is not None and _aware(venc) < _now():
            continue   # ya venció antes de que alcanzáramos a darle el acceso
        out.append((sub.id, sub.user_id, plan.canal_acceso_id, plan.nombre))
    return out


def suscripciones_por_revocar(s):
    """
    Suscripciones de membresía que YA VENCIERON y a las que todavía no se les
    sacó del grupo. Devuelve [(sub_id, user_id, canal_id, plan_nombre)].

    Incluye las canceladas: si el dueño cancela una suscripción, el cliente
    también tiene que salir del grupo.
    """
    stmt = (select(SuscripcionUsuario, PlanSuscripcion)
            .join(PlanSuscripcion,
                  PlanSuscripcion.id == SuscripcionUsuario.plan_id)
            .where(PlanSuscripcion.canal_acceso_id.is_not(None),
                   SuscripcionUsuario.acceso_otorgado.is_(True),
                   SuscripcionUsuario.acceso_revocado.is_(False)))
    out = []
    ahora = _now()
    for sub, plan in s.execute(stmt):
        vencida_por_fecha = (sub.fecha_vencimiento is not None
                             and _aware(sub.fecha_vencimiento) < ahora)
        cortada = sub.estado in ("vencida", "cancelada")
        if not (vencida_por_fecha or cortada):
            continue
        # RED DE SEGURIDAD: si el cliente renovó, tiene OTRA suscripción activa
        # a este mismo grupo. Sacarlo sería echar a alguien que acaba de pagar.
        if suscripcion_activa_para_canal(s, sub.user_id, plan.canal_acceso_id):
            continue
        out.append((sub.id, sub.user_id, plan.canal_acceso_id, plan.nombre))
    return out


def marcar_acceso_otorgado(s, sub_id):
    sub = s.get(SuscripcionUsuario, sub_id)
    if sub:
        sub.acceso_otorgado = True
        s.commit()
    return sub


# --- v59: solicitudes en espera de confirmación de edad ---

def contar_pedidos_por_revisar(s):
    """
    v59 — Cuántos pedidos están esperando una decisión del dueño.

    Es lo que va en el botón del menú principal: la plata esperando se ve sin
    tener que entrar a buscarla. Cuenta los que ya mandaron comprobante
    (pendiente_pago con comprobante) y los pagados que aún no se entregan.
    """
    return int(s.scalar(
        select(func.count(Pedido.id)).where(
            Pedido.estado.in_(("pendiente_pago", "pago_recibido",
                               "en_preparacion")))) or 0)


def gate_edad_activo(s):
    """
    ¿La verificación de mayoría de edad está encendida para este negocio?
    ON por defecto. Fuente ÚNICA de verdad: la usan el middleware de edad y el
    control de ingreso a los grupos, para que no puedan discrepar entre sí.
    """
    v = (get_config(s, "verificacion_edad", "on") or "on").strip().lower()
    return v not in ("off", "no", "0", "false")


def auto_confirmar_entrega_activo(s):
    """
    v73 — ¿el dueño activó la auto-confirmación de entrega para pedidos
    físicos? OFF por defecto (hay que decidirlo a propósito). Ojo: esto es
    solo el switch DEL DUEÑO — además necesita el permiso feat_autoconfirmar_
    entrega del super admin para tener efecto (se chequea aparte, en
    admin.py/central.py, porque este módulo no tiene acceso a central.db).
    """
    v = (get_config(s, "auto_confirmar_entrega", "off") or "off").strip().lower()
    return v not in ("off", "no", "0", "false")


# ---------- ZONA HORARIA DEL NEGOCIO (v75) ----------
#
# Todo lo programado se guarda en UTC (eso NO cambia: es lo correcto, y evita
# el infierno del horario de verano). Lo que cambia es que el dueño ESCRIBE y
# LEE las horas en SU hora local. Antes tenía que hacer la conversión mental
# ("son las 9 acá, así que pongo 13:00"), que es justo donde la gente se
# equivoca y el mensaje sale a las 5 de la mañana.

# Offsets fijos respecto de UTC. Uso offsets y no zoneinfo a propósito:
# zoneinfo depende de la base de datos de zonas horarias del sistema operativo,
# que en Windows puede no estar (tzdata no viene por defecto) y reventaría en
# la máquina de Álvaro. Costo: no ajusta solo el horario de verano — el dueño
# corrige el offset una vez al año. Es un trade-off consciente.
ZONAS = {
    "CL": ("Chile continental", -4),
    "CL_VERANO": ("Chile (horario de verano)", -3),
    "AR": ("Argentina", -3),
    "MX": ("México (centro)", -6),
    "CO": ("Colombia", -5),
    "PE": ("Perú", -5),
    "ES": ("España peninsular", 1),
    "ES_VERANO": ("España (horario de verano)", 2),
    "US_ET": ("EEUU (este / Miami, NY)", -5),
    "US_CT": ("EEUU (centro)", -6),
    "US_PT": ("EEUU (pacífico / LA)", -8),
    "UY": ("Uruguay", -3),
    "PY": ("Paraguay", -4),
    "BO": ("Bolivia", -4),
    "EC": ("Ecuador", -5),
    "VE": ("Venezuela", -4),
    "CR": ("Costa Rica", -6),
    "GT": ("Guatemala", -6),
    "PA": ("Panamá", -5),
    "DO": ("Rep. Dominicana", -4),
    "UTC": ("UTC (sin desfase)", 0),
}

# Qué zona proponerle a cada país al elegirlo (el dueño la puede cambiar).
ZONA_SUGERIDA = {
    "CL": "CL", "AR": "AR", "MX": "MX", "CO": "CO", "PE": "PE", "ES": "ES",
    "US": "US_ET", "UY": "UY", "PY": "PY", "BO": "BO", "EC": "EC", "VE": "VE",
    "CR": "CR", "GT": "GT", "PA": "PA", "DO": "DO", "HN": "GT", "NI": "GT",
    "SV": "GT", "PR": "DO", "CU": "US_ET",
}

ZONA_DEFAULT = "UTC"   # los negocios que ya existían seguían pensando en UTC


def zona_negocio(s):
    """Clave de zona horaria del negocio. Default UTC (compatibilidad)."""
    v = (get_config(s, "zona_horaria", "") or "").strip().upper()
    return v if v in ZONAS else ZONA_DEFAULT


def set_zona_negocio(s, clave):
    c = (clave or "").strip().upper()
    if c not in ZONAS:
        return None
    set_config(s, "zona_horaria", c)
    return c


def offset_zona(s):
    """Horas de desfase respecto de UTC (ej: Chile = -4)."""
    return ZONAS[zona_negocio(s)][1]


def local_a_utc(dt_local, offset):
    """
    El dueño escribió una hora en SU reloj -> la pasamos a UTC para guardarla.
    Chile (-4): escribe 09:00 -> se guarda 13:00 UTC.
    """
    from datetime import timedelta, timezone as _tz
    return (dt_local - timedelta(hours=offset)).replace(tzinfo=_tz.utc)


def utc_a_local(dt_utc, offset):
    """
    Al revés: una fecha guardada en UTC -> cómo la ve el dueño en su reloj.
    Chile (-4): 13:00 UTC -> le mostramos 09:00.
    """
    from datetime import timedelta
    return _aware(dt_utc) + timedelta(hours=offset)


def etiqueta_zona(s):
    """Ej: 'Chile continental (UTC-4)', para mostrar en pantalla."""
    clave = zona_negocio(s)
    nombre, off = ZONAS[clave]
    if off == 0:
        return nombre
    return f"{nombre} (UTC{off:+d})"


# ---------- PAÍS Y MONEDA DEL NEGOCIO (v74) ----------
#
# El país define la moneda, el símbolo, el formato y —lo importante— si la
# moneda tiene centavos. Ver bot/moneda.py para la regla de almacenamiento.
# Un negocio sin país configurado es uno de los que ya existían: Chile.

def pais_configurado(s):
    """
    v76 — ¿el dueño ELIGIÓ un país, o solo estamos asumiendo Chile por defecto?

    La diferencia importa: pais_negocio() devuelve "CL" cuando no hay nada
    guardado (así las BDs viejas siguen andando sin migrar). Pero eso hacía que
    el onboarding mostrara "✅ Chile" y a la vez marcara el paso como pendiente,
    y al tocar Chile no guardaba nada porque "ya estabas en CL". Loop infinito:
    el paso no se completaba nunca. Reportado por Álvaro.
    """
    from ..moneda import PAISES
    return (get_config(s, "pais", "") or "").strip().upper() in PAISES


def pais_negocio(s):
    """Código de país del negocio ('CL', 'MX', 'US'...). Default: Chile."""
    from ..moneda import PAIS_DEFAULT, PAISES
    v = (get_config(s, "pais", "") or "").strip().upper()
    return v if v in PAISES else PAIS_DEFAULT


def set_pais_negocio(s, codigo):
    """
    Fija el país SIN tocar los precios. Solo para el alta inicial, cuando el
    negocio todavía no tiene nada cargado. Para cambiarlo después, usar
    cambiar_pais(), que además reescala.
    """
    from ..moneda import PAISES
    cod = (codigo or "").strip().upper()
    if cod not in PAISES:
        return None
    set_config(s, "pais", cod)
    return cod


def _columnas_de_plata(s):
    """
    Todas las filas que guardan un monto, para poder reescalarlas juntas cuando
    cambia la cantidad de decimales de la moneda. Si algún día se agrega una
    tabla con precios, VA ACÁ o los precios de ese negocio se van a desfigurar
    al cambiar de país.
    """
    filas = []
    for p in s.query(Producto).all():
        filas.append((p, "precio_base"))
    for v in s.query(Variante).all():
        filas.append((v, "precio_adicional"))
    for pl in s.query(PlanSuscripcion).all():
        filas.append((pl, "precio"))
    for c in s.query(Cupon).all():
        if (c.tipo or "") == "monto":   # los de porcentaje NO son plata
            filas.append((c, "valor"))
    # pedidos históricos: se reescalan también, si no el historial se ve roto
    for pe in s.query(Pedido).all():
        filas.append((pe, "precio_total"))
    for pi in s.query(PedidoItem).all():
        filas.append((pi, "precio_unitario"))
        filas.append((pi, "subtotal"))
    return filas


def cambiar_pais(s, codigo_nuevo):
    """
    Cambia el país del negocio y, si la moneda nueva tiene distinta cantidad de
    decimales, REESCALA todos los precios guardados para que el número que el
    dueño ve no cambie solo.

    Devuelve dict: {ok, pais_viejo, pais_nuevo, reescalados, perdio_centavos}

    perdio_centavos=True cuando se pasa de una moneda CON centavos a una SIN
    ellos: los centavos se truncan y no vuelven. Hay que avisarlo.

    NO convierte tasas de cambio. Ver la nota gorda en bot/moneda.py.
    """
    from .. import moneda as M
    nuevo = (codigo_nuevo or "").strip().upper()
    if nuevo not in M.PAISES:
        return {"ok": False, "pais_viejo": None, "pais_nuevo": None,
                "reescalados": 0, "perdio_centavos": False}

    viejo = pais_negocio(s)
    if viejo == nuevo:
        # v76 — OJO: aunque el país "no cambie", puede que nunca se haya
        # GUARDADO (pais_negocio() devuelve CL por defecto). Si salíamos de acá
        # sin escribir, el onboarding seguía pidiendo el país para siempre.
        # Se guarda igual: elegir Chile explícitamente tiene que dejar marca.
        set_config(s, "pais", nuevo)
        s.commit()
        return {"ok": True, "pais_viejo": viejo, "pais_nuevo": nuevo,
                "reescalados": 0, "perdio_centavos": False}

    dv, dn = M.decimales(viejo), M.decimales(nuevo)
    reescalados = 0
    if dv != dn:
        for obj, campo in _columnas_de_plata(s):
            actual = getattr(obj, campo, None) or 0
            if actual:
                setattr(obj, campo, M.reescalar(actual, viejo, nuevo))
                reescalados += 1
        # los snapshots de items dentro del pedido (items_json) también guardan
        # plata: si no se tocan, el detalle del pedido muestra otra cosa que el
        # total. Se reescalan igual.
        #
        # OJO: SQLAlchemy NO detecta mutaciones IN PLACE de una columna JSON
        # (compara contra el objeto cargado, que es el mismo que estás mutando,
        # así que "no cambió nada" y el commit lo ignora en silencio). Hay que
        # construir dicts NUEVOS para que el cambio se persista de verdad.
        for pe in s.query(Pedido).all():
            items = pe.items_json or []
            if not items:
                continue
            nuevos, cambio = [], False
            for it in items:
                nuevo_it = dict(it)
                for k in ("precio_unitario", "subtotal"):
                    if nuevo_it.get(k):
                        nuevo_it[k] = M.reescalar(nuevo_it[k], viejo, nuevo)
                        cambio = True
                nuevos.append(nuevo_it)
            if cambio:
                pe.items_json = nuevos
                reescalados += 1

    set_config(s, "pais", nuevo)
    s.commit()
    return {"ok": True, "pais_viejo": viejo, "pais_nuevo": nuevo,
            "reescalados": reescalados,
            "perdio_centavos": dv > dn}


def guardar_solicitud_pendiente(s, user_id, chat_id, canal_id=None):
    """
    Deja anotado que este usuario pidió entrar al grupo pero le falta confirmar
    la edad. Si ya había una sin resolver para el mismo grupo, no la duplica.
    """
    ya = s.scalar(
        select(SolicitudPendiente).where(
            SolicitudPendiente.user_id == user_id,
            SolicitudPendiente.chat_id == str(chat_id),
            SolicitudPendiente.resuelta.is_(False)))
    if ya:
        return ya
    sp = SolicitudPendiente(user_id=user_id, chat_id=str(chat_id),
                            canal_id=canal_id)
    s.add(sp)
    s.commit()
    return sp


def solicitudes_pendientes_de(s, user_id):
    """Solicitudes sin resolver de este usuario. [(id, chat_id, canal_id)]."""
    filas = s.scalars(
        select(SolicitudPendiente).where(
            SolicitudPendiente.user_id == user_id,
            SolicitudPendiente.resuelta.is_(False))).all()
    return [(sp.id, sp.chat_id, sp.canal_id) for sp in filas]


def marcar_solicitud_resuelta(s, solicitud_id):
    sp = s.get(SolicitudPendiente, solicitud_id)
    if sp:
        sp.resuelta = True
        s.commit()
    return sp


def marcar_acceso_revocado(s, sub_id):
    sub = s.get(SuscripcionUsuario, sub_id)
    if sub:
        sub.acceso_revocado = True
        s.commit()
    return sub


def reabrir_acceso(s, sub_id):
    """
    Al RENOVAR: la suscripción vuelve a estar activa, así que hay que poder
    darle el acceso de nuevo (y que el loop no la considere revocada).
    """
    sub = s.get(SuscripcionUsuario, sub_id)
    if sub:
        sub.acceso_otorgado = False
        sub.acceso_revocado = False
        s.commit()
    return sub


def texto_acceso_otorgado(plan_nombre, nombre_grupo, vence_en):
    """FUNCIÓN PURA: el mensaje que recibe el cliente cuando le abren la puerta."""
    return (
        f"✅ *Tu acceso está listo*\n\n"
        f"Plan: {plan_nombre}\n"
        f"Grupo: {nombre_grupo}\n"
        f"Válido hasta: {vence_en}\n\n"
        f"Toca el enlace de abajo y pide unirte. Tu solicitud se aprueba sola.\n\n"
        f"⚠️ El enlace es solo tuyo: si alguien más lo usa, no lo van a dejar "
        f"entrar (se valida contra tu pago).")


def texto_acceso_revocado(plan_nombre, nombre_grupo):
    """FUNCIÓN PURA: el mensaje al cliente cuando se le acaba y sale del grupo."""
    return (
        f"⏳ *Tu acceso terminó*\n\n"
        f"Plan: {plan_nombre}\n"
        f"Grupo: {nombre_grupo}\n\n"
        f"Ya no estás en el grupo, pero puedes volver cuando quieras: renueva "
        f"tu suscripción y te reabrimos la puerta al instante.")


# ============================================================================
# ENVÍO FÍSICO (v58)
# ============================================================================
#
# PapelArte no solo vende digital: las agendas son físicas y hay que mandarlas.
# Un producto marcado como tangible hace que el bot pida la dirección ANTES de
# mostrar los datos de pago (el cliente tiene derecho a saber a dónde le llega
# la cosa antes de transferir). La dirección queda en el pedido y el dueño la ve
# en el panel.
#
# No hace falta ninguna tabla ni columna nueva en Pedido: datos_cliente ya es un
# JSON (hoy lleva nombre/email/telefono/cupon) y la dirección entra ahí.

def carrito_requiere_envio(s, carrito):
    """
    ¿El carrito tiene AL MENOS UN producto tangible?

    Basta uno: si compra una agenda física y un curso digital, igual hay que
    pedirle la dirección. Carrito vacío o sin ids -> False.
    """
    if not carrito:
        return False
    ids = [c.get("producto_id") for c in carrito if c.get("producto_id")]
    if not ids:
        return False
    stmt = select(Producto.requiere_envio).where(Producto.id.in_(ids))
    return any(bool(x) for x in s.scalars(stmt))


MIN_DIRECCION = 10
MAX_DIRECCION = 300


def validar_direccion(texto):
    """
    FUNCIÓN PURA: (valida: bool, error: str|None).

    El mínimo de 10 caracteres es para filtrar basura tipo "asd" o "casa": una
    dirección chilena de verdad ("Av. Siempre Viva 742, Padre Hurtado") nunca
    baja de ahí, y un pedido con dirección basura es un pedido perdido.
    """
    if texto is None:
        return False, "La dirección no puede estar vacía."
    t = str(texto).strip()
    if not t:
        return False, "La dirección no puede estar vacía."
    if len(t) < MIN_DIRECCION:
        return False, ("Esa dirección es muy corta. Escribe calle, número, "
                       "depto/casa y comuna.")
    if len(t) > MAX_DIRECCION:
        return False, (f"Esa dirección es muy larga (máximo {MAX_DIRECCION} "
                       f"caracteres). Resúmela un poco.")
    return True, None


def formato_direccion_para_pedido(texto):
    """FUNCIÓN PURA: limpia la dirección para guardarla."""
    return str(texto).strip() if texto else None


# ==========================================================================
# v83 — BANCO DE FOTOS (el dueño carga, la IA publica de a poco)
# ==========================================================================

# v92 — Etiquetas/momentos predefinidos para las fotos del banco. El dueño elige
# una de estas (o escribe la suya, libre). Las 4 primeras tienen franja horaria:
# sirven para que la publicación calce con la hora real (foto de "buenos días" a
# la mañana). Las 2 últimas (casual/especial) no atan a una hora: salen cuando
# toque. Cada tupla: (clave, etiqueta_visible, rango_horas_o_None).
ETIQUETAS_FOTO = [
    ("buenos_dias", "🌅 Buenos días", (5, 11)),
    ("almuerzo",    "🍽️ Almuerzo",   (11, 15)),
    ("tarde",       "☀️ Tarde",      (15, 19)),
    ("noche",       "🌙 Noche",      (19, 5)),   # cruza la medianoche
    ("casual",      "😊 Casual",     None),
    ("especial",    "✨ Especial",   None),
]


def etiqueta_foto_valida(clave):
    """¿`clave` es una de las etiquetas predefinidas?"""
    return any(k == clave for k, _, _ in ETIQUETAS_FOTO)


def etiqueta_foto_label(clave):
    """Nombre visible (con emoji) de una etiqueta; la clave cruda si es libre."""
    if not clave:
        return "sin etiqueta"
    for k, label, _ in ETIQUETAS_FOTO:
        if k == clave:
            return label
    return clave


def etiqueta_foto_por_hora(hora):
    """FUNCIÓN PURA: qué momento del día corresponde a una hora local (0-23).

    Se usa para la alternancia: cuando toca publicar una foto, se prefiere una
    del momento que calza con la hora real. Devuelve siempre una clave válida
    (cae en 'casual' si la hora no entra en ninguna franja, que no pasa hoy).
    """
    h = int(hora) % 24
    for clave, _, rango in ETIQUETAS_FOTO:
        if rango is None:
            continue
        ini, fin = rango
        if ini < fin:
            if ini <= h < fin:
                return clave
        else:  # franja que cruza la medianoche (ej: noche 19->5)
            if h >= ini or h < fin:
                return clave
    return "casual"


def agregar_foto_banco(s, file_id, tipo="foto", canal_id=None, contexto=None,
                       caption_fijo=None, orden=0, etiqueta=None):
    """Suma una foto al banco. El binario NO se guarda: solo el file_id."""
    if not file_id:
        return None
    f = FotoBanco(file_id=file_id, tipo=tipo, canal_id=canal_id,
                  contexto=(contexto or None), caption_fijo=(caption_fijo or None),
                  orden=orden or 0, etiqueta=(etiqueta or None))
    s.add(f)
    s.commit()
    s.refresh(f)
    return f


def get_foto_banco(s, foto_id):
    return s.get(FotoBanco, foto_id)


def listar_fotos_banco(s, canal_id=None, solo_activas=True, solo_pendientes=False):
    q = s.query(FotoBanco)
    if solo_activas:
        q = q.filter(FotoBanco.activa.is_(True))
    if canal_id is not None:
        q = q.filter(FotoBanco.canal_id == canal_id)
    if solo_pendientes:
        q = q.filter(FotoBanco.publicada.is_(False))
    return q.order_by(FotoBanco.orden, FotoBanco.id).all()


def contar_fotos_banco(s, canal_id=None):
    """Devuelve (total_activas, pendientes_por_publicar)."""
    base = s.query(FotoBanco).filter(FotoBanco.activa.is_(True))
    if canal_id is not None:
        base = base.filter(FotoBanco.canal_id == canal_id)
    total = base.count()
    pend = base.filter(FotoBanco.publicada.is_(False)).count()
    return total, pend


def fotos_sin_etiqueta(s, solo_activas=True):
    """v92 — IDs de fotos del banco que aún NO tienen momento/etiqueta, para el
    flujo de clasificación con IA. Orden estable por id."""
    q = s.query(FotoBanco.id).filter(
        (FotoBanco.etiqueta.is_(None)) | (FotoBanco.etiqueta == ""))
    if solo_activas:
        q = q.filter(FotoBanco.activa.is_(True))
    return [row[0] for row in q.order_by(FotoBanco.id).all()]


def actualizar_foto_banco(s, foto_id, **campos):
    f = s.get(FotoBanco, foto_id)
    if not f:
        return None
    for k, v in campos.items():
        if hasattr(f, k):
            setattr(f, k, v)
    s.commit()
    return f


def borrar_foto_banco(s, foto_id):
    """Soft-delete: la foto deja de salir, pero no se destruye el registro."""
    f = s.get(FotoBanco, foto_id)
    if not f:
        return False
    f.activa = False
    s.commit()
    return True


def proxima_foto_banco(s, canal_id=None, reciclar=True, etiqueta=None):
    """
    Elige la SIGUIENTE foto a publicar.

    Regla: primero las que nunca se publicaron (en su `orden`). Si ya se
    publicaron todas y `reciclar` está encendido, vuelve a empezar eligiendo
    la MENOS publicada — así el feed no repite siempre la misma.

    v92 — `etiqueta`: si se pide un momento (ej: 'buenos_dias'), se PREFIERE una
    foto de ese momento; si no hay ninguna con esa etiqueta, se cae al flujo
    normal para no dejar el canal mudo por no tener foto del momento exacto.

    Devuelve None si el banco está vacío (o agotado y sin reciclar).
    """
    base = s.query(FotoBanco).filter(FotoBanco.activa.is_(True))
    if canal_id is not None:
        base = base.filter(FotoBanco.canal_id == canal_id)

    # v92 — preferir una foto pendiente DEL momento pedido
    if etiqueta:
        pref = (base.filter(FotoBanco.publicada.is_(False),
                            FotoBanco.etiqueta == etiqueta)
                    .order_by(FotoBanco.orden, FotoBanco.id).first())
        if pref:
            return pref

    pendiente = (base.filter(FotoBanco.publicada.is_(False))
                     .order_by(FotoBanco.orden, FotoBanco.id).first())
    if pendiente:
        return pendiente
    if not reciclar:
        return None
    # v92 — al reciclar, si se pidió un momento, preferir la menos publicada de
    # ese momento antes de caer a cualquiera.
    if etiqueta:
        pref_rec = (base.filter(FotoBanco.etiqueta == etiqueta)
                        .order_by(FotoBanco.veces_publicada,
                                  FotoBanco.fecha_publicada,
                                  FotoBanco.id).first())
        if pref_rec:
            return pref_rec
    return (base.order_by(FotoBanco.veces_publicada,
                          FotoBanco.fecha_publicada,
                          FotoBanco.id).first())


def marcar_foto_publicada(s, foto_id, caption=None):
    f = s.get(FotoBanco, foto_id)
    if not f:
        return None
    f.publicada = True
    f.veces_publicada = (f.veces_publicada or 0) + 1
    f.fecha_publicada = datetime.now(timezone.utc)
    if caption:
        f.caption_generado = caption
    s.commit()
    return f


# ==========================================================================
# v83 — FECHAS CLAVE (para que la IA sepa qué se viene: Día del Padre, etc.)
# ==========================================================================

def crear_fecha_clave(s, nombre, dia, mes, dias_antes=14, enfasis=None):
    if not nombre or not (1 <= int(mes) <= 12) or not (1 <= int(dia) <= 31):
        return None
    fc = FechaClave(nombre=nombre.strip(), dia=int(dia), mes=int(mes),
                    dias_antes=int(dias_antes or 14),
                    enfasis=(enfasis or None))
    s.add(fc)
    s.commit()
    s.refresh(fc)
    return fc


def listar_fechas_clave(s, solo_activas=True):
    q = s.query(FechaClave)
    if solo_activas:
        q = q.filter(FechaClave.activa.is_(True))
    return q.order_by(FechaClave.mes, FechaClave.dia).all()


def borrar_fecha_clave(s, fecha_id):
    fc = s.get(FechaClave, fecha_id)
    if not fc:
        return False
    s.delete(fc)
    s.commit()
    return True


def dias_hasta(dia, mes, hoy=None):
    """
    FUNCIÓN PURA: cuántos días faltan para el próximo dia/mes.

    Sin año: si la fecha de este año YA pasó, mira la del año que viene. Por eso
    nunca devuelve negativo. El 29/2 en año no bisiesto se corre al 1/3.
    """
    from datetime import date
    hoy = hoy or datetime.now(timezone.utc).date()

    def _mk(anio):
        try:
            return date(anio, mes, dia)
        except ValueError:
            return date(anio, 3, 1)   # 29/2 en año no bisiesto

    prox = _mk(hoy.year)
    if prox < hoy:
        prox = _mk(hoy.year + 1)
    return (prox - hoy).days


def fechas_clave_cercanas(s, hoy=None):
    """
    Las fechas clave que están DENTRO de su ventana de aviso (dias_antes).

    Esto es lo que hace la IA "multirubro": no sabe sola que a PapelArte le
    importa el Día del Padre. El dueño lo declara y acá se le sopla a la IA
    cuando corresponde. Devuelve [(nombre, dias_restantes, enfasis), ...],
    lo más cercano primero.
    """
    out = []
    for fc in listar_fechas_clave(s, solo_activas=True):
        d = dias_hasta(fc.dia, fc.mes, hoy)
        if d <= (fc.dias_antes or 14):
            out.append((fc.nombre, d, fc.enfasis))
    out.sort(key=lambda x: x[1])
    return out


# ==========================================================================
# v84 — CATÁLOGO DE MODELOS DE IA (con botones, no escribiendo a ciegas)
# ==========================================================================

# El admin no tiene por qué saber qué modelos existen ni cuáles ven imágenes.
# Acá están los que sirven, con qué hacen y qué no. `costo` es referencial
# (USD por 1M de tokens de salida) y el superadmin decide si el admin lo ve.
MODELOS_IA = {
    "gpt-4o-mini": {
        "id": "openai/gpt-4o-mini",
        "nombre": "GPT-4o mini",
        "desc": "Rápido, barato y ve imágenes. El recomendado para empezar.",
        "vision": True,
        "sin_censura": False,
        "costo": 0.60,
    },
    "gpt-4o": {
        "id": "openai/gpt-4o",
        "nombre": "GPT-4o",
        "desc": "Más potente y también ve imágenes, pero cuesta bastante más.",
        "vision": True,
        "sin_censura": False,
        "costo": 10.0,
    },
    "gemini": {
        "id": "google/gemini-flash-1.5",
        "nombre": "Gemini Flash",
        "desc": "Muy rápido y ve imágenes. Buena alternativa barata.",
        "vision": True,
        "sin_censura": False,
        "costo": 0.30,
    },
    "claude": {
        "id": "anthropic/claude-3.5-haiku",
        "nombre": "Claude Haiku",
        "desc": "Escribe muy bien y ve imágenes. Precio intermedio.",
        "vision": True,
        "sin_censura": False,
        "costo": 4.0,
    },
    "dolphin": {
        "id": "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
        "nombre": "Dolphin (sin censura)",
        "desc": "Sin filtros de contenido. NO ve imágenes y es más lento. "
                "Gratis, pero puede tirar 429 si la cuenta no tiene crédito.",
        "vision": False,
        "sin_censura": True,
        "costo": 0.0,
    },
    "llama": {
        "id": "meta-llama/llama-3.1-8b-instruct",
        "nombre": "Llama 3.1",
        "desc": "Barato y liviano. NO ve imágenes.",
        "vision": False,
        "sin_censura": False,
        "costo": 0.05,
    },
}

CFG_MODELOS_CUSTOM = "ia_modelos_custom"   # JSON con los que agregó el dueño
CFG_MOSTRAR_COSTOS = "ia_mostrar_costos"   # lo controla el SUPERADMIN


def listar_modelos_custom(s):
    """Modelos que el dueño pegó a mano. Quedan guardados para siempre."""
    import json
    crudo = get_config(s, CFG_MODELOS_CUSTOM, "") or ""
    if not crudo:
        return {}
    try:
        d = json.loads(crudo)
        return d if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


def agregar_modelo_custom(s, clave, model_id, desc=None, vision=False):
    """
    Guarda un modelo nuevo pegado por el dueño.

    Se persiste como JSON en `config`. OJO: SQLAlchemy no detecta mutaciones
    in-place de un dict, así que se reescribe el valor entero (bug conocido del
    proyecto).
    """
    import json
    clave = (clave or "").strip().lower().replace(" ", "-")
    model_id = (model_id or "").strip()
    if not clave or not model_id or "/" not in model_id:
        return None      # un ID de OpenRouter SIEMPRE lleva "/"
    if clave in MODELOS_IA:
        return None      # no pisar los de fábrica
    actuales = listar_modelos_custom(s)
    actuales[clave] = {
        "id": model_id,
        "nombre": clave,
        "desc": (desc or "Modelo agregado por ti."),
        "vision": bool(vision),
        "sin_censura": False,
        "costo": None,   # desconocido: no inventamos un precio
        "custom": True,
    }
    set_config(s, CFG_MODELOS_CUSTOM, json.dumps(actuales, ensure_ascii=False))
    return actuales[clave]


def borrar_modelo_custom(s, clave):
    import json
    actuales = listar_modelos_custom(s)
    if clave not in actuales:
        return False
    actuales.pop(clave)
    set_config(s, CFG_MODELOS_CUSTOM, json.dumps(actuales, ensure_ascii=False))
    return True


def catalogo_modelos(s):
    """Los de fábrica + los que agregó el dueño, todo junto."""
    cat = dict(MODELOS_IA)
    cat.update(listar_modelos_custom(s))
    return cat


def info_modelo(s, clave):
    """Ficha de un modelo por su alias. None si no existe."""
    if not clave:
        return None
    return catalogo_modelos(s).get(str(clave).strip().lower())


def modelo_id_real(s, clave):
    """
    Alias -> ID que OpenRouter entiende de verdad ("x-ai/grok-2").

    v84 — ESTO ES CRÍTICO. `ia_bridge.resolver_modelo()` solo conoce el mapa
    HARDCODEADO del código: no puede saber nada de los modelos que el dueño
    agregó desde Telegram (viven en la BD). Sin esta traducción, al publicar se
    le mandaba a OpenRouter el alias pelado ("grok"), que NO es un ID válido
    (les falta la barra) -> 400, el canal se quedaba mudo y sin explicación.
    La feature de agregar modelos habría sido puramente decorativa.
    """
    if not clave:
        return None
    info = info_modelo(s, clave)
    if info and info.get("id"):
        return info["id"]
    return clave   # ya venía como ID completo, o no existe: que OpenRouter opine


def costos_visibles(s):
    """¿El admin puede ver los costos? Lo decide el SUPERADMIN."""
    return get_config(s, CFG_MOSTRAR_COSTOS, "1") == "1"
