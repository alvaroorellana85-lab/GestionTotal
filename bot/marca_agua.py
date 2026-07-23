"""
Marca de agua por comprador (v60).

EL PROBLEMA REAL: vendes un pack de fotos y a la semana está circulando gratis
en otro grupo. `protect_content` de Telegram bloquea el reenvío y el guardado,
pero NO bloquea una captura de pantalla — y nunca lo va a hacer, porque eso
depende del sistema operativo del cliente, no de Telegram.

LA IDEA: si no puedes IMPEDIR la filtración, hazla RASTREABLE. A cada comprador
se le entrega una copia con un código chiquito estampado encima. Cuando el
material aparezca filtrado, ese código dice EXACTAMENTE quién lo compró.

Esto cambia el juego: el que filtra deja de ser anónimo. En la práctica, saber
que la copia lleva tu firma frena a la mayoría antes de que filtre.

CÓDIGO DEL COMPRADOR: es el user_id de Telegram en base36 (0-9 + A-Z). Corto,
legible, y REVERSIBLE: del código se vuelve al user_id sin necesitar ninguna
tabla ni guardar nada. Ej: user 6423815432 -> "2YQ3JZC".

QUÉ SE PUEDE Y QUÉ NO:
  - Imágenes (foto, JPG, PNG): SÍ, se estampan acá mismo. Rápido y sin
    dependencias raras (solo Pillow).
  - Video: NO todavía. Estampar video requiere ffmpeg y minutos de CPU por
    archivo; en Windows con el bot corriendo en primer plano eso lo congela.
    Queda el interruptor listo en la BD y en el panel, apagado y avisando que
    necesita un VPS.
"""
import io
import logging
import math

log = logging.getLogger(__name__)

_ALFABETO = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


# ---------- FUNCIONES PURAS (probadas en el smoke test, sin Pillow) ----------

def codigo_comprador(user_id):
    """
    El código que se le estampa a ESTE comprador. user_id -> base36.
    Corto y único. No inventa nada: es el propio id, escrito distinto.
    """
    n = int(user_id)
    if n == 0:
        return "0"
    signo = "-" if n < 0 else ""
    n = abs(n)
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = _ALFABETO[r] + out
    return signo + out


def user_id_desde_codigo(codigo):
    """
    Al revés: del código estampado en la foto filtrada, de vuelta al user_id.
    Es lo que responde «¿QUIÉN me filtró esto?». Devuelve None si no es válido.
    """
    if not codigo:
        return None
    c = str(codigo).strip().upper().lstrip("#")
    neg = c.startswith("-")
    if neg:
        c = c[1:]
    if not c:
        return None
    n = 0
    for ch in c:
        if ch not in _ALFABETO:
            return None
        n = n * 36 + _ALFABETO.index(ch)
    return -n if neg else n


def texto_marca(user_id, prefijo="#"):
    """Lo que se ve estampado en la imagen. Ej: '#2YQ3JZC'."""
    return f"{prefijo}{codigo_comprador(user_id)}"


def es_imagen(archivo_tipo, nombre=""):
    """¿Este archivo se puede estampar? Solo imágenes, por ahora."""
    if (archivo_tipo or "").lower() == "foto":
        return True
    n = (nombre or "").lower()
    return n.endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp"))


# ---------- ESTAMPADO (necesita Pillow) ----------

def disponible():
    """¿Está Pillow instalado? Si no, la marca de agua se salta sin romper nada."""
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


# ---------- INTENSIDAD (v63) ----------
#
# La v60 estampaba con UN solo ajuste, y estaba brutalmente mal calibrado:
# letra al 4.5% del lado menor (54px en una foto de celular), opacidad 110 y
# un borde negro de 4px MÁS OPACO QUE EL TEXTO (150 vs 110). El resultado no
# era una marca de agua, era una cortina: tapaba la foto que la clienta pagó.
#
# Ahora son tres niveles y el dueño elige por producto:
#   discreta -> casi no se nota. OJO: sobre fondos claros (pared blanca, cielo)
#               puede volverse ilegible, y una marca que no se lee NO sirve
#               para rastrear a nadie. Por eso el panel lo advierte.
#   media    -> el default. Se lee sobre claro y sobre oscuro, sin arruinar la foto.
#   fuerte   -> se nota. Para material donde proteger importa más que lucir.
INTENSIDADES = {
    "discreta": {"opacidad": 32, "densidad": 0.8, "escala": 0.022},
    "media":    {"opacidad": 48, "densidad": 1.0, "escala": 0.022},
    "fuerte":   {"opacidad": 75, "densidad": 1.3, "escala": 0.026},
}
INTENSIDAD_DEFAULT = "media"


def _ajustes(intensidad):
    """Los números de esta intensidad. Cualquier cosa rara cae al default."""
    return INTENSIDADES.get(
        (intensidad or "").strip().lower(),
        INTENSIDADES[INTENSIDAD_DEFAULT])


def _fuente(tam):
    for nombre in ("DejaVuSans-Bold.ttf", "arial.ttf", "Arial.ttf"):
        try:
            from PIL import ImageFont
            return ImageFont.truetype(nombre, tam)
        except Exception:
            continue
    from PIL import ImageFont
    return ImageFont.load_default()


def estampar(imagen_bytes, texto, intensidad=INTENSIDAD_DEFAULT):
    """
    Estampa `texto` sobre la imagen y devuelve los bytes de la nueva imagen.

    Diseño del estampado (que moleste al que filtra, no al cliente):
      - MOSAICO en diagonal, de borde a borde. Recortar una esquina no lo saca.
      - Semitransparente: se ve, pero no arruina la foto que la clienta pagó.
      - Contorno FINO y translúcido, para que se lea igual sobre fondo claro u
        oscuro. (En la v60 el contorno era grueso y opaco: era lo que más gritaba.)

    FIX v63 — LAS ESQUINAS QUEDABAN SIN MARCAR. La v60 dibujaba el mosaico en una
    capa del tamaño exacto de la foto y recién después la rotaba con
    `rotate(expand=False)`. Al girar 30°, las esquinas de esa capa se salían del
    marco y entraba vacío: quedaban zonas SIN código. Un filtrador que recortara
    justo ahí se llevaba la foto limpia, que es exactamente lo que la marca
    existe para impedir.
    Ahora se dibuja sobre una capa cuadrada del tamaño de la DIAGONAL (que al
    girar sigue cubriendo la foto entera), se rota, y recién ahí se recorta al
    centro. Cobertura total, esquinas incluidas.

    Si algo falla (Pillow no está, la imagen está corrupta), devuelve la imagen
    ORIGINAL sin tocar. Nunca deja al cliente sin su compra por culpa de esto.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        log.warning("marca de agua: Pillow no está instalado, se entrega sin marca")
        return imagen_bytes

    cfg = _ajustes(intensidad)
    try:
        base = Image.open(io.BytesIO(imagen_bytes)).convert("RGBA")
        ancho, alto = base.size

        tam = max(11, int(min(ancho, alto) * cfg["escala"]))
        fuente = _fuente(tam)

        # capa cuadrada del largo de la diagonal: al rotarla, sigue tapando todo
        lado = int(math.hypot(ancho, alto)) + tam * 6
        capa = Image.new("RGBA", (lado, lado), (255, 255, 255, 0))
        draw = ImageDraw.Draw(capa)

        caja = draw.textbbox((0, 0), texto, font=fuente)
        t_ancho = max(1, caja[2] - caja[0])
        t_alto = max(1, caja[3] - caja[1])

        dens = cfg["densidad"] or 1.0
        paso_x = max(1, int((t_ancho + tam * 7) / dens))
        paso_y = max(1, int((t_alto + tam * 7) / dens))

        op = cfg["opacidad"]
        borde = max(1, tam // 22)          # fino, no el mamotreto de la v60
        op_borde = int(op * 0.55)          # y MENOS opaco que el texto, no más

        fila = 0
        y = 0
        while y < lado:
            # cada fila desplazada: mosaico, no una grilla obvia
            x = (paso_x // 2) if fila % 2 else 0
            while x < lado:
                draw.text((x, y), texto, font=fuente,
                          fill=(255, 255, 255, op),
                          stroke_width=borde,
                          stroke_fill=(0, 0, 0, op_borde))
                x += paso_x
            y += paso_y
            fila += 1

        capa = capa.rotate(30, resample=Image.BICUBIC)
        izq = (lado - ancho) // 2
        arr = (lado - alto) // 2
        capa = capa.crop((izq, arr, izq + ancho, arr + alto))

        salida = Image.alpha_composite(base, capa).convert("RGB")
        buf = io.BytesIO()
        salida.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as e:
        log.warning(f"marca de agua: no se pudo estampar ({e}); "
                    f"se entrega la imagen original")
        return imagen_bytes


AVISO_VIDEO = (
    "🎬 *Marca de agua en VIDEO*\n\n"
    "Todavía no. Estampar un video obliga a re-procesarlo entero (ffmpeg): son "
    "minutos de CPU por archivo y, con el bot corriendo en tu PC, lo dejaría "
    "colgado mientras tanto.\n\n"
    "Cuando muevas el bot a un servidor (VPS) lo activamos.\n\n"
    "*Mientras tanto, para tus videos:* déjales el 🔒 candado de protección. "
    "Bloquea reenviar y guardar. No frena una grabación de pantalla, pero le "
    "sube mucho el costo al que quiera filtrar."
)
