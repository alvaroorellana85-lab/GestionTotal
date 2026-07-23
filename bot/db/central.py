"""
Acceso a la BD central: registro de negocios (tenants).
Cada tenant tiene su propio token de Telegram y su propia BD de tienda.
"""
from datetime import datetime, timezone
from sqlalchemy import select, func
from .models import Tenant, AccesoAuditoria, TenantConfig, TenantEliminado


def _now():
    return datetime.now(timezone.utc)


def _proximo_tenant_id(s):
    """
    v69 — Devuelve un id que NUNCA se usó antes en esta plataforma.

    Por qué existe: en SQLite un `INTEGER PRIMARY KEY` es el rowid. Si borras el
    negocio con el id más alto, el siguiente INSERT REUSA ese id. Como la BD de
    cada negocio es el archivo `data/tienda_<id>.db`, el negocio nuevo heredaba
    la BD del eliminado: productos, clientes y chats privados del anterior. Un
    dueño distinto abría /admin y veía el negocio de otra persona.

    Así que el id no sale del rowid: sale de la marca de agua más alta entre los
    negocios VIVOS y los ELIMINADOS. Los ids quemados no vuelven nunca.
    """
    max_vivo = s.scalar(select(func.max(Tenant.id))) or 0
    max_muerto = s.scalar(select(func.max(TenantEliminado.tenant_id))) or 0
    return max(max_vivo, max_muerto) + 1


def crear_tenant(s, nombre_negocio, bot_token, admin_id=None,
                 fecha_vencimiento=None, contacto=None, notas=None):
    t = Tenant(
        id=_proximo_tenant_id(s),   # v69: id nuevo SIEMPRE, jamás uno reciclado
        nombre_negocio=nombre_negocio,
        bot_token=bot_token.strip(),
        admin_id=admin_id,
        fecha_vencimiento=fecha_vencimiento,
        contacto=contacto,
        notas=notas,
        activo=True,
    )
    s.add(t)
    s.commit()
    return t


def get_tenant(s, tenant_id):
    return s.get(Tenant, tenant_id)


def get_tenant_por_token(s, bot_token):
    return s.scalar(select(Tenant).where(Tenant.bot_token == bot_token.strip()))


def listar_tenants(s, solo_activos=False):
    stmt = select(Tenant)
    if solo_activos:
        stmt = stmt.where(Tenant.activo.is_(True))
    stmt = stmt.order_by(Tenant.created_at.desc())
    return list(s.scalars(stmt))


def actualizar_tenant(s, tenant_id, **campos):
    t = s.get(Tenant, tenant_id)
    if not t:
        return None
    for k, v in campos.items():
        if hasattr(t, k):
            setattr(t, k, v)
    s.commit()
    return t


def activar_tenant(s, tenant_id, activo=True):
    return actualizar_tenant(s, tenant_id, activo=activo)


def eliminar_tenant(s, tenant_id, carpeta="data"):
    """
    v69 — Da de baja un negocio DE VERDAD. Antes hacía solo `s.delete(t)` y
    dejaba dos bombas atrás:

      1) Las filas de tenant_config quedaban huérfanas. El negocio siguiente que
         cayera en ese id heredaba sus topes, sus límites y su estado de IA.
      2) El archivo data/tienda_<id>.db quedaba intacto, y como SQLite reusa el
         id, el negocio siguiente ABRÍA ESA MISMA BD: productos, clientes y
         chats privados del negocio anterior, servidos a otro dueño.

    Ahora: se borra la config, se archiva la BD (NO se borra: se mueve a
    data/_eliminados/) y el id queda quemado para siempre en tenants_eliminados.
    """
    t = s.get(Tenant, tenant_id)
    if not t:
        return False

    nombre, admin_id = t.nombre_negocio, t.admin_id

    # 1) la BD del negocio se ARCHIVA, nunca se borra (regla del proyecto)
    destino = archivar_bd_tenant(tenant_id, carpeta)

    # 2) fuera la config: si no, el próximo negocio la hereda
    for c in list(s.scalars(
            select(TenantConfig).where(TenantConfig.tenant_id == tenant_id))):
        s.delete(c)

    # 3) el id queda quemado: _proximo_tenant_id no lo entrega nunca más
    s.add(TenantEliminado(
        tenant_id=tenant_id, nombre_negocio=nombre, admin_id=admin_id,
        bd_archivada=destino))

    s.delete(t)
    s.commit()
    return True


def archivar_bd_tenant(tenant_id, carpeta="data"):
    """
    Mueve data/tienda_<id>.db a data/_eliminados/tienda_<id>_<fecha>.db.
    Devuelve la ruta nueva, o None si el negocio nunca tuvo BD.

    No se borra el archivo: la regla del proyecto es no destruir datos, y si un
    comercio reclama algo después de la baja, esta es la única copia que queda.
    """
    import shutil
    from pathlib import Path

    origen = Path(path_bd_tenant(tenant_id, carpeta))
    if not origen.exists():
        return None
    destino_dir = Path(carpeta) / "_eliminados"
    destino_dir.mkdir(parents=True, exist_ok=True)
    sello = _now().strftime("%Y%m%d_%H%M%S")
    destino = destino_dir / f"tienda_{tenant_id}_{sello}.db"
    try:
        shutil.move(str(origen), str(destino))
    except Exception:
        return None
    return str(destino)


def listar_tenants_eliminados(s, limite=50):
    """Negocios dados de baja, lo más reciente primero."""
    stmt = (select(TenantEliminado)
            .order_by(TenantEliminado.created_at.desc())
            .limit(limite))
    return list(s.scalars(stmt))


def vencidos(s):
    """Tenants activos cuya fecha de vencimiento ya pasó (para corte automático)."""
    ahora = _now()
    stmt = select(Tenant).where(
        Tenant.activo.is_(True),
        Tenant.fecha_vencimiento.is_not(None),
        Tenant.fecha_vencimiento < ahora,
    )
    return list(s.scalars(stmt))


def aplicar_cortes_automaticos(s):
    """Desactiva tenants vencidos. Devuelve la lista de los que se cortaron."""
    cortados = vencidos(s)
    for t in cortados:
        t.activo = False
    if cortados:
        s.commit()
    return cortados


def resumen(s):
    """Estadísticas globales para el super admin."""
    total = s.scalar(select(func.count()).select_from(Tenant))
    activos = s.scalar(
        select(func.count()).select_from(Tenant).where(Tenant.activo.is_(True)))
    return {
        "total": total,
        "activos": activos,
        "inactivos": (total or 0) - (activos or 0),
    }


def path_bd_tenant(tenant_id, carpeta="data"):
    """Ruta del archivo SQLite aislado de un negocio."""
    return f"{carpeta}/tienda_{tenant_id}.db"


# ---------- CONFIG POR COMERCIO (features y límites, la maneja el super admin) ----------

# Valores por defecto cuando el super admin no ha tocado una clave.
# v73 — ordenados por sección (ver panel "Módulos" del super admin):
_DEFAULTS_TENANT = {
    "ia_habilitada": "on",
    # v84 — ¿el dueño puede VER lo que cuesta cada modelo? Lo decide el
    # superadmin: hay negocios a los que se les factura un plano y no conviene
    # que vean el costo crudo del token.
    "feat_ver_costos_ia": "on",
    "feat_canales": "on",              # difusión programada + broadcast a clientes
    "feat_chat_suscripcion": "on",      # que un plan pueda incluir chat IA
    "feat_membresia_grupo": "on",       # acceso pagado a grupo/canal (join-request)
    "feat_intervencion": "on",          # toma de control manual del chat
    "feat_cupones": "on",               # cupones de descuento
    "feat_propinas": "on",              # producto tipo propina (monto libre)
    "feat_envio_fisico": "on",          # productos con envío físico
    "feat_verificacion_edad": "on",     # el negocio PUEDE tener gate de edad
    "feat_autoconfirmar_entrega": "off",# permiso para auto-marcar "entregado" en
                                        # pedidos físicos (el dueño decide activarlo)
    "feat_cobro_automatico": "off",     # Mercado Pago (aún sin integrar)
}

# Módulos agrupados por sección, para pintar el panel del super admin ordenado.
# (etiqueta, clave)
SECCIONES_MODULOS = [
    ("🧠 Soporte / Asistente IA", [
        ("IA habilitada", "ia_habilitada"),
        ("El dueño ve los costos de IA", "feat_ver_costos_ia"),   # v84
    ]),
    ("📦 Venta de contenido digital", [
        # sin interruptor propio hoy: siempre activo si hay productos digitales
    ]),
    ("👥 Membresía paga de grupo/canal", [
        ("Membresía de grupo", "feat_membresia_grupo"),
        ("Chat IA por suscripción", "feat_chat_suscripcion"),
    ]),
    ("🔒 Moderación de canal/grupo", [
        # vigilancia vive por-canal, la configura el dueño; sin master aquí todavía
    ]),
    ("💬 Intervención humana", [
        ("Intervención manual", "feat_intervencion"),
    ]),
    ("📢 Marketing y canales", [
        ("Canales / difusión", "feat_canales"),
    ]),
    ("🚚 Envío físico", [
        ("Envío físico", "feat_envio_fisico"),
        ("Auto-confirmar entrega", "feat_autoconfirmar_entrega"),
    ]),
    ("🎟️ Cupones y propinas", [
        ("Cupones de descuento", "feat_cupones"),
        ("Propinas", "feat_propinas"),
    ]),
    ("🔞 Verificación de edad", [
        ("Verificación de edad", "feat_verificacion_edad"),
    ]),
    ("💳 Cobro automático", [
        ("Cobro automático (Mercado Pago)", "feat_cobro_automatico"),
    ]),
]


def get_tenant_config(s, tenant_id, clave, default=None):
    """Lee una clave de config de un comercio. Devuelve texto o el default."""
    row = s.scalar(
        select(TenantConfig).where(
            TenantConfig.tenant_id == tenant_id, TenantConfig.clave == clave))
    if row is not None and row.valor is not None:
        return row.valor
    if default is not None:
        return default
    return _DEFAULTS_TENANT.get(clave)


def set_tenant_config(s, tenant_id, clave, valor):
    """Crea o actualiza una clave de config de un comercio."""
    row = s.scalar(
        select(TenantConfig).where(
            TenantConfig.tenant_id == tenant_id, TenantConfig.clave == clave))
    if row is None:
        row = TenantConfig(tenant_id=tenant_id, clave=clave,
                           valor=None if valor is None else str(valor))
        s.add(row)
    else:
        row.valor = None if valor is None else str(valor)
    s.commit()
    return row


# ---------- CONFIG DE PLATAFORMA (v69) ----------
# Ajustes del super admin que no son de ningún comercio en particular. Viven en
# la misma tabla tenant_config bajo tenant_id=0 (los ids de negocio arrancan en
# 1, así que el 0 nunca choca con nadie y no hace falta migrar ninguna tabla).

TENANT_PLATAFORMA = 0

# Dónde caen los ZIP de evidencia. Es una carpeta de la máquina donde corre el
# bot: como Alvaro lo corre en su propio Windows, el ZIP queda directo en su
# disco sin pasar por ningún servidor. Editable desde Telegram (no del .env: la
# regla del proyecto es no tocar el .env entre versiones).
CARPETA_AUDITORIA_DEFAULT = "auditorias"


def get_carpeta_auditoria(s):
    """Carpeta donde se guardan los ZIP de evidencia de auditoría."""
    v = get_tenant_config(s, TENANT_PLATAFORMA, "carpeta_auditoria",
                          default=CARPETA_AUDITORIA_DEFAULT)
    return (v or CARPETA_AUDITORIA_DEFAULT).strip()


def set_carpeta_auditoria(s, ruta):
    """Cambia la carpeta de descargas. Devuelve (ok, mensaje)."""
    from pathlib import Path
    ruta = (ruta or "").strip().strip('"').strip("'")
    if not ruta:
        return False, "La ruta viene vacía."
    try:
        p = Path(ruta).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        # que se pueda ESCRIBIR, no solo que exista: si no, el error aparecería
        # recién al medio de una descarga, con el motivo ya registrado en el log
        prueba = p / ".escritura_ok"
        prueba.write_text("ok", encoding="utf-8")
        prueba.unlink()
    except Exception as e:
        return False, f"No puedo escribir ahí: {e}"
    set_tenant_config(s, TENANT_PLATAFORMA, "carpeta_auditoria", str(p))
    return True, str(p)


def todas_las_config(s, tenant_id):
    """Dict con toda la config de un comercio (para mostrar el panel)."""
    filas = s.scalars(
        select(TenantConfig).where(TenantConfig.tenant_id == tenant_id)).all()
    d = dict(_DEFAULTS_TENANT)
    for f in filas:
        d[f.clave] = f.valor
    return d


def _es_on(valor):
    return (valor or "").strip().lower() not in ("off", "no", "0", "false", "")


def ia_estado_comercio(s, tenant_id, consumo_actual=None):
    """
    Resuelve si la IA está disponible para un comercio AHORA, considerando:
      - ia_habilitada (on/off manual del super admin)
      - ia_vence (temporizador: si ya pasó, se corta)
      - ia_tope_usd / ia_tope_llamadas (si se pasó el tope del ciclo, se corta)

    consumo_actual (opcional): dict {'costo_usd':, 'llamadas':} del ciclo, para
    evaluar topes. Si no se pasa, no evalúa topes (solo on/off y vencimiento).

    Devuelve dict: {activa: bool, motivo: str|None}. motivo es legible, para
    avisar al dueño y al super admin ('deshabilitada', 'vencida', 'tope_usd',
    'tope_llamadas').
    """
    if not _es_on(get_tenant_config(s, tenant_id, "ia_habilitada")):
        return {"activa": False, "motivo": "deshabilitada"}

    vence = get_tenant_config(s, tenant_id, "ia_vence", "")
    if vence:
        try:
            dt = datetime.fromisoformat(vence)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt < _now():
                return {"activa": False, "motivo": "vencida"}
        except Exception:
            pass

    if consumo_actual:
        tope_usd = get_tenant_config(s, tenant_id, "ia_tope_usd", "")
        if tope_usd:
            try:
                if float(consumo_actual.get("costo_usd", 0)) >= float(tope_usd):
                    return {"activa": False, "motivo": "tope_usd"}
            except Exception:
                pass
        tope_ll = get_tenant_config(s, tenant_id, "ia_tope_llamadas", "")
        if tope_ll:
            try:
                if int(consumo_actual.get("llamadas", 0)) >= int(tope_ll):
                    return {"activa": False, "motivo": "tope_llamadas"}
            except Exception:
                pass

    return {"activa": True, "motivo": None}


def feature_habilitada(s, tenant_id, feature):
    """
    True si un módulo (feat_canales, feat_intervencion, feat_cupones, etc.)
    está activo para este negocio. Default ON salvo que _DEFAULTS_TENANT diga
    lo contrario (ver feat_cobro_automatico y feat_autoconfirmar_entrega, que
    nacen apagados).

    v73 — esta función AHORA se llama de verdad desde runner.py/admin.py/
    tienda.py. Antes (v34-v72) existía pero no la consultaba nadie: apagar un
    módulo desde el super admin no hacía nada. Ya no.
    """
    return _es_on(get_tenant_config(s, tenant_id, feature))


# ---------- OPERACIONES GLOBALES (super admin sobre TODA la plataforma) ----------
# Le dan a Alvaro poder de palanca sobre todos los negocios a la vez, sin entrar
# uno por uno. Todas trabajan sobre la config central por-tenant.

def set_config_todos(s, clave, valor, solo_activos=True):
    """
    Escribe la misma clave de config en TODOS los negocios (o solo los activos).
    Devuelve la cantidad de negocios afectados. Útil para, por ejemplo, poner un
    tope de gasto igual a todos, o forzar un límite de plan de una.
    """
    tenants = listar_tenants(s, solo_activos=solo_activos)
    n = 0
    for t in tenants:
        set_tenant_config(s, t.id, clave, valor)
        n += 1
    return n


def ia_global(s, encender, solo_activos=True):
    """
    Prende o apaga la IA de TODOS los negocios de golpe (kill switch de
    plataforma). encender=True -> 'on'; False -> 'off'. Devuelve la lista de
    tenants afectados (id, nombre, admin_id) para poder avisarles.
    """
    tenants = listar_tenants(s, solo_activos=solo_activos)
    valor = "on" if encender else "off"
    afectados = []
    for t in tenants:
        set_tenant_config(s, t.id, "ia_habilitada", valor)
        afectados.append((t.id, t.nombre_negocio, t.admin_id))
    return afectados


def reiniciar_ciclo_todos(s, solo_activos=True):
    """
    Reinicia el ciclo de conteo de consumo de IA (ia_ciclo_desde = ahora) en
    todos los negocios. Resetea los topes de gasto/llamadas de todos a la vez
    (ej: al empezar un nuevo mes de facturación). Devuelve cuántos se reiniciaron.
    """
    tenants = listar_tenants(s, solo_activos=solo_activos)
    ahora = _now().isoformat()
    for t in tenants:
        set_tenant_config(s, t.id, "ia_ciclo_desde", ahora)
    return len(tenants)


def limite_config(s, tenant_id, clave):
    """Devuelve un límite numérico (max_productos, etc.) o None si no hay tope."""
    v = get_tenant_config(s, tenant_id, clave, "")
    if not v:
        return None
    try:
        return int(v)
    except Exception:
        return None


# ---------- LOG DE ACCESOS DE AUDITORÍA ----------

def registrar_acceso_auditoria(s, tenant_id, tenant_nombre, user_id_cliente,
                               motivo=None, tipo="chat"):
    """
    Guarda que el super admin miró algo de un comercio: los chats de UN cliente
    (tipo="chat") o UN archivo puntual (tipo="archivo", user_id_cliente=0).

    Es el respaldo que demuestra acceso por causa y no barrido masivo. El motivo
    es la pieza central: sin motivo el registro no prueba nada, así que lo exigen
    los dos flujos del panel antes de mostrar nada.
    """
    a = AccesoAuditoria(
        tenant_id=tenant_id, tenant_nombre=tenant_nombre,
        user_id_cliente=user_id_cliente, motivo=motivo, tipo=tipo or "chat")
    s.add(a)
    s.commit()
    return a


def listar_accesos_auditoria(s, limite=50, tenant_id=None):
    """
    Últimos accesos registrados, lo más reciente primero (para tu revisión).
    Con tenant_id, solo los de ese negocio.
    """
    stmt = select(AccesoAuditoria)
    if tenant_id is not None:
        stmt = stmt.where(AccesoAuditoria.tenant_id == tenant_id)
    stmt = stmt.order_by(AccesoAuditoria.created_at.desc()).limit(limite)
    return list(s.scalars(stmt))
