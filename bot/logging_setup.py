"""
Configuración centralizada de logging.

Escribe a dos destinos a la vez:
  - Consola (como antes, para ver el bot corriendo en vivo).
  - Archivo rotativo en logs/tienda_bot.log, para trazabilidad real de
    errores aunque nadie esté mirando la terminal.

La rotación evita que el log crezca sin límite: cuando llega a MAX_BYTES
se archiva (tienda_bot.log.1, .2, …) y se sigue en uno nuevo.

Idempotente: llamarla varias veces no duplica handlers.
"""
import re
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

# ---- Seguridad de los logs ----
# 1) NUNCA se registra el CONTENIDO de los mensajes de los usuarios: los
#    handlers de este proyecto loguean ids y eventos, no texto de chats.
#    (El historial de chat vive cifrado de acceso en la BD de cada negocio,
#    con su aviso de privacidad y derecho de supresión; el log NO lo duplica.)
# 2) Los secretos que puedan colarse en un mensaje de error (API keys de
#    OpenRouter, tokens de BotFather, headers Bearer) se REDACTAN antes de
#    escribirse, tanto en consola como en el archivo.

_PATRONES_SENSIBLES = [
    (re.compile(r"sk-or-[A-Za-z0-9_\-]{8,}"), "sk-or-•••REDACTADO•••"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b"), "TOKEN-BOT-•••REDACTADO•••"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-\.]{15,}"), "Bearer •••REDACTADO•••"),
]


class FiltroSensible(logging.Filter):
    """Redacta secretos en cada registro antes de que toque disco/consola."""

    def filter(self, record):
        try:
            msg = record.getMessage()
            for patron, reemplazo in _PATRONES_SENSIBLES:
                msg = patron.sub(reemplazo, msg)
            record.msg = msg
            record.args = None
        except Exception:
            pass
        return True

FORMATO = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
MAX_BYTES = 5 * 1024 * 1024   # 5 MB por archivo
BACKUPS = 5                   # conserva 5 archivos viejos
_MARCA = "_tienda_file_handler"   # etiqueta para no duplicar el handler de archivo


def setup_logging(log_dir="logs", nivel=logging.INFO):
    """
    Configura el logger raíz con consola + archivo rotativo.

    Devuelve la ruta del archivo de log (Path), útil para el smoke test.
    """
    ruta_dir = Path(log_dir)
    ruta_dir.mkdir(exist_ok=True)
    ruta_log = ruta_dir / "tienda_bot.log"

    root = logging.getLogger()
    root.setLevel(nivel)
    fmt = logging.Formatter(FORMATO)

    # ¿ya hay un handler de archivo nuestro? entonces no duplicar
    ya_tiene_archivo = any(
        getattr(h, _MARCA, False) for h in root.handlers
    )
    if not ya_tiene_archivo:
        fh = RotatingFileHandler(
            ruta_log, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        fh.setLevel(nivel)
        fh.addFilter(FiltroSensible())
        setattr(fh, _MARCA, True)
        root.addHandler(fh)

    # asegurar una salida a consola (StreamHandler) sin duplicar
    ya_tiene_consola = any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, RotatingFileHandler)
        for h in root.handlers
    )
    if not ya_tiene_consola:
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        ch.setLevel(nivel)
        ch.addFilter(FiltroSensible())
        root.addHandler(ch)

    return ruta_log


async def registrar_error(update, context):
    """
    Error handler para las Applications de PTB.

    Loguea con traceback completo la excepción que reventó un handler, en
    vez de dejarla pasar silenciosa. Se engancha con app.add_error_handler().
    """
    log = logging.getLogger("errores")
    log.error("Excepción no atrapada en un handler:", exc_info=context.error)
