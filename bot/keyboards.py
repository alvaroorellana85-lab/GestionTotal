"""Constructores de teclados inline. Se alimentan de repo.py."""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup


from .moneda import fmt as _fmt_moneda, PAIS_DEFAULT


def fmt_clp(n, pais=PAIS_DEFAULT):
    """
    Formatea plata para mostrar. El nombre quedó de cuando esto solo servía
    para pesos chilenos (v74 lo abrió a toda Latinoamérica + España + EEUU);
    se mantiene para no romper los ~47 puntos que ya lo llaman.

    `n` es SIEMPRE un entero en la unidad mínima de la moneda del negocio
    (pesos en CLP, centavos en USD/EUR/MXN...). Ver bot/moneda.py.

    Sin país -> Chile, que es como se comportaba antes de la v74.
    """
    return _fmt_moneda(n, pais)


# --- Teclado persistente ---
# La barra de botones se arma con los botones que el dueño crea en /admin.
# Si no hay ninguno, la barra queda vacía (se oculta). 0..N botones, libre.

# Acciones disponibles para un botón, con su texto sugerido por defecto.
ACCIONES_BOTON = {
    "abrir_menu":      "🏠 Menú principal",
    "ver_carrito":     "🛒 Ver carrito",
    "mi_pedido":       "📋 Mi pedido",
    "asesor":          "💬 Hablar con asesor",
    "suscripciones":   "⭐ Suscripciones",
    "chat_ia":         "💬 Entrar al chat",
    "abrir_categoria": "📁 Categoría",
    "abrir_url":       "🔗 Abrir enlace (web, WhatsApp, Telegram…)",
}


def kb_persistente(botones=None):
    """
    botones: lista de objetos Boton (de repo.listar_botones). Cada uno aporta
    su .texto. Si la lista está vacía o es None, se oculta la barra por completo.

    Los botones de acción "abrir_url" NO se ponen en la barra persistente:
    Telegram no permite URLs en ReplyKeyboardMarkup. Esos se muestran aparte
    como teclado inline (ver kb_enlaces_inline).
    """
    etiquetas = []
    for b in (botones or []):
        if not (b.texto and b.texto.strip()):
            continue
        # los enlaces solo van en la barra si el dueño lo eligió así
        if getattr(b, "accion", None) == "abrir_url" and not getattr(b, "enlace_en_barra", False):
            continue
        etiquetas.append(b.texto.strip())
    if not etiquetas:
        # ReplyKeyboardRemove sería ideal, pero para mantener la firma simple
        # devolvemos None y el handler decide no adjuntar teclado.
        return None
    filas = [etiquetas[i:i + 2] for i in range(0, len(etiquetas), 2)]
    return ReplyKeyboardMarkup(filas, resize_keyboard=True)


def kb_enlaces_inline(botones=None):
    """
    Teclado inline con los botones de acción "abrir_url" (enlaces clickeables).
    Devuelve None si no hay ninguno. Telegram abre estos enlaces directamente.
    """
    filas = []
    for b in (botones or []):
        if (getattr(b, "accion", None) == "abrir_url" and b.url and b.texto
                and not getattr(b, "enlace_en_barra", False)):
            filas.append([InlineKeyboardButton(b.texto.strip(), url=b.url.strip())])
    return InlineKeyboardMarkup(filas) if filas else None


# --- Menú de categorías ---
def kb_menu_categorias(categorias):
    filas = []
    for c in categorias:
        filas.append([InlineKeyboardButton(
            f"{c.emoji} {c.nombre}", callback_data=f"cat:{c.id}")])
    if not filas:
        filas.append([InlineKeyboardButton("(sin categorías aún)", callback_data="noop")])
    return InlineKeyboardMarkup(filas)


# --- Nivel del árbol: subcategorías + productos juntos ---
def kb_nivel(subcategorias, productos, parent_id=None, pais=PAIS_DEFAULT):
    """
    Muestra las subcategorías (con 📁) y los productos (con precio) de un nivel.
    parent_id: si no es None, agrega botón para subir al nivel de arriba.
    """
    filas = []
    for c in subcategorias:
        filas.append([InlineKeyboardButton(
            f"{c.emoji} {c.nombre}", callback_data=f"cat:{c.id}")])
    for p in productos:
        etiqueta = (f"🛒 {p.nombre} - {fmt_clp(p.precio_base, pais)}" if p.precio_base
                    else f"🛒 {p.nombre}")
        filas.append([InlineKeyboardButton(etiqueta, callback_data=f"prod:{p.id}")])
    if not subcategorias and not productos:
        filas.append([InlineKeyboardButton("(vacío por ahora)", callback_data="noop")])
    # navegación
    if parent_id is not None:
        filas.append([InlineKeyboardButton("⬆️ Subir", callback_data=f"cat:{parent_id}")])
    filas.append([InlineKeyboardButton("🏠 Menú principal", callback_data="menu")])
    return InlineKeyboardMarkup(filas)


# --- Productos dentro de una categoría (compat, ya no se usa directo) ---
def kb_productos(productos, pais=PAIS_DEFAULT):
    filas = []
    for p in productos:
        etiqueta = f"{p.nombre} - {fmt_clp(p.precio_base, pais)}"
        filas.append([InlineKeyboardButton(etiqueta, callback_data=f"prod:{p.id}")])
    filas.append([InlineKeyboardButton("← Volver al menú", callback_data="menu")])
    return InlineKeyboardMarkup(filas)


# --- Variantes de un producto ---
def kb_variantes(variantes, seleccion_actual=None, pais=PAIS_DEFAULT):
    filas = []
    for v in variantes:
        marca = "✅ " if seleccion_actual == v.id else ""
        extra = f" (+{fmt_clp(v.precio_adicional, pais)})" if v.precio_adicional else ""
        filas.append([InlineKeyboardButton(
            f"{marca}{v.valor}{extra}", callback_data=f"var:{v.id}")])
    filas.append([InlineKeyboardButton("← Volver", callback_data="menu")])
    return InlineKeyboardMarkup(filas)


# --- Tras elegir producto/variante: cantidad ---
def kb_cantidad():
    filas = [
        [InlineKeyboardButton("1", callback_data="qty:1"),
         InlineKeyboardButton("2", callback_data="qty:2"),
         InlineKeyboardButton("3", callback_data="qty:3")],
        [InlineKeyboardButton("4", callback_data="qty:4"),
         InlineKeyboardButton("5", callback_data="qty:5"),
         InlineKeyboardButton("Otra…", callback_data="qty:custom")],
    ]
    return InlineKeyboardMarkup(filas)


# --- Después de agregar al carrito ---
def kb_post_agregar(categoria_id=None):
    # v81 — ⚡ PAGAR AHORA primero. Antes, después de agregar algo, la única
    # salida hacia adelante era "Ver carrito" y recién ahí aparecía "Pagar":
    # dos pantallas entre el cliente y la plata. En venta de contenido eso es
    # justo donde se enfría y se va. Ahora paga de una.
    filas = [
        [InlineKeyboardButton("⚡ Pagar ahora", callback_data="pagar")],
        [InlineKeyboardButton("🛒 Ver carrito", callback_data="carrito")],
    ]
    # v67 — volver a la MISMA categoría, no al menú principal: si estaba viendo
    # videos y agregó uno, quiere seguir viendo videos.
    if categoria_id:
        filas.append([InlineKeyboardButton(
            "← Seguir viendo", callback_data=f"cat:{categoria_id}")])
    filas.append([InlineKeyboardButton("🏠 Menú principal", callback_data="menu")])
    return InlineKeyboardMarkup(filas)


# --- Carrito ---
def kb_carrito(vacio=False, items=None):
    """
    v67 — ahora cada ítem trae su propio 🗑️. Antes solo existía "vaciar TODO":
    si te equivocabas en un producto, tenías que tirar el carro entero y volver
    a armarlo. `items` es la lista del carrito (para poner un botón por línea).
    """
    if vacio:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Ir al menú", callback_data="menu")]
        ])
    filas = []
    for i, it in enumerate(items or []):
        nombre = it.get("nombre", "producto")
        if len(nombre) > 22:
            nombre = nombre[:21] + "…"
        cant = it.get("cantidad", 1)
        filas.append([InlineKeyboardButton(
            f"🗑️ Quitar {nombre}" + (f" (x{cant})" if cant > 1 else ""),
            callback_data=f"quitar:{i}")])
    filas += [
        [InlineKeyboardButton("💳 Ir a pagar", callback_data="pagar")],
        [InlineKeyboardButton("➕ Seguir comprando", callback_data="menu")],
        [InlineKeyboardButton("🗑️ Vaciar todo", callback_data="vaciar")],
    ]
    return InlineKeyboardMarkup(filas)


# --- Checkout ---
def kb_confirmar_pago():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Ya pagué, subir comprobante", callback_data="ya_pague")],
        [InlineKeyboardButton("❌ Cancelar", callback_data="cancelar_pago")],
    ])
