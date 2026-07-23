"""
Cifrado de secretos EN REPOSO (at rest).

Problema que resuelve: las API keys de OpenRouter y las credenciales de Mercado
Pago/Flow se guardaban en texto plano dentro de los archivos SQLite. Si alguien
copiaba el .db, se llevaba los secretos. Ahora, si hay una clave maestra
configurada, esos valores se guardan cifrados en la BD y el archivo por sí solo
ya no revela nada.

DISEÑO (importante y a propósito):
  - Solo usa la librería estándar de Python. No agrega dependencias nuevas
    (nada de `cryptography`), para no complicar la instalación en el Windows de
    Alvaro. El esquema es un keystream con HMAC-SHA256 en modo contador (una
    construcción estándar tipo CTR) más una etiqueta HMAC de integridad, con la
    clave derivada por PBKDF2. Es cifrado autenticado real, suficiente para el
    caso "no quiero que el .db suelto delate mis secretos".
  - Es OPCIONAL y retrocompatible: si NO hay clave maestra en el entorno
    (variable `TIENDA_SECRET_KEY` en el .env), todo sigue funcionando en texto
    plano exactamente como antes. Nadie tiene que hacer nada. El día que Alvaro
    quiera activar el cifrado, agrega esa línea al .env y listo; los secretos
    nuevos empiezan a guardarse cifrados y los viejos se re-cifran al re-guardarse.
  - Auto-detección al leer: `descifrar()` reconoce el prefijo `enc:v1:`. Si el
    valor viene cifrado, lo descifra; si viene en texto plano (BD vieja o sin
    clave), lo devuelve tal cual. Así conviven ambos sin migración forzada.

La clave del .env NO viaja al chat: la pega Alvaro en su servidor. Claude nunca
la ve ni la genera; este módulo solo la lee del entorno.
"""
import os
import hmac
import base64
import hashlib

# Prefijo que marca un valor cifrado por este módulo (versionado por si el
# esquema cambia en el futuro).
_PREFIJO = "enc:v1:"

# Parámetros de derivación de clave (PBKDF2-HMAC-SHA256).
_SAL = b"tienda_bot_cifrado_v1"   # sal fija: el secreto real es TIENDA_SECRET_KEY
_ITER = 100_000
_LARGO_CLAVE = 32                 # 256 bits


def _clave_maestra():
    """
    Lee la clave maestra del entorno (variable TIENDA_SECRET_KEY del .env).
    Devuelve el string, o None si no está configurada (modo texto plano).
    """
    v = os.getenv("TIENDA_SECRET_KEY", "")
    v = (v or "").strip()
    return v or None


def hay_clave():
    """True si hay una clave maestra configurada (el cifrado está activo)."""
    return _clave_maestra() is not None


def _derivar(clave_txt):
    """Deriva 32 bytes deterministas desde la clave de texto (PBKDF2)."""
    return hashlib.pbkdf2_hmac(
        "sha256", clave_txt.encode("utf-8"), _SAL, _ITER, dklen=_LARGO_CLAVE)


def _keystream(clave, nonce, n):
    """
    Genera n bytes de keystream con HMAC-SHA256 en modo contador.
    Cada bloque = HMAC(clave, nonce || contador). Estándar y determinista.
    """
    salida = bytearray()
    contador = 0
    while len(salida) < n:
        bloque = hmac.new(
            clave, nonce + contador.to_bytes(8, "big"), hashlib.sha256).digest()
        salida.extend(bloque)
        contador += 1
    return bytes(salida[:n])


def esta_cifrado(valor):
    """True si el valor tiene el prefijo de un secreto cifrado por este módulo."""
    return isinstance(valor, str) and valor.startswith(_PREFIJO)


def cifrar(texto):
    """
    Cifra un texto para guardarlo en la BD.

    - Si NO hay clave maestra configurada -> devuelve el texto tal cual (modo
      texto plano, retrocompatible). No rompe nada.
    - Si el texto viene vacío/None -> lo devuelve igual (no hay nada que cifrar).
    - Si ya viene cifrado -> lo devuelve tal cual (idempotente, no doble-cifra).
    """
    if texto is None or texto == "":
        return texto
    if esta_cifrado(texto):
        return texto
    clave_txt = _clave_maestra()
    if clave_txt is None:
        return texto  # sin clave: texto plano, como siempre
    clave = _derivar(clave_txt)
    nonce = os.urandom(16)
    datos = str(texto).encode("utf-8")
    ct = bytes(a ^ b for a, b in zip(datos, _keystream(clave, nonce, len(datos))))
    # etiqueta de integridad sobre nonce||ciphertext (encrypt-then-MAC)
    tag = hmac.new(clave, nonce + ct, hashlib.sha256).digest()
    blob = base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")
    return _PREFIJO + blob


def descifrar(valor):
    """
    Descifra un valor leído de la BD.

    - Si NO tiene el prefijo cifrado -> lo devuelve tal cual (texto plano de una
      BD vieja o guardado sin clave). Así conviven cifrados y planos.
    - Si tiene el prefijo pero no hay clave (o la clave es otra, o el dato está
      corrupto/alterado) -> devuelve None y no revienta. El llamador trata None
      como "secreto no disponible" (cae a modo demo, igual que sin API key).
    """
    if not esta_cifrado(valor):
        return valor  # texto plano: pasa directo
    clave_txt = _clave_maestra()
    if clave_txt is None:
        return None  # está cifrado pero no tenemos con qué abrirlo
    try:
        raw = base64.urlsafe_b64decode(valor[len(_PREFIJO):].encode("ascii"))
        nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
        clave = _derivar(clave_txt)
        esperado = hmac.new(clave, nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, esperado):
            return None  # integridad fallida: clave equivocada o dato alterado
        datos = bytes(a ^ b for a, b in zip(ct, _keystream(clave, nonce, len(ct))))
        return datos.decode("utf-8")
    except Exception:
        return None
