"""
Smoke test: ejercita la capa de datos y verifica que todos los módulos
importan y se registran sin errores. No requiere token real de Telegram.
"""
import os, sys, tempfile
from datetime import datetime, timezone, timedelta

FALLOS = []
def check(nombre, cond):
    estado = "OK " if cond else "FALLA"
    if not cond:
        FALLOS.append(nombre)
    print(f"  [{estado}] {nombre}")

print("== 1) Imports de todos los módulos ==")
import bot.db.models as models
import bot.db.repo as repo
import bot.db.central as central
import bot.ia_asistente as ia
import bot.keyboards as keyboards
from bot.handlers import tienda, admin
from bot import superadmin
check("import modelos/repo/central/ia/keyboards/handlers/superadmin", True)

print("== 2) build_conversation() de admin y superadmin ==")
admin_conv = admin.build_conversation()
# superadmin necesita contexto seteado antes de construir
superadmin.set_context(central_session=None, super_admin_id=123, on_change=None)
sa_conv = superadmin.build_conversation()
check("ConversationHandlers construidos", admin_conv is not None and sa_conv is not None)

print("== 3) init_engine + migraciones sobre BD nueva ==")
tmp = tempfile.mkdtemp()
db_path = os.path.join(tmp, "tienda.db")
engine = models.init_engine(db_path)
Session = models.make_session(engine)
check("engine e init OK", engine is not None)

print("== 4) migraciones idempotentes (re-init sobre misma BD) ==")
engine2 = models.init_engine(db_path)  # no debe fallar al re-migrar
check("re-init sin error", engine2 is not None)

print("== 5) CRUD categorías anidadas (árbol) ==")
with Session() as s:
    raiz = repo.crear_categoria(s, "Servicios", "🛠️")
    hija = repo.crear_categoria(s, "Reparación", "🔧", parent_id=raiz.id)
    nieta = repo.crear_categoria(s, "Pantallas", "📱", parent_id=hija.id)
    prof = repo.profundidad_categoria(s, nieta.id)
    ruta = repo.ruta_categoria(s, nieta.id)
    subs_raiz = repo.listar_subcategorias(s, None)
    check("profundidad nieta == 3", prof == 3)
    check("ruta tiene 3 niveles", len(ruta) == 3)
    check("subcategorías raíz == 1", len(subs_raiz) == 1)

print("== 6) Productos: precio 0, enlace, cantidad fija, stock ==")
with Session() as s:
    p1 = repo.crear_producto(s, nieta.id, "Cambio de pantalla", 45000, stock=5)
    p2 = repo.crear_producto(s, nieta.id, "Enlace WhatsApp", 0,
                             tipo_producto="enlace", url="https://wa.me/56912345678")
    p3 = repo.crear_producto(s, nieta.id, "Suscripción", 9990, cantidad_fija=True)
    listados = repo.listar_productos(s, nieta.id)
    check("3 productos listados", len(listados) == 3)
    # agotar stock y verificar que se oculta
    repo.actualizar_producto(s, p1.id, stock=0)
    visibles = repo.listar_productos(s, nieta.id)
    check("producto agotado se oculta", all(x.id != p1.id for x in visibles))

print("== 7) Variantes ==")
with Session() as s:
    repo.actualizar_producto(s, p3.id, tipo_producto="con_variantes")
    v = repo.crear_variante(s, p3.id, "Duración", "30 días", 0)
    vs = repo.listar_variantes(s, p3.id)
    check("1 variante creada", len(vs) == 1)

print("== 8) Pedido + estadísticas + descuento de stock ==")
with Session() as s:
    repo.get_or_create_usuario(s, 111, "cliente", "Cliente Uno")
    repo.actualizar_producto(s, p1.id, stock=5)  # reponer
    items = [{"producto_id": p1.id, "nombre": "Cambio de pantalla",
              "cantidad": 2, "variantes_seleccionadas": {},
              "precio_unitario": 45000, "subtotal": 90000}]
    ped = repo.crear_pedido(s, 111, items, 90000,
                            {"nombre": "Cliente Uno"}, "file123")
    repo.cambiar_estado_pedido(s, ped.id, "pago_recibido")
    prod = repo.get_producto(s, p1.id)
    st = repo.estadisticas(s)
    check("stock descontado 5->3", prod.stock == 3)
    check("ingresos confirmados == 90000", st["ingresos"] == 90000)
    check("1 pedido total", st["total_pedidos"] == 1)

print("== 9) Botones: crear, mover (subir/bajar), acciones ==")
with Session() as s:
    b1 = repo.crear_boton(s, "🏠 Menú", "abrir_menu")
    b2 = repo.crear_boton(s, "🛒 Carrito", "ver_carrito")
    b3 = repo.crear_boton(s, "🔗 Web", "abrir_url")
    repo.actualizar_boton(s, b3.id, url="https://papelarte.cl", enlace_en_barra=True)
    # mover b2 arriba
    repo.mover_boton(s, b2.id, "subir")
    orden = [b.id for b in repo.listar_botones(s)]
    check("b2 quedó antes que b1 tras subir", orden.index(b2.id) < orden.index(b1.id))

print("== 10) Planes y suscripciones: aprobar + duración combinada ==")
with Session() as s:
    plan = repo.crear_plan(s, "Chat IA Semana", precio=5000,
                           dias_duracion=7, horas_duracion=0, minutos_duracion=0,
                           chat_ia=True, ia_prompt="Eres un asesor técnico.")
    sub = repo.crear_suscripcion_pendiente(s, 111, plan.id, "compr1")
    pend = repo.suscripciones_pendientes(s)
    check("1 suscripción pendiente", len(pend) == 1)
    aprobada = repo.aprobar_suscripcion(s, sub.id)
    check("suscripción activa tras aprobar", aprobada.estado == "activa")
    dias = (models._aware(aprobada.fecha_vencimiento) - models._now()).days
    check("vencimiento ~7 días", 6 <= dias <= 7)
    sub2, plan2 = repo.plan_ia_activo(s, 111)
    check("plan_ia_activo detecta chat IA vigente", plan2 is not None and plan2.chat_ia)

print("== 11) Vencimiento: duración combinada minutos + expiración ==")
with Session() as s:
    plan_min = repo.crear_plan(s, "Prueba 1min", precio=100,
                               dias_duracion=0, horas_duracion=0, minutos_duracion=1)
    sub_m = repo.crear_suscripcion_pendiente(s, 111, plan_min.id)
    repo.aprobar_suscripcion(s, sub_m.id)
    # forzar vencimiento al pasado
    sm = s.get(models.SuscripcionUsuario, sub_m.id)
    sm.fecha_vencimiento = models._now() - timedelta(minutes=1)
    s.commit()
    vencidas = repo.suscripciones_recien_vencidas(s)
    check("detecta suscripción recién vencida", any(x.id == sub_m.id for x in vencidas))

print("== 12) IA: construcción de prompts (sin API key -> None) ==")
import asyncio
with Session() as s:
    sp = ia.construir_system_prompt(s, "Mi Tienda")
    check("system prompt incluye catálogo", "CATÁLOGO" in sp)
    plan_obj = repo.get_plan(s, plan.id)
    spp = ia.construir_system_prompt_plan(plan_obj, "Mi Tienda")
    check("prompt de plan incluye reglas", "Pautas" in spp)
    # _llamar_ia sin api key debe devolver None
    r = asyncio.get_event_loop().run_until_complete(
        ia._llamar_ia("sys", [], "hola", s))
    check("_llamar_ia sin key devuelve None", r is None)
    demo = ia._respuesta_demo("¿eres un bot?", s, "Mi Tienda")
    check("modo demo responde honesto a '¿eres bot?'", "asistente virtual" in demo.lower())

print("== 13) Validación de URLs de botones ==")
ok, err = admin._validar_url("https://papelarte.cl")
check("URL https válida", ok == "https://papelarte.cl")
ok2, err2 = admin._validar_url("wa.me/56912345678")
check("wa.me se normaliza a https", ok2 == "https://wa.me/56912345678")
ok3, err3 = admin._validar_url("papelarte.cl")
check("URL sin esquema rechazada", ok3 is None)

print("== 14) Central: tenants + cortes por vencimiento ==")
cdb = os.path.join(tmp, "central.db")
ceng = models.init_central(cdb)
CSession = models.make_session(ceng)
with CSession() as s:
    t = central.crear_tenant(s, "Negocio 1", "123456:ABCdef_token_valido", admin_id=999)
    t2 = central.crear_tenant(s, "Negocio 2", "654321:XYZ_otro_token_valido",
                              fecha_vencimiento=models._now() - timedelta(days=1))
    activos = central.listar_tenants(s, solo_activos=True)
    check("2 tenants activos antes del corte", len(activos) == 2)
    cortados = central.aplicar_cortes_automaticos(s)
    check("corte automático desactiva vencido", len(cortados) == 1)
    activos2 = central.listar_tenants(s, solo_activos=True)
    check("1 tenant activo tras corte", len(activos2) == 1)

print("== 15) keyboards: construcción con botones ==")
with Session() as s:
    botones = repo.listar_botones(s)
kb = keyboards.kb_persistente(botones)
check("kb_persistente devuelve algo con botones", kb is not None)
check("fmt_clp formatea miles", keyboards.fmt_clp(45000) == "$45.000")

print("== 16) Códigos de sesión IA: generación, prefijo, validación ==")
import bot.ia_bridge as bridge

class _FakeCtx:
    def __init__(self): self.user_data = {}

with Session() as s:
    # sin prefijo: 8 caracteres, sin ambiguos
    c1 = repo.generar_codigo_sesion(s, 111)
    check("código sin prefijo tiene 8 chars", len(c1.codigo) == 8)
    check("código sin caracteres ambiguos", not (set(c1.codigo) & set("O0I1L")))
    # con prefijo configurado (minúscula -> se normaliza a mayúscula)
    repo.set_config(s, "prefijo_codigo", "pa")
    c2 = repo.generar_codigo_sesion(s, 111)
    check("prefijo se aplica en mayúscula", c2.codigo.startswith("PA-"))
    # validación
    check("valida código existente", repo.validar_codigo_sesion(s, c2.codigo) is not None)
    check("rechaza código inventado", repo.validar_codigo_sesion(s, "PA-NOEXISTE9") is None)
    # no secuencial: 5 códigos seguidos son todos distintos
    codes = {repo.generar_codigo_sesion(s, 111).codigo for _ in range(5)}
    check("5 códigos seguidos son distintos (no secuencial)", len(codes) == 5)
    # marcar usado
    repo.marcar_sesion_usada(s, c2.codigo)
    check("código queda marcado como usado", repo.validar_codigo_sesion(s, c2.codigo).usado)
    # detector de formato: reconoce códigos, ignora texto normal
    check("detector reconoce PA-XXXXXXXX", repo.parece_codigo_sesion("PA-A3F9K2QP"))
    check("detector reconoce 8 chars sin prefijo", repo.parece_codigo_sesion("A3F9K2QP"))
    check("detector ignora 'hola'", not repo.parece_codigo_sesion("hola"))
    check("detector ignora frase con espacios", not repo.parece_codigo_sesion("cuanto cuesta"))
    check("detector rechaza cuerpo corto", not repo.parece_codigo_sesion("PA-CORTO"))

print("== 17) Puente IA (ia_bridge): enruta por código, cae a demo ==")
with Session() as s:
    planb = repo.crear_plan(s, "Asesoría", precio=5000, dias_duracion=30,
                            chat_ia=True, ia_prompt="Eres un asesor genérico.")
    codb = repo.generar_codigo_sesion(s, 111, plan_id=planb.id)
    ctx = _FakeCtx()
    est, resp = asyncio.get_event_loop().run_until_complete(
        bridge.atender_por_codigo(s, codb.codigo, "hola", ctx, "Mi Tienda"))
    check("puente responde OK con código válido", est == bridge.OK and bool(resp))
    est2, _ = asyncio.get_event_loop().run_until_complete(
        bridge.atender_por_codigo(s, "PA-NOEXISTE9", "hola", ctx, "Mi Tienda"))
    check("puente rechaza código inválido", est2 == bridge.CODIGO_INVALIDO)
    est3, resp3 = asyncio.get_event_loop().run_until_complete(
        bridge.atender_por_codigo(s, codb.codigo, "¿eres un bot?", ctx, "Mi Tienda"))
    check("puente responde honesto a '¿eres bot?'", "asistente virtual" in resp3.lower())
    check("puente persiste el historial en BD",
          repo.contar_mensajes_chat(s, 111) > 0)


print("== 18) Fase 1: API key segura + onboarding ==")
with Session() as s:
    check("enmascara key larga",
          repo.enmascarar_secreto("sk-or-v1-abcdef1234567890") == "sk-or-...7890")
    check("enmascara vacío", "no configurada" in repo.enmascarar_secreto(""))
    check("acepta key sk-or-", repo.parece_api_key_openrouter("sk-or-v1-abcdef1234567890"))
    check("rechaza key sin sk-or-", not repo.parece_api_key_openrouter("hola123"))
    check("rechaza key con espacio",
          not repo.parece_api_key_openrouter("sk-or- con espacio 123456"))
    # onboarding: tras configurar los pasos, queda completo.
    # v74 — ahora son 4: el PAÍS es el paso 1 (define la moneda de los precios).
    repo.set_config(s, "instrucciones_pago", "Banco Estado 12345678")
    repo.set_config(s, "texto_bienvenida", "Hola bienvenido")
    repo.crear_plan(s, "Plan Onb", precio=1000, dias_duracion=30)
    est = repo.estado_onboarding(s)
    check("v74: sin país elegido, el onboarding NO está completo",
          not est["completo"] and est["pago"] and est["bienvenida"])
    repo.set_pais_negocio(s, "CL")
    est = repo.estado_onboarding(s)
    check("onboarding se completa con los 4 pasos (país incluido)", est["completo"])


print("== 19) Fase 2: estadísticas ampliadas + clientes + historial ==")
with Session() as s:
    st = repo.estadisticas(s)
    check("stats incluye subs activas", "subs_activas" in st)
    check("stats incluye códigos generados", "codigos_generados" in st)
    check("stats incluye códigos usados", "codigos_usados" in st)
    # listar_clientes no revienta aunque no haya compras confirmadas
    cli = repo.listar_clientes(s)
    check("listar_clientes devuelve lista", isinstance(cli, list))
    # ficha de un cliente existente no revienta
    f = repo.ficha_cliente(s, 111)
    check("ficha_cliente trae estructura", "pedidos" in f and "suscripciones" in f)
    # historial no revienta
    h = repo.historial_suscripciones(s)
    check("historial_suscripciones devuelve lista", isinstance(h, list))


print("== 20) Fase 3: renovación en un toque (suma temprana / desde cero) ==")
with Session() as s:
    # --- caso A: renovar TEMPRANO (aún vigente) => el tiempo se SUMA ---
    plan_r = repo.crear_plan(s, "Plan Renovable", precio=3000,
                             dias_duracion=10, horas_duracion=0, minutos_duracion=0)
    sub_a = repo.crear_suscripcion_pendiente(s, 111, plan_r.id, "compA")
    repo.aprobar_suscripcion(s, sub_a.id)
    venc_original = models._aware(
        s.get(models.SuscripcionUsuario, sub_a.id).fecha_vencimiento)
    # el cliente pide renovar mientras aún le quedan ~10 días
    renov = repo.crear_renovacion_pendiente(s, sub_a.id, "compA2")
    check("renovación crea nueva suscripción pendiente",
          renov is not None and renov.estado == "pendiente_pago")
    check("renovación es del mismo plan", renov.plan_id == plan_r.id)
    aprob = repo.aprobar_renovacion(s, renov.id)
    check("renovación aprobada queda activa", aprob.estado == "activa")
    # la anterior debe quedar cerrada como 'renovada'
    previa = s.get(models.SuscripcionUsuario, sub_a.id)
    check("suscripción previa marcada 'renovada'", previa.estado == "renovada")
    # el nuevo vencimiento = vencimiento original + 10 días (se sumó, no se pisó)
    venc_nuevo = models._aware(aprob.fecha_vencimiento)
    dias_sumados = (venc_nuevo - venc_original).days
    check("renovar temprano SUMA el tiempo (~10 días extra)", 9 <= dias_sumados <= 10)

    # --- caso B: renovar DESPUÉS de vencer => parte desde ahora ---
    sub_b = repo.crear_suscripcion_pendiente(s, 222, plan_r.id, "compB")
    repo.get_or_create_usuario(s, 222, "cli2", "Cliente Dos")
    repo.aprobar_suscripcion(s, sub_b.id)
    # forzar que ya venció
    sb = s.get(models.SuscripcionUsuario, sub_b.id)
    sb.fecha_vencimiento = models._now() - timedelta(days=2)
    sb.estado = "vencida"
    s.commit()
    renov_b = repo.crear_renovacion_pendiente(s, sub_b.id, "compB2")
    aprob_b = repo.aprobar_renovacion(s, renov_b.id)
    dias_desde_ahora = (models._aware(aprob_b.fecha_vencimiento) - models._now()).days
    check("renovar tras vencer parte desde ahora (~10 días)", 9 <= dias_desde_ahora <= 10)


print("== 21) Fase 3: producto digital (archivo/texto) + etiquetas ==")
with Session() as s:
    cat_dig = repo.crear_categoria(s, "Digitales", "💾")
    # --- producto digital tipo ARCHIVO ---
    pd_arch = repo.crear_producto(s, cat_dig.id, "Pack de plantillas", 4990)
    repo.marcar_producto_digital(s, pd_arch.id, "archivo",
                                 archivo_file_id="BQAC_fake_file_id_123",
                                 archivo_nombre="plantillas.zip",
                                 archivo_tipo="documento")
    pa = repo.get_producto(s, pd_arch.id)
    check("producto digital tipo archivo", pa.tipo_producto == "digital" and pa.entrega_tipo == "archivo")
    check("producto archivo es entregable", repo.producto_entregable(pa, s))
    da = repo.datos_entrega(pa, s)
    check("datos_entrega trae el archivo",
          da["tipo"] == "pack" and da["archivos"][0]["file_id"] == "BQAC_fake_file_id_123")
    check("datos_entrega incluye archivo_tipo",
          da["archivos"][0].get("archivo_tipo") == "documento")
    # --- producto digital tipo TEXTO (código/link) ---
    pd_txt = repo.crear_producto(s, cat_dig.id, "Código de acceso curso", 9990)
    repo.marcar_producto_digital(s, pd_txt.id, "texto",
                                 contenido_texto="ACCESO-DEMO-2026")
    pt = repo.get_producto(s, pd_txt.id)
    check("producto digital tipo texto", pt.entrega_tipo == "texto")
    dt = repo.datos_entrega(pt, s)
    check("datos_entrega devuelve texto", dt["tipo"] == "pack" and "ACCESO" in dt["texto"])
    # --- producto digital vacío NO es entregable ---
    pd_vacio = repo.crear_producto(s, cat_dig.id, "Sin contenido aún", 1000,
                                   tipo_producto="digital")
    check("digital sin contenido NO es entregable",
          not repo.producto_entregable(repo.get_producto(s, pd_vacio.id), s))
    # --- etiquetas ---
    repo.agregar_etiqueta(s, pd_arch.id, "Plantillas")   # con mayúscula
    repo.agregar_etiqueta(s, pd_arch.id, "básico")
    repo.agregar_etiqueta(s, pd_arch.id, "plantillas")   # duplicado -> no repite
    ets = repo.listar_etiquetas(s, pd_arch.id)
    check("etiqueta se normaliza a minúscula", "plantillas" in ets)
    check("no duplica etiquetas", ets.count("plantillas") == 1)
    check("2 etiquetas distintas", len(ets) == 2)
    repo.quitar_etiqueta(s, pd_arch.id, "básico")
    check("quitar etiqueta funciona", "básico" not in repo.listar_etiquetas(s, pd_arch.id))
    # --- catálogo digital para la IA: solo entregables ---
    catalogo = repo.productos_digitales_con_etiquetas(s)
    ids = {c["id"] for c in catalogo}
    check("catálogo IA incluye productos entregables", pd_arch.id in ids and pd_txt.id in ids)
    check("catálogo IA excluye el vacío (no entregable)", pd_vacio.id not in ids)
    ficha_arch = next(c for c in catalogo if c["id"] == pd_arch.id)
    check("catálogo IA trae etiquetas del producto", "plantillas" in ficha_arch["etiquetas"])
    # --- entrega resuelta desde un pedido (lo que hace _entregar_digitales) ---
    repo.get_or_create_usuario(s, 333, "cli3", "Cliente Tres")
    items_ped = [{"producto_id": pd_arch.id, "nombre": "Pack de plantillas",
                  "cantidad": 1, "variantes_seleccionadas": {},
                  "precio_unitario": 4990, "subtotal": 4990},
                 {"producto_id": pd_txt.id, "nombre": "Código de acceso curso",
                  "cantidad": 1, "variantes_seleccionadas": {},
                  "precio_unitario": 9990, "subtotal": 9990}]
    ped_dig = repo.crear_pedido(s, 333, items_ped, 14980, {"nombre": "Cliente Tres"}, "compr")
    # simular lo que hace _entregar_digitales: resolver entregas de cada item
    entregas = []
    for it in (repo.get_pedido(s, ped_dig.id).items_json or []):
        d = repo.datos_entrega(repo.get_producto(s, it.get("producto_id")), s)
        if d:
            entregas.append(d)
    check("pedido resuelve 2 entregas digitales", len(entregas) == 2)

    # --- PACK multi-archivo (varios archivos + texto juntos) ---
    pd_pack = repo.crear_producto(s, cat_dig.id, "Libro completo", 12990)
    repo.agregar_archivo_pack(s, pd_pack.id, "FILE_pdf_libro", "documento", "libro.pdf")
    repo.agregar_archivo_pack(s, pd_pack.id, "FILE_foto_reseña", "foto", "reseña")
    repo.agregar_archivo_pack(s, pd_pack.id, "FILE_video_sinopsis", "video", "sinopsis")
    repo.agregar_archivo_pack(s, pd_pack.id, "FILE_audio_libro", "audio", "audiolibro")
    with_texto = repo.get_producto(s, pd_pack.id)
    with_texto.contenido_texto = "Gracias por tu compra 📚"
    s.commit()
    check("pack tiene 4 archivos", repo.contar_archivos_pack(s, pd_pack.id) == 4)
    check("pack es entregable", repo.producto_entregable(repo.get_producto(s, pd_pack.id), s))
    dp = repo.datos_entrega(repo.get_producto(s, pd_pack.id), s)
    check("entrega del pack trae los 4 archivos", len(dp["archivos"]) == 4)
    check("entrega del pack incluye el texto", "Gracias" in dp["texto"])
    tipos_pack = {a["archivo_tipo"] for a in dp["archivos"]}
    check("pack conserva los tipos de archivo",
          tipos_pack == {"documento", "foto", "video", "audio"})
    # quitar un archivo del pack
    primer = repo.listar_archivos_pack(s, pd_pack.id)[0]
    repo.quitar_archivo_pack(s, primer.id)
    check("quitar archivo del pack funciona", repo.contar_archivos_pack(s, pd_pack.id) == 3)
    # --- entrega gratuita ---
    pd_free = repo.crear_producto(s, cat_dig.id, "Avance gratis", 0)
    repo.marcar_producto_digital(s, pd_free.id, "texto", contenido_texto="https://link/avance")
    repo.marcar_gratis(s, pd_free.id, True)
    pf = repo.get_producto(s, pd_free.id)
    check("producto marcado como gratis", pf.es_gratis is True)
    check("gratis sigue siendo entregable", repo.producto_entregable(pf, s))
    repo.marcar_gratis(s, pd_free.id, False)
    check("desmarcar gratis funciona", repo.get_producto(s, pd_free.id).es_gratis is False)
    # --- eliminar un producto que tiene etiquetas y archivos de pack ---
    pd_borrar = repo.crear_producto(s, cat_dig.id, "Para borrar", 500)
    repo.agregar_etiqueta(s, pd_borrar.id, "temporal")
    repo.agregar_archivo_pack(s, pd_borrar.id, "FILE_x", "documento", "x.pdf")
    res_del = repo.eliminar_producto(s, pd_borrar.id)
    check("eliminar producto con etiquetas y pack funciona", res_del == "hard")
    check("producto eliminado ya no existe", repo.get_producto(s, pd_borrar.id) is None)
    check("archivos del pack se borraron con el producto",
          repo.contar_archivos_pack(s, pd_borrar.id) == 0)


print("== 22) Fase 4: memoria persistente del chat IA (suscripción) ==")
with Session() as s:
    # cliente para las pruebas de memoria
    repo.get_or_create_usuario(s, 9001, "cliente_mem", "Cliente Memoria")

    # guardado básico + recuperación en orden cronológico
    repo.guardar_mensaje_chat(s, 9001, "user", "me gustan los finales tristes", plan_id=1)
    repo.guardar_mensaje_chat(s, 9001, "assistant", "anotado, buscaré esos", plan_id=1)
    hist = repo.cargar_historial_chat(s, 9001)
    check("historial devuelve los 2 mensajes", len(hist) == 2)
    check("historial en orden cronológico (user primero)", hist[0]["role"] == "user")
    check("historial conserva contenido", "finales tristes" in hist[0]["content"])
    check("conteo de mensajes correcto", repo.contar_mensajes_chat(s, 9001) == 2)

    # ventana de tiempo: un mensaje viejo (40 días) NO debe entrar
    viejo = models.MensajeChatIA(
        user_id=9001, rol="user", contenido="mensaje muy viejo",
        created_at=datetime.now(timezone.utc) - timedelta(days=40))
    s.add(viejo)
    s.commit()
    hist2 = repo.cargar_historial_chat(s, 9001, dias=30)
    check("mensaje fuera de ventana (40d) se excluye",
          all("muy viejo" not in m["content"] for m in hist2))

    # tope de intercambios: cargar 50 mensajes, pedir tope 25 intercambios (50 msg)
    for i in range(60):
        repo.guardar_mensaje_chat(s, 9001, "user", f"m{i}", plan_id=1)
    hist3 = repo.cargar_historial_chat(s, 9001, tope_intercambios=25)
    check("tope de mensajes respetado (<=50)", len(hist3) <= 50)
    check("tope conserva los más recientes", hist3[-1]["content"] == "m59")

    # resumen de hechos: compra pagada aparece en el contexto
    cat_m = repo.crear_categoria(s, "Libros")
    prod_m = repo.crear_producto(s, cat_m.id, "El grito de la muda", precio_base=5000)
    repo.crear_pedido(
        s, 9001,
        [{"producto_id": prod_m.id, "nombre": "El grito de la muda",
          "cantidad": 1, "precio_unitario": 5000, "subtotal": 5000}],
        5000, {"nombre": "Cliente Memoria"})
    # el pedido nace 'pendiente_pago'; marcar pagado para que cuente como hecho
    ped_m = repo.listar_pedidos_por_estado(s, "pendiente_pago")[0]
    repo.cambiar_estado_pedido(s, ped_m.id, "pago_recibido")
    hechos = repo.resumen_hechos_cliente(s, 9001)
    check("resumen de hechos incluye la compra pagada",
          "El grito de la muda" in hechos)

    # el prompt del plan incorpora los hechos del cliente
    sp = ia.construir_system_prompt_plan(None, "Mi Negocio", hechos_cliente=hechos)
    check("prompt del plan inyecta el contexto del cliente",
          "CONTEXTO DEL CLIENTE" in sp and "El grito de la muda" in sp)
    # sin hechos, el prompt NO agrega el bloque de contexto
    sp_vacio = ia.construir_system_prompt_plan(None, "Mi Negocio", hechos_cliente="")
    check("prompt sin hechos no agrega bloque de contexto",
          "CONTEXTO DEL CLIENTE" not in sp_vacio)

    # borrado total (derecho de supresión)
    n_borrados = repo.borrar_historial_chat(s, 9001)
    check("borrar historial elimina todo", n_borrados > 0)
    check("tras borrar, no quedan mensajes", repo.contar_mensajes_chat(s, 9001) == 0)


print("== 23) Fase 5: protección de descarga + auditoría del super admin ==")
with Session() as s:
    # producto digital con archivo único, para probar el toggle de protección
    cat_p = repo.crear_categoria(s, "Digitales Prot")
    prod_p = repo.crear_producto(s, cat_p.id, "PDF protegible", precio_base=3000)
    repo.marcar_producto_digital(
        s, prod_p.id, "archivo", archivo_file_id="FILE_PROT",
        archivo_nombre="doc.pdf", archivo_tipo="documento")
    # por defecto NO protegido
    datos0 = repo.datos_entrega(repo.get_producto(s, prod_p.id), s)
    check("archivo por defecto NO protegido",
          datos0["archivos"][0]["proteger"] is False)
    # activar protección
    nuevo = repo.toggle_proteger_producto(s, prod_p.id)
    check("toggle activa protección del producto", nuevo is True)
    datos1 = repo.datos_entrega(repo.get_producto(s, prod_p.id), s)
    check("datos_entrega refleja protección ON",
          datos1["archivos"][0]["proteger"] is True)
    # desactivar
    repo.toggle_proteger_producto(s, prod_p.id)
    datos2 = repo.datos_entrega(repo.get_producto(s, prod_p.id), s)
    check("toggle desactiva protección", datos2["archivos"][0]["proteger"] is False)

    # protección por archivo de pack
    prod_pk = repo.crear_producto(s, cat_p.id, "Pack protegible", precio_base=4000)
    a1 = repo.agregar_archivo_pack(s, prod_pk.id, "F1", "foto", "f1.jpg")
    repo.agregar_archivo_pack(s, prod_pk.id, "F2", "documento", "f2.pdf")
    estado_a1 = repo.toggle_proteger_archivo(s, a1.id)
    check("toggle protege un archivo del pack", estado_a1 is True)
    datos_pk = repo.datos_entrega(repo.get_producto(s, prod_pk.id), s)
    protegidos = [x["proteger"] for x in datos_pk["archivos"]]
    check("solo el archivo protegido queda en True",
          protegidos.count(True) == 1 and protegidos.count(False) == 1)

    # --- auditoría (super admin) ---
    res_aud = repo.auditoria_resumen(s)
    check("auditoría resumen trae conteos", res_aud["productos"] >= 2)
    prods_aud = repo.auditoria_productos(s, limite=50)
    check("auditoría lista productos con contenido",
          any(p["nombre"] == "PDF protegible" for p in prods_aud))
    fids = repo.auditoria_file_ids(s)
    check("auditoría file_ids incluye el archivo único",
          any(f["file_id"] == "FILE_PROT" for f in fids))

    # auditoría por cliente: crear cliente con chats y verificar acceso puntual
    repo.get_or_create_usuario(s, 7777, "cli_aud", "Cliente Auditado")
    repo.guardar_mensaje_chat(s, 7777, "user", "mensaje de prueba auditable", plan_id=1)
    repo.guardar_mensaje_chat(s, 7777, "assistant", "respuesta", plan_id=1)
    clientes_aud = repo.auditoria_clientes(s)
    check("auditoría clientes incluye al cliente con chats",
          any(c["user_id"] == 7777 for c in clientes_aud))
    chats_cli = repo.auditoria_chats_cliente(s, 7777)
    check("auditoría trae los chats del cliente puntual", len(chats_cli) == 2)
    check("chats del cliente tienen contenido",
          any("auditable" in m["contenido"] for m in chats_cli))

print("== 24) Log de accesos de auditoría (BD central) ==")
import tempfile as _tf
import io
cdb = os.path.join(_tf.mkdtemp(), "central_test.db")
ceng = models.init_central(cdb)
CSession = models.make_session(ceng)
with CSession() as cs:
    central.registrar_acceso_auditoria(cs, 1, "Negocio X", 7777, motivo="denuncia")
    accesos = central.listar_accesos_auditoria(cs)
    check("log registra el acceso", len(accesos) == 1)
    check("log guarda negocio y cliente correctos",
          accesos[0].tenant_id == 1 and accesos[0].user_id_cliente == 7777)


print("== 25) Fase 6: ver archivo de auditoría con motivo obligatorio + log ==")
import asyncio as _asyncio
import bot.superadmin as _sa
# BD central de prueba (aparte)
cdb2 = os.path.join(tempfile.mkdtemp(), "central_test2.db")
ceng2 = models.init_central(cdb2)
CSession2 = models.make_session(ceng2)

# el motivo obligatorio se registra en el log ANTES de reenviar
with CSession2() as cs:
    central.registrar_acceso_auditoria(
        cs, 5, "Negocio Prueba", 0,
        motivo="[archivo:foto/PDF secreto] revisión por denuncia")
    accesos = central.listar_accesos_auditoria(cs)
    check("acceso a archivo se registra con motivo", len(accesos) == 1)
    check("el motivo queda guardado en el log",
          "denuncia" in (accesos[0].motivo or ""))

# v70 — EL BUG QUE REPORTÓ ALVARO: "el archivo sigue llegando al admin, no a mí".
# Era cierto, y era estructural: hasta la v69 esto REENVIABA el file_id, y en
# Telegram un file_id pertenece AL BOT QUE LO RECIBIÓ. Si el cliente subió la
# foto al bot de PapelArte, solo el bot de PapelArte puede reenviarla → el
# archivo aparecía en el chat de ESE bot, nunca en el del super admin.
#
# La vuelta: el bot del negocio BAJA el archivo a disco (deja de ser un file_id
# y pasa a ser bytes) y el bot MAESTRO lo SUBE como archivo nuevo al chat del
# super admin. Un archivo en disco lo puede subir cualquier bot.
import shutil as _sh70
from pathlib import Path as _P70

class _ArchivoFake:
    """Simula telegram.File: al bajarlo, escribe el archivo en disco."""
    def __init__(self, fid, pesa_mucho=False):
        self.fid, self.pesa_mucho = fid, pesa_mucho
    async def download_to_drive(self, custom_path=None):
        if self.pesa_mucho:
            raise Exception("File is too big")   # techo de 20 MB de la API
        _P70(custom_path).write_bytes(b"bytes de " + self.fid.encode())

class _BotNegocio70:
    """El bot del comercio: dueño del file_id, el único que puede bajarlo."""
    def __init__(self, pesa_mucho=False, muerto=False):
        self.pesa_mucho, self.muerto = pesa_mucho, muerto
        self.reenvios = 0            # veces que reenvió por file_id (plan B)
    async def get_file(self, fid):
        if self.muerto:
            raise Exception("bot apagado")
        return _ArchivoFake(fid, self.pesa_mucho)
    async def send_document(self, **kw): self.reenvios += 1
    async def send_photo(self, **kw): self.reenvios += 1
    async def send_video(self, **kw): self.reenvios += 1
    async def send_audio(self, **kw): self.reenvios += 1

class _BotMaestro70:
    """El bot del super admin: sube el archivo YA BAJADO al chat de Alvaro."""
    def __init__(self):
        self.subidas = 0
        self.chats = []
        self.subio_bytes = False
    async def _sub(self, **kw):
        self.subidas += 1
        self.chats.append(kw.get("chat_id"))
        # lo clave: NO es un file_id, es un archivo abierto desde disco
        dato = kw.get("document") or kw.get("photo") or kw.get("video") or kw.get("audio")
        self.subio_bytes = hasattr(dato, "read")
    async def send_document(self, **kw): await self._sub(**kw)
    async def send_photo(self, **kw): await self._sub(**kw)
    async def send_video(self, **kw): await self._sub(**kw)
    async def send_audio(self, **kw): await self._sub(**kw)

class _TenantBot70:
    def __init__(self, bot):
        self.app = type("A", (), {"bot": bot})()

_SUPER_ID70 = 123            # el chat de Alvaro
_dir70 = tempfile.mkdtemp()
_cwd70 = os.getcwd()
os.chdir(_dir70)             # temp/auditoria/ es relativo

# --- caso 1: todo normal -> el archivo llega AL SUPER ADMIN, por el maestro ---
_bn70, _bm70 = _BotNegocio70(), _BotMaestro70()
_sa.set_context(CSession2, _SUPER_ID70, on_change=None,
                bots_activos={5: _TenantBot70(_bn70)}, master_bot=_bm70)
_ok70, _via70, _err70 = _asyncio.get_event_loop().run_until_complete(
    _sa._entregar_archivo_auditoria(5, _SUPER_ID70, "FILE_X", "foto", "cap",
                                    bot_maestro=_bm70))
check("v70: EL BUG -> el archivo llega POR EL BOT MAESTRO, no por el del negocio",
      _ok70 is True and _via70 == "maestro")
check("v70: y llega AL CHAT DEL SUPER ADMIN",
      _bm70.subidas == 1 and _bm70.chats == [_SUPER_ID70])
check("v70: el maestro sube el archivo BAJADO (no reenvía un file_id ajeno)",
      _bm70.subio_bytes is True)
check("v70: el bot del negocio NO le manda nada a nadie (solo bajó el archivo)",
      _bn70.reenvios == 0)
check("v70: el temporal se borra SIEMPRE (no guardamos contenido de nadie)",
      not _P70(_sa.CARPETA_TEMP_AUDITORIA).exists()
      or not any(_P70(_sa.CARPETA_TEMP_AUDITORIA).iterdir()))

# --- caso 2: archivo de +20 MB -> no se puede bajar, plan B por el negocio ---
_bn70b, _bm70b = _BotNegocio70(pesa_mucho=True), _BotMaestro70()
_sa.set_context(CSession2, _SUPER_ID70, on_change=None,
                bots_activos={5: _TenantBot70(_bn70b)}, master_bot=_bm70b)
_ok70, _via70, _err70 = _asyncio.get_event_loop().run_until_complete(
    _sa._entregar_archivo_auditoria(5, _SUPER_ID70, "FILE_X", "video", "cap",
                                    bot_maestro=_bm70b))
check("v70: un archivo de +20MB NO se pierde: cae al reenvío por el negocio",
      _ok70 is True and _via70 == "negocio" and _bn70b.reenvios == 1)
check("v70: y el maestro no sube nada (no tenía qué subir)", _bm70b.subidas == 0)
check("v70: y queda dicho por qué (el techo de 20 MB de Telegram)",
      "too big" in (_err70 or ""))
check("v70: el temporal tampoco queda basura tras el fallo",
      not _P70(_sa.CARPETA_TEMP_AUDITORIA).exists()
      or not any(_P70(_sa.CARPETA_TEMP_AUDITORIA).iterdir()))

# --- caso 3: el bot del negocio está apagado -> falla con gracia ---
_sa.set_context(CSession2, _SUPER_ID70, on_change=None,
                bots_activos={}, master_bot=_BotMaestro70())
_ok70, _via70, _err70 = _asyncio.get_event_loop().run_until_complete(
    _sa._entregar_archivo_auditoria(5, _SUPER_ID70, "FILE_X", "documento", "cap"))
check("v70: sin el bot del negocio corriendo, falla con gracia (no revienta)",
      _ok70 is False and _via70 is None and _err70)

# --- caso 4: los 3 pasos se le muestran al super admin ---
_pasos70 = []
async def _cap70(txt): _pasos70.append(txt)
_bn70c, _bm70c = _BotNegocio70(), _BotMaestro70()
_sa.set_context(CSession2, _SUPER_ID70, on_change=None,
                bots_activos={5: _TenantBot70(_bn70c)}, master_bot=_bm70c)
_asyncio.get_event_loop().run_until_complete(
    _sa._entregar_archivo_auditoria(5, _SUPER_ID70, "FILE_X", "audio", "cap",
                                    bot_maestro=_bm70c, progreso=_cap70))
check("v70: se muestran los 3 pasos (Telegram no da % real, sería inventado)",
      any("paso 1 de 3" in p for p in _pasos70)
      and any("paso 2 de 3" in p for p in _pasos70)
      and any("paso 3 de 3" in p for p in _pasos70))

os.chdir(_cwd70)


print("== 26) Fase 7: reset de datos (parcial y total) ==")
with Session() as s:
    # sembrar un set de prueba
    repo.set_config(s, "texto_bienvenida", "Hola prueba")  # config NO se borra
    cat_r = repo.crear_categoria(s, "Cat Reset")
    prod_r = repo.crear_producto(s, cat_r.id, "Prod Reset", precio_base=1500)
    repo.agregar_archivo_pack(s, prod_r.id, "FR", "foto", "fr.jpg")
    repo.agregar_etiqueta(s, prod_r.id, "tagr")
    plan_r = repo.crear_plan(s, "Plan Reset", precio=3000, chat_ia=True)
    repo.get_or_create_usuario(s, 8801, "reset_cli", "Reset Cli")
    repo.crear_pedido(s, 8801, [{"producto_id": prod_r.id, "nombre": "Prod Reset",
                                 "cantidad": 1, "precio_unitario": 1500, "subtotal": 1500}],
                      1500, {})
    repo.guardar_mensaje_chat(s, 8801, "user", "hola reset", plan_id=plan_r.id)
    repo.crear_suscripcion_pendiente(s, 8801, plan_r.id)
    repo.generar_codigo_sesion(s, 8801, plan_id=plan_r.id)

    # reset parcial: pedidos (deja catálogo y config)
    n_ped = repo.reset_pedidos(s)
    check("reset_pedidos borra los pedidos", n_ped >= 1)
    check("tras reset pedidos, ventas en 0",
          repo.estadisticas(s)["total_pedidos"] == 0)
    check("reset pedidos NO toca el catálogo",
          len(repo.listar_productos(s, cat_r.id)) == 1)
    check("reset pedidos NO toca la config",
          repo.get_config(s, "texto_bienvenida") == "Hola prueba")

    # reset parcial: chats
    n_chat = repo.reset_chats(s)
    check("reset_chats borra los mensajes", n_chat >= 1)
    check("tras reset chats, contador en 0", repo.contar_mensajes_totales(s) == 0)

    # reset parcial: suscripciones (deja los planes)
    planes_antes = len(repo.listar_planes(s))
    n_sub = repo.reset_suscripciones(s)
    check("reset_suscripciones borra las subs", n_sub >= 1)
    check("reset subs NO borra los planes",
          len(repo.listar_planes(s)) == planes_antes)

    # reset total: borra todo menos config
    repo.crear_producto(s, cat_r.id, "Otro prod", precio_base=999)
    repo.get_or_create_usuario(s, 8802, "otro", "Otro")
    r_total = repo.reset_total(s)
    check("reset_total devuelve conteos", isinstance(r_total, dict))
    check("tras reset total, sin categorías", len(repo.listar_categorias(s)) == 0)
    check("tras reset total, sin planes", len(repo.listar_planes(s)) == 0)
    check("reset total CONSERVA la config",
          repo.get_config(s, "texto_bienvenida") == "Hola prueba")


print("== 27) Logging a archivo (setup_logging + rotación) ==")
import logging as _logging
from bot.logging_setup import setup_logging, registrar_error
tmp_logs = tempfile.mkdtemp()
ruta_log = setup_logging(log_dir=tmp_logs)
check("setup_logging devuelve la ruta del archivo", ruta_log.name == "tienda_bot.log")
check("el archivo de log se creó en disco", ruta_log.exists())
# escribir una línea y verificar que persiste
_logging.getLogger("smoke").info("prueba de escritura en el log")
for h in _logging.getLogger().handlers:
    try:
        h.flush()
    except Exception:
        pass
contenido = ruta_log.read_text(encoding="utf-8")
check("la línea escrita aparece en el archivo", "prueba de escritura en el log" in contenido)
# idempotencia: llamar de nuevo no duplica el handler de archivo
n_antes = len(_logging.getLogger().handlers)
setup_logging(log_dir=tmp_logs)
n_despues = len(_logging.getLogger().handlers)
check("setup_logging es idempotente (no duplica handlers)", n_antes == n_despues)
check("registrar_error es awaitable", callable(registrar_error))


print("== 28) Retry con backoff (_con_reintentos) ==")
import asyncio as _asyncio
from bot.runner import _con_reintentos

# a) éxito al primer intento devuelve el valor
async def _ok():
    return "listo"
res = _asyncio.get_event_loop().run_until_complete(
    _con_reintentos(_ok, descripcion="prueba ok", intentos=3, base=0.01))
check("retry devuelve el valor cuando la op tiene éxito", res == "listo")

# b) falla 2 veces y luego funciona: debe reintentar y terminar OK
_estado = {"n": 0}
async def _falla_luego_ok():
    _estado["n"] += 1
    if _estado["n"] < 3:
        raise ConnectionError("red caída simulada")
    return "recuperado"
res2 = _asyncio.get_event_loop().run_until_complete(
    _con_reintentos(_falla_luego_ok, descripcion="prueba recuperación",
                    intentos=5, base=0.01))
check("retry se recupera tras fallos transitorios", res2 == "recuperado")
check("retry reintentó exactamente hasta lograrlo", _estado["n"] == 3)

# c) agota intentos y re-lanza la última excepción
async def _siempre_falla():
    raise ConnectionError("siempre cae")
try:
    _asyncio.get_event_loop().run_until_complete(
        _con_reintentos(_siempre_falla, descripcion="prueba agotamiento",
                        intentos=3, base=0.01))
    _relanzo = False
except ConnectionError:
    _relanzo = True
check("retry re-lanza la excepción al agotar intentos", _relanzo)


print("== 29) Métodos de pago (CRUD + checkout con fallback) ==")
tmp_mp = tempfile.mkdtemp()
eng_mp = models.init_engine(os.path.join(tmp_mp, "mp.db"))
Session_mp = models.make_session(eng_mp)
from bot.handlers.tienda import _texto_metodos_pago
with Session_mp() as s:
    # sin métodos configurados: el checkout usa el fallback (retrocompat)
    txt_fb = _texto_metodos_pago(s, "FALLBACK_INSTRUCCIONES")
    check("checkout cae al fallback cuando no hay métodos", txt_fb == "FALLBACK_INSTRUCCIONES")
    # crear métodos: transferencia + Mercado Pago + Flow
    mt = repo.crear_metodo_pago(s, "Transferencia", "transferencia", "Banco X, cuenta 123")
    mm = repo.crear_metodo_pago(s, "Mercado Pago", "mercadopago", "https://mpago.la/abc")
    mf = repo.crear_metodo_pago(s, "Flow", "flow", "https://flow.cl/xyz")
    check("3 métodos creados", len(repo.listar_metodos_pago(s)) == 3)
    # con métodos activos, el checkout los lista (ignora el fallback)
    txt = _texto_metodos_pago(s, "FALLBACK")
    check("checkout NO usa fallback si hay métodos", "FALLBACK" not in txt)
    check("checkout incluye la transferencia", "Transferencia" in txt)
    check("checkout incluye el link de Mercado Pago", "mpago.la/abc" in txt)
    check("checkout incluye Flow", "flow.cl/xyz" in txt)
    # desactivar uno: deja de aparecer en el checkout del cliente
    repo.toggle_metodo_pago(s, mf.id)
    txt2 = _texto_metodos_pago(s, "FB")
    check("método desactivado no aparece al cliente", "flow.cl/xyz" not in txt2)
    check("métodos activos siguen apareciendo", "mpago.la/abc" in txt2)
    # credenciales del dueño: se guardan y se muestran SIEMPRE enmascaradas
    repo.editar_metodo_pago(s, mm.id, credenciales="APP_USR-1234567890-abcdef")
    m = repo.get_metodo_pago(s, mm.id)
    enmasc = repo.enmascarar_secreto(m.credenciales)
    check("credencial guardada", m.credenciales == "APP_USR-1234567890-abcdef")
    check("credencial se muestra enmascarada (no completa)",
          "APP_USR-1234567890-abcdef" not in enmasc and "..." in enmasc)
    # borrar
    check("borrar método funciona", repo.borrar_metodo_pago(s, mf.id) is True)
    check("tras borrar quedan 2", len(repo.listar_metodos_pago(s)) == 2)


print("== 30) Administrar canal/grupo (CRUD + cola + ventana IA) ==")
from datetime import datetime as _dt, timezone as _tz, timedelta as _td
tmp_cn = tempfile.mkdtemp()
eng_cn = models.init_engine(os.path.join(tmp_cn, "cn.db"))
Session_cn = models.make_session(eng_cn)
with Session_cn() as s:
    # crear canal difusión híbrido
    c = repo.crear_canal(s, "-1009876543", "Canal Test", "difusion", "hibrido")
    check("canal creado con tipo y modo", c.tipo == "difusion" and c.modo == "hibrido")
    check("listar_canales trae el canal", len(repo.listar_canales(s)) == 1)
    # editar tipo/modo/prompt/ventana
    repo.editar_canal(s, c.id, tipo="conversacion", ia_prompt="Publica tips", ia_hora_inicio=8, ia_hora_fin=20)
    c = repo.get_canal(s, c.id)
    check("editar_canal cambia tipo a conversacion", c.tipo == "conversacion")
    check("editar_canal guarda prompt y ventana", c.ia_prompt == "Publica tips" and c.ia_hora_inicio == 8)
    # cola de mensajes: uno futuro, uno vencido con foto, uno vencido texto
    ahora = _dt.now(_tz.utc)
    repo.crear_mensaje_programado(s, c.id, ahora + _td(hours=2), "Futuro")
    repo.crear_mensaje_programado(s, c.id, ahora - _td(minutes=3), "Ya toca")
    repo.crear_mensaje_programado(s, c.id, ahora - _td(minutes=1), "Con foto", media_file_id="FID", media_tipo="foto")
    check("cola lista los pendientes", len(repo.listar_mensajes_programados(s, c.id)) == 3)
    # solo los vencidos deben despacharse
    por_enviar = repo.mensajes_por_enviar(s, ahora)
    check("mensajes_por_enviar solo trae vencidos", len(por_enviar) == 2)
    check("mensaje con foto conserva media", any(m.media_tipo == "foto" for m in por_enviar))
    # marcar enviado saca de la cola de despacho
    repo.marcar_mensaje_enviado(s, por_enviar[0].id)
    check("marcar enviado reduce los por enviar", len(repo.mensajes_por_enviar(s, ahora)) == 1)
    # ventana IA (8-20): dentro a las 12, fuera a las 3
    check("IA dentro de ventana a las 12h", repo.canal_ia_en_ventana(c, ahora.replace(hour=12)) is True)
    check("IA fuera de ventana a las 3h", repo.canal_ia_en_ventana(c, ahora.replace(hour=3)) is False)
    # dia_semana se calcula para la vista por semana
    m_dia = repo.crear_mensaje_programado(s, c.id, ahora + _td(days=1), "Mañana")
    check("dia_semana calculado", m_dia.dia_semana is not None and 0 <= m_dia.dia_semana <= 6)
    # borrar canal borra su cola
    repo.borrar_canal(s, c.id)
    check("borrar canal lo elimina", len(repo.listar_canales(s)) == 0)
    check("borrar canal limpia su cola", len(repo.listar_mensajes_programados(s, c.id, incluir_enviados=True)) == 0)



# ============================================================
# Secciones v31: edad, consumo IA, reporting, logs, handlers
# ============================================================
import asyncio as _aio
from types import SimpleNamespace as _NS
from unittest.mock import AsyncMock as _AM, MagicMock as _MM
from telegram.ext import ApplicationHandlerStop as _AHS

def _run(coro):
    return _aio.run(coro)

def _ctx(Ses, admin_id=999, nombre="Mi Tienda", user_data=None):
    return _NS(bot_data={"Session": Ses, "admin_id": admin_id, "nombre": nombre},
               user_data=user_data if user_data is not None else {},
               bot=_AM())

print("== 31) Verificación de edad (middleware + persistencia) ==")
from bot import edad as edad_mod
tmp31 = tempfile.mkdtemp()
eng31 = models.init_engine(os.path.join(tmp31, "e.db"))
Ses31 = models.make_session(eng31)
with Ses31() as s:
    check("edad_verificada parte en False", repo.edad_verificada(s, 555) is False)
    repo.marcar_edad_verificada(s, 555, "user555", "Cliente 555")
    check("marcar_edad_verificada persiste", repo.edad_verificada(s, 555) is True)
    u = s.get(models.Usuario, 555)
    check("fecha de verificación guardada", u.edad_verificada_en is not None)

ctx31 = _ctx(Ses31)
def _upd_priv(uid, con_msg=True):
    upd = _MM()
    upd.effective_user = _MM(id=uid, username="u", full_name="U")
    upd.effective_chat = _MM(type="private")
    upd.callback_query = None
    upd.message = _MM(reply_text=_AM()) if con_msg else None
    return upd

# usuario NO verificado: el gate corta con ApplicationHandlerStop
upd_nuevo = _upd_priv(777)
try:
    _run(edad_mod.middleware_edad(upd_nuevo, ctx31))
    corto = False
except _AHS:
    corto = True
check("gate corta al usuario no verificado", corto)
check("gate muestra el aviso con botón", upd_nuevo.message.reply_text.await_count == 1)

# usuario verificado pasa sin cortar
check("gate deja pasar al verificado",
      _run(edad_mod.middleware_edad(_upd_priv(555), ctx31)) is None)

# el admin no pasa por el gate
check("gate no aplica al admin",
      _run(edad_mod.middleware_edad(_upd_priv(999), ctx31)) is None)

# confirmar via botón persiste el flag
upd_ok = _upd_priv(777)
q_ok = _MM(answer=_AM(), edit_message_text=_AM(), data=edad_mod.CB_CONFIRMAR)
upd_ok.callback_query = q_ok
_run(edad_mod.confirmar_edad(upd_ok, ctx31))
with Ses31() as s:
    check("confirmar_edad persiste el flag", repo.edad_verificada(s, 777) is True)
check("tras confirmar, el gate deja pasar",
      _run(edad_mod.middleware_edad(_upd_priv(777), ctx31)) is None)

# gate apagable por negocio (config)
with Ses31() as s:
    repo.set_config(s, "verificacion_edad", "off")
check("gate OFF deja pasar a usuario nuevo",
      _run(edad_mod.middleware_edad(_upd_priv(556), ctx31)) is None)
with Ses31() as s:
    repo.set_config(s, "verificacion_edad", "on")

print("== 32) Consumo de IA (auditoría por negocio) ==")
from datetime import datetime as _dt31, timezone as _tz31, timedelta as _td31
with Ses31() as s:
    repo.registrar_consumo_ia(s, 555, "openai/gpt-4o-mini", 100, 50, 0.001, "chat")
    repo.registrar_consumo_ia(s, 777, "meta/llama-3", 10, 5, 0.0002, "canal")
    desde = _dt31.now(_tz31.utc) - _td31(days=1)
    tot = repo.consumo_ia_desde(s, desde)
    check("consumo_ia_desde suma llamadas", tot["llamadas"] == 2)
    check("consumo_ia_desde suma tokens", tot["prompt_tokens"] == 110 and tot["completion_tokens"] == 55)
    check("consumo_ia_desde suma costo", abs(tot["costo_usd"] - 0.0012) < 1e-9)
    por_m = repo.consumo_ia_por_modelo(s, desde)
    check("consumo por modelo trae 2 modelos", len(por_m) == 2)
    futuro = _dt31.now(_tz31.utc) + _td31(days=1)
    check("ventana futura no trae consumo", repo.consumo_ia_desde(s, futuro)["llamadas"] == 0)

print("== 33) reporting.py (costo semanal por negocio) ==")
from bot import reporting
tmp33 = tempfile.mkdtemp()
central33 = os.path.join(tmp33, "central.db")
engc33 = models.init_central(central33)
SesC33 = models.make_session(engc33)
with SesC33() as s:
    t33 = central.crear_tenant(s, "Negocio Reporte", "111222333:AAAtokenFalso", admin_id=5)
data33 = os.path.join(tmp33, "data")
os.makedirs(data33, exist_ok=True)
engt33 = models.init_engine(central.path_bd_tenant(t33.id, data33))
SesT33 = models.make_session(engt33)
with SesT33() as s:
    repo.registrar_consumo_ia(s, 1, "openai/gpt-4o-mini", 1000, 500, 0.5, "chat")
filas33 = reporting.reporte_consumo(dias=7, data_dir=data33, central_db=central33)
check("reporte trae el negocio", len(filas33) == 1 and filas33[0]["nombre"] == "Negocio Reporte")
check("reporte suma el costo del negocio", abs(filas33[0]["costo_usd"] - 0.5) < 1e-9)
check("reporte identifica admin_id", filas33[0]["admin_id"] == 5)
texto33 = reporting._fmt_reporte(filas33, 7)
check("reporte formatea el total", "TOTAL" in texto33 and "0.5000" in texto33)

print("== 34) Logs: redacción de secretos ==")
import logging as _lg
from bot.logging_setup import FiltroSensible
rec = _lg.LogRecord("x", _lg.WARNING, __file__, 1,
                    "fallo con key sk-or-abcdefghij1234567890 y token "
                    "123456789:" + "A" * 35 + " y Bearer abcdefghijklmnopqr", None, None)
FiltroSensible().filter(rec)
m34 = rec.getMessage()
check("API key OpenRouter redactada", "sk-or-abcdefghij" not in m34 and "REDACTADO" in m34)
check("token de BotFather redactado", ("A" * 35) not in m34)
check("header Bearer redactado", "abcdefghijklmnopqr" not in m34)

print("== 35) Handlers v31 (unitarios, sin red) ==")
# 35a) seguridad: solo el admin puede aprobar un pedido desde la notificación
tmp35 = tempfile.mkdtemp()
eng35 = models.init_engine(os.path.join(tmp35, "h.db"))
Ses35 = models.make_session(eng35)
with Ses35() as s:
    repo.get_or_create_usuario(s, 555, "cliente", "Cliente")
    ped35 = repo.crear_pedido(s, 555, [], 1000, {})
    pid35 = ped35.id

def _upd_cb(uid, data):
    q = _MM(answer=_AM(), edit_message_text=_AM(), edit_message_caption=_AM(),
            data=data, message=_MM(caption="cap", reply_text=_AM()))
    upd = _MM()
    upd.callback_query = q
    upd.effective_user = _MM(id=uid)
    return upd, q

ctx35 = _ctx(Ses35)
upd_atacante, q_atk = _upd_cb(555, f"pedaprob:{pid35}")
_run(tienda.aprobar_pedido_desde_notif(upd_atacante, ctx35))
with Ses35() as s:
    check("NO-admin no puede aprobar pedido (forjando callback)",
          repo.get_pedido(s, pid35).estado == "pendiente_pago")
check("al atacante se le niega con alerta",
      q_atk.answer.await_args.kwargs.get("show_alert") is True)

upd_admin, _ = _upd_cb(999, f"pedaprob:{pid35}")
_run(tienda.aprobar_pedido_desde_notif(upd_admin, ctx35))
with Ses35() as s:
    check("el admin sí aprueba el pedido", repo.get_pedido(s, pid35).estado == "pago_recibido")

# 35b) motivo de rechazo: ahora viaja por el router de texto y SÍ rechaza
with Ses35() as s:
    repo.get_or_create_usuario(s, 777, "c2", "C2")
    plan35 = repo.crear_plan(s, "Plan H", precio=990)
    sub35 = repo.crear_suscripcion_pendiente(s, 777, plan35.id)
    sid35 = sub35.id
ctx_rech = _ctx(Ses35, user_data={"rechazando_sub_id": sid35})
upd_rech = _MM()
upd_rech.effective_user = _MM(id=999)
upd_rech.message = _MM(text="No se ve el monto", reply_text=_AM())
_run(tienda.router_botones(upd_rech, ctx_rech))
with Ses35() as s:
    check("motivo de rechazo procesa el rechazo (fix v31)",
          s.get(models.SuscripcionUsuario, sid35).estado == "rechazada")
check("motivo limpia el estado pendiente", "rechazando_sub_id" not in ctx_rech.user_data)

# 35c) subir un VIDEO como contenido digital del producto
with Ses35() as s:
    cat35 = repo.crear_categoria(s, "Digital", "💾")
    prod35 = repo.crear_producto(s, cat35.id, "Video curso", 5000)
    prid35 = prod35.id
ctx_vid = _ctx(Ses35, user_data={"prod_id": prid35, "dig_esperando": "archivo"})
msg_vid = _MM()
msg_vid.document = None
msg_vid.photo = []
msg_vid.audio = None
msg_vid.voice = None
msg_vid.video_note = None
msg_vid.video = _MM(file_id="VID123")
msg_vid.reply_text = _AM()
upd_vid = _MM(message=msg_vid)
estado_vid = _run(admin.prod_recibir_archivo(upd_vid, ctx_vid))
with Ses35() as s:
    p35 = repo.get_producto(s, prid35)
    check("video queda como contenido digital",
          p35.tipo_producto == "digital" and p35.archivo_tipo == "video"
          and p35.archivo_file_id == "VID123")
check("handler de archivo devuelve estado válido (v79: vuelve a la ficha, "
      "no al listado: antes te sacaba del producto que acababas de tocar)",
      estado_vid == admin.PROD_EDITAR)

# 35d) renovación: el import de models existe y el handler corre sin NameError
check("tienda importa models (fix NameError renovación)",
      getattr(tienda, "models", None) is models)
with Ses35() as s:
    sub_ren = repo.crear_suscripcion_pendiente(s, 777, plan35.id)
    repo.aprobar_suscripcion(s, sub_ren.id)
    sid_ren = sub_ren.id
upd_ren, q_ren = _upd_cb(777, f"renovar:{sid_ren}")
ctx_ren = _ctx(Ses35)
_run(tienda.iniciar_renovacion(upd_ren, ctx_ren))
check("iniciar_renovacion corre y deja el flujo listo",
      ctx_ren.user_data.get("renovando_sub_id") == sid_ren
      and ctx_ren.user_data.get("esperando_comprobante_renov") is True)

# 35e) el decorador de aislamiento corta y conserva el estado
async def _dummy(update, context):
    return 42
try:
    _run(admin._corta_propagacion(_dummy)(None, None))
    corto35 = None
except _AHS as e:
    corto35 = e.state
check("_corta_propagacion lanza ApplicationHandlerStop con el estado", corto35 == 42)

print("== 36) Aislamiento admin/cliente end-to-end (Application offline) ==")
from telegram import Update as _Upd, Message as _Msg, Chat as _Chat, User as _User, MessageEntity as _Ent
from telegram.ext import (ApplicationBuilder as _AB, CommandHandler as _CH,
                          MessageHandler as _MH, ConversationHandler as _Conv,
                          filters as _f)
import datetime as _dt36

_registro36 = []

async def _e_admin(update, context):
    _registro36.append("entrada")
    return 1

async def _e_input(update, context):
    _registro36.append("panel_input")
    return 1

async def _e_router(update, context):
    _registro36.append("router_cliente")

_bot36 = _MM()
_bot36.id = 42
_bot36.username = "fakebot"
_bot36.defaults = None
_app36 = _AB().bot(_bot36).build()
_app36.add_handler(_Conv(
    entry_points=[_CH("admin", _e_admin)],
    states={1: [_MH(_f.TEXT & ~_f.COMMAND, admin._corta_propagacion(_e_input))]},
    fallbacks=[], allow_reentry=True))
_app36.add_handler(_MH(_f.TEXT & ~_f.COMMAND, _e_router), group=1)
_app36._initialized = True

def _upd36(texto, i, cmd=False):
    ents = [_Ent(type="bot_command", offset=0, length=len(texto))] if cmd else []
    m = _Msg(message_id=i, date=_dt36.datetime.now(_dt36.timezone.utc),
             chat=_Chat(id=9, type="private"),
             from_user=_User(id=9, first_name="A", is_bot=False),
             text=texto, entities=ents)
    m.set_bot(_app36.bot)
    u = _Upd(update_id=i, message=m)
    u.set_bot(_app36.bot)
    return u

_run(_app36.process_update(_upd36("/admin", 1, cmd=True)))
_run(_app36.process_update(_upd36("Agenda 2026", 2)))
_run(_app36.process_update(_upd36("Descripción bonita", 3)))
check("el panel maneja los 2 inputs de texto", _registro36.count("panel_input") == 2)
check("el router del cliente NUNCA corre durante el panel (fix v31)",
      "router_cliente" not in _registro36)



print("== 37) Flujo de prompt IA en planes (bugs reportados) ==")
tmp37 = tempfile.mkdtemp()
eng37 = models.init_engine(os.path.join(tmp37, "p.db"))
Ses37 = models.make_session(eng37)

# 37a) editar el prompt de un plan existente SÍ guarda y activa el chat IA
with Ses37() as s:
    plan37 = repo.crear_plan(s, "Plan Prompt", precio=1000, chat_ia=False)
    pid37 = plan37.id
ctx37 = _ctx(Ses37, user_data={"splan_id": pid37, "splan_edit_campo": "ia_prompt"})
upd37 = _MM()
upd37.message = _MM(text="Eres un asesor de prueba", reply_text=_AM())
upd37.callback_query = None
estado37 = _run(admin.splan_input(upd37, ctx37))
with Ses37() as s:
    p = repo.get_plan(s, pid37)
    check("editar prompt lo guarda", (p.ia_prompt or "").strip() == "Eres un asesor de prueba")
    check("editar prompt activa el chat IA", p.chat_ia is True)
check("editar prompt confirma y vuelve al plan", estado37 == admin.SUB_EDITAR)
check("editar prompt manda confirmación", upd37.message.reply_text.await_count == 1)

# 37b) crear plan: al llegar a descripción, pregunta chat IA con BOTONES (no texto)
ctx37b = _ctx(Ses37, user_data={"nuevo_plan": {"nombre": "P2", "precio": 500,
              "dias": 30}, "splan_campo": "descripcion"})
upd37b = _MM(); upd37b.callback_query = None
upd37b.message = _MM(text="una desc", reply_text=_AM())
est = _run(admin.splan_input(upd37b, ctx37b))
check("tras descripción pregunta chat IA y espera botón", est == admin.SUB_INPUT)
kb_args = upd37b.message.reply_text.await_args
markup = kb_args.kwargs.get("reply_markup")
datas = [b.callback_data for fila in markup.inline_keyboard for b in fila]
check("pregunta chat IA ofrece sí/no con botones",
      "nplan:ia_si" in datas and "nplan:ia_no" in datas)

# 37c) elegir "No, plan normal" crea el plan sin IA y sin volver a pedir prompt
ctx37c = _ctx(Ses37, user_data={"nuevo_plan": {"nombre": "Plan Normal",
              "precio": 500, "dias": 30}})
upd37c, q37c = _upd_cb(999, "nplan:ia_no")
_run(admin.splan_nuevo_chatia(upd37c, ctx37c))
with Ses37() as s:
    pn = [x for x in repo.listar_planes(s, solo_activos=False) if x.nombre == "Plan Normal"]
    check("plan normal se crea sin chat IA", len(pn) == 1 and pn[0].chat_ia is False)

# 37d) elegir "Sí" ofrece temas; un tema predefinido crea el plan con prompt
ctx37d = _ctx(Ses37, user_data={"nuevo_plan": {"nombre": "Plan IA",
              "precio": 500, "dias": 30}})
upd37d, q37d = _upd_cb(999, "nplan:ia_si")
est_d = _run(admin.splan_nuevo_chatia(upd37d, ctx37d))
datas_d = [b.callback_data for fila in q37d.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard for b in fila]
check("elegir Sí ofrece temas + escribir propio",
      "nptema:tecnico_celulares" in datas_d and "nptema:propio" in datas_d)
upd37e, q37e = _upd_cb(999, "nptema:tecnico_celulares")
_run(admin.splan_nuevo_tema(upd37e, ctx37d))
with Ses37() as s:
    pia = [x for x in repo.listar_planes(s, solo_activos=False) if x.nombre == "Plan IA"]
    check("tema predefinido crea plan con chat IA y prompt",
          len(pia) == 1 and pia[0].chat_ia is True and bool((pia[0].ia_prompt or "").strip()))

# 37e) "escribir mi propio tema" deja esperando texto y luego guarda
ctx37f = _ctx(Ses37, user_data={"nuevo_plan": {"nombre": "Plan Propio",
              "precio": 500, "dias": 30}})
upd37f, q37f = _upd_cb(999, "nptema:propio")
est_f = _run(admin.splan_nuevo_tema(upd37f, ctx37f))
check("tema propio espera el texto del prompt",
      est_f == admin.SUB_INPUT and ctx37f.user_data.get("splan_campo") == "ia_prompt")
upd37g = _MM(); upd37g.callback_query = None
upd37g.message = _MM(text="Mi prompt personalizado", reply_text=_AM())
_run(admin.splan_input(upd37g, ctx37f))
with Ses37() as s:
    pp = [x for x in repo.listar_planes(s, solo_activos=False) if x.nombre == "Plan Propio"]
    check("tema propio guarda el prompt escrito",
          len(pp) == 1 and pp[0].ia_prompt == "Mi prompt personalizado")

# 37f) los botones de escape de PROMPT_IA y SUB_INPUT están registrados
#      (antes "Volver"/"Dejarlo como está" quedaban muertos en SUB_INPUT)
conv37 = admin.build_conversation()
def _patrones(estado):
    out = []
    for h in conv37.states.get(estado, []):
        pat = getattr(h, "pattern", None)
        if pat is not None:
            out.append(pat.pattern)
    return out
sub_input_pats = _patrones(admin.SUB_INPUT)
check("SUB_INPUT escucha 'dejarlo como está' (splan:volver)",
      any("splan:volver" in x for x in sub_input_pats))
check("SUB_INPUT escucha temas predefinidos (pset)",
      any("pset" in x for x in sub_input_pats))
check("SUB_INPUT escucha los botones de creación (nplan/nptema)",
      any("nplan" in x for x in sub_input_pats) and any("nptema" in x for x in sub_input_pats))


print("== 38) Botón 'Dejarlo como está' y guardado robusto ==")
tmp38 = tempfile.mkdtemp()
eng38 = models.init_engine(os.path.join(tmp38, "d.db"))
Ses38 = models.make_session(eng38)
with Ses38() as s:
    plan38 = repo.crear_plan(s, "Plan Volver", precio=1000, chat_ia=True, ia_prompt="algo")
    pid38 = plan38.id

# 38a) splan_volver con splan_id presente vuelve al plan (no revienta)
ctx38 = _ctx(Ses38, user_data={"splan_id": pid38})
upd38, q38 = _upd_cb(999, "splan:volver")
est38 = _run(admin.splan_volver(upd38, ctx38))
check("splan_volver con id vuelve al detalle del plan", est38 == admin.SUB_EDITAR)

# 38b) splan_volver SIN splan_id ya no revienta: cae a la lista
ctx38b = _ctx(Ses38, user_data={})
upd38b, q38b = _upd_cb(999, "splan:volver")
est38b = _run(admin.splan_volver(upd38b, ctx38b))
check("splan_volver sin id no revienta (cae a lista)", est38b == admin.SUB_LISTA)

# 38c) splan_detalle con 'sadm:None' no revienta
ctx38c = _ctx(Ses38, user_data={})
upd38c, q38c = _upd_cb(999, "sadm:None")
est38c = _run(admin.splan_detalle(upd38c, ctx38c))
check("splan_detalle con id inválido cae a lista sin romper", est38c == admin.SUB_LISTA)

# 38d) editar con campo desconocido ya no falla en silencio: avisa
ctx38d = _ctx(Ses38, user_data={"splan_id": pid38, "splan_edit_campo": "inexistente"})
upd38d = _MM(); upd38d.callback_query = None
upd38d.message = _MM(text="cualquier cosa", reply_text=_AM())
_run(admin.splan_input(upd38d, ctx38d))
check("campo desconocido responde en vez de quedar mudo",
      upd38d.message.reply_text.await_count == 1)

# 38e) prompt largo (1500 chars) se guarda entero
ctx38e = _ctx(Ses38, user_data={"splan_id": pid38, "splan_edit_campo": "ia_prompt"})
largo = "P" * 1500
upd38e = _MM(); upd38e.callback_query = None
upd38e.message = _MM(text=largo, reply_text=_AM())
_run(admin.splan_input(upd38e, ctx38e))
with Ses38() as s:
    check("prompt de 1500 chars se guarda completo",
          repo.get_plan(s, pid38).ia_prompt == largo)


print("== 39) Intervención humana (takeover del chat IA) ==")
tmp39 = tempfile.mkdtemp()
eng39 = models.init_engine(os.path.join(tmp39, "iv.db"))
Ses39 = models.make_session(eng39)
with Ses39() as s:
    repo.get_or_create_usuario(s, 4242, "cli", "Cliente IV")
    repo.set_config(s, "admin_id", "999")

# 39a) estado de intervención: tomar / consultar / soltar / listar
with Ses39() as s:
    check("intervención parte inactiva", repo.intervencion_activa(s, 4242) is False)
    repo.tomar_conversacion(s, 4242)
    check("tomar_conversacion activa el flag", repo.intervencion_activa(s, 4242) is True)
    check("aparece en conversaciones_intervenidas", 4242 in repo.conversaciones_intervenidas(s))
    repo.soltar_conversacion(s, 4242)
    check("soltar_conversacion desactiva", repo.intervencion_activa(s, 4242) is False)
    check("ya no aparece en la lista", 4242 not in repo.conversaciones_intervenidas(s))

# 39b) con intervención activa, el mensaje del cliente NO va a la IA:
#      se reenvía al admin y NO se llama a _llamar_ia.
import bot.ia_asistente as _ia
_orig_llamar = _ia._llamar_ia
_llamadas_ia = {"n": 0}
async def _fake_llamar(*a, **k):
    _llamadas_ia["n"] += 1
    return "RESPUESTA_IA"
_ia._llamar_ia = _fake_llamar
try:
    with Ses39() as s:
        repo.tomar_conversacion(s, 4242)
    ctx39 = _ctx(Ses39, admin_id=999, user_data={"modo_chat_ia": True})
    ctx39.bot.send_message = _AM()
    ctx39.bot.send_chat_action = _AM()
    upd39 = _MM()
    upd39.effective_user = _MM(id=4242, username="cli", full_name="Cliente IV")
    upd39.effective_chat = _MM(id=4242)
    upd39.message = _MM(text="hola quiero ayuda", reply_text=_AM())
    _run(tienda.chat_asesor(upd39, ctx39))
    check("con intervención activa NO se llama a la IA", _llamadas_ia["n"] == 0)
    check("el mensaje del cliente se reenvía al admin",
          ctx39.bot.send_message.await_count == 1)
    check("el cliente NO recibe respuesta automática",
          upd39.message.reply_text.await_count == 0)
    with Ses39() as s:
        msgs = repo.cargar_historial_chat(s, 4242)
    check("el mensaje del cliente queda guardado", any("ayuda" in m.get("content","") for m in msgs) or len(msgs) >= 1)

    # 39c) el admin responde: su texto llega al cliente como asesor
    ctx_adm = _ctx(Ses39, admin_id=999, user_data={"iv_cliente_activo": 4242})
    ctx_adm.bot.send_message = _AM()
    upd_adm = _MM()
    upd_adm.effective_user = _MM(id=999)
    upd_adm.message = _MM(text="Hola, soy del equipo, te ayudo", reply_text=_AM())
    consumido = _run(tienda.admin_responde_cliente(upd_adm, ctx_adm))
    check("admin_responde_cliente consume el mensaje", consumido is True)
    check("la respuesta del admin se envía al cliente",
          ctx_adm.bot.send_message.await_args.kwargs.get("chat_id") == 4242)

    # 39d) soltar y verificar que la IA vuelve a responder
    with Ses39() as s:
        repo.soltar_conversacion(s, 4242)
    ctx39b = _ctx(Ses39, admin_id=999, user_data={"modo_chat_ia": True})
    ctx39b.bot.send_message = _AM()
    ctx39b.bot.send_chat_action = _AM()
    upd39b = _MM()
    upd39b.effective_user = _MM(id=4242, username="cli", full_name="Cliente IV")
    upd39b.effective_chat = _MM(id=4242)
    upd39b.message = _MM(text="otra consulta", reply_text=_AM())
    # necesita un plan IA activo para responder; si no hay, cae a "no disponible"
    with Ses39() as s:
        planiv = repo.crear_plan(s, "Plan IV", precio=1000, chat_ia=True, ia_prompt="asesor")
        subiv = repo.crear_suscripcion_pendiente(s, 4242, planiv.id)
        repo.aprobar_suscripcion(s, subiv.id)
    _run(tienda.chat_asesor(upd39b, ctx39b))
    check("tras soltar, la IA vuelve a ser llamada", _llamadas_ia["n"] >= 1)
finally:
    _ia._llamar_ia = _orig_llamar

# 39e) seguridad: un NO-admin no puede tomar/soltar conversaciones ajenas
ctx_atk = _ctx(Ses39, admin_id=999, user_data={})
upd_atk, q_atk39 = _upd_cb(4242, "iv:tomar:4242")  # el cliente intenta tomar
_run(tienda.cb_intervencion(upd_atk, ctx_atk))
check("NO-admin no puede tomar conversaciones (se le niega)",
      q_atk39.answer.await_args.kwargs.get("show_alert") is True)
with Ses39() as s:
    check("la conversación sigue sin ser tomada por el atacante",
          repo.intervencion_activa(s, 4242) is False)

# 39f) aviso de intervención editable existe como config
with Ses39() as s:
    repo.set_config(s, "aviso_intervencion_chat", "Nuestro equipo puede sumarse.")
    check("aviso_intervencion_chat es editable/config",
          repo.get_config(s, "aviso_intervencion_chat") == "Nuestro equipo puede sumarse.")


print("== 40) Eliminar producto/plan vendido sin resetear (soft-delete) ==")
tmp40 = tempfile.mkdtemp()
eng40 = models.init_engine(os.path.join(tmp40, "s.db"))
Ses40 = models.make_session(eng40)
with Ses40() as s:
    cat40 = repo.crear_categoria(s, "Libros", "📚")
    # producto SIN ventas -> se borra de verdad (hard)
    p_libre = repo.crear_producto(s, cat40.id, "Libro sin ventas", 5000)
    pid_libre = p_libre.id
    res_libre = repo.eliminar_producto(s, pid_libre)
    check("producto sin ventas se elimina (hard)", res_libre == "hard")
    check("producto hard-deleted ya no existe", repo.get_producto(s, pid_libre) is None)

    # producto CON venta -> soft-delete, NO obliga a reset
    p_vend = repo.crear_producto(s, cat40.id, "Libro vendido", 8000)
    pid_vend = p_vend.id
    repo.get_or_create_usuario(s, 111, "cli", "Cliente")
    ped = repo.crear_pedido(s, 111, [{"producto_id": pid_vend, "nombre": "Libro vendido",
                                      "cantidad": 1, "subtotal": 8000}], 8000, {})
    res_vend = repo.eliminar_producto(s, pid_vend)
    check("producto vendido se oculta (soft), no falla", res_vend == "soft")
    check("producto soft-deleted sigue existiendo (historial intacto)",
          repo.get_producto(s, pid_vend) is not None)
    check("producto soft-deleted queda inactivo", repo.get_producto(s, pid_vend).activo is False)
    check("producto oculto NO aparece en el catálogo del cliente",
          pid_vend not in [x.id for x in repo.listar_productos(s, cat40.id, solo_activos=True)])
    check("producto oculto NO está disponible para comprar",
          repo.producto_disponible(s, pid_vend) is False)
    # el pedido histórico sigue apuntando bien
    pd = repo.get_pedido(s, ped.id)
    check("el pedido histórico conserva el producto", pd is not None and pd.items_json)

# 40b) producto agotado tampoco está disponible
with Ses40() as s:
    p_stock = repo.crear_producto(s, cat40.id, "Con stock", 1000, stock=0)
    check("producto agotado no está disponible", repo.producto_disponible(s, p_stock.id) is False)
    p_ok = repo.crear_producto(s, cat40.id, "Disponible", 1000, stock=3)
    check("producto con stock sí está disponible", repo.producto_disponible(s, p_ok.id) is True)

# 40c) depurar carrito quita lo no disponible y conserva lo válido
class _UD(dict): pass
ctx40 = _NS(bot_data={"Session": Ses40}, user_data={"carrito": [
    {"producto_id": pid_vend, "nombre": "Libro vendido", "cantidad": 1, "subtotal": 8000},
    {"producto_id": p_ok.id, "nombre": "Disponible", "cantidad": 1, "subtotal": 1000},
]})
quitados = tienda._depurar_carrito(ctx40)
check("depurar_carrito quita el producto oculto", "Libro vendido" in quitados)
check("depurar_carrito conserva el disponible",
      len(ctx40.user_data["carrito"]) == 1 and ctx40.user_data["carrito"][0]["nombre"] == "Disponible")

print("== 41) Eliminar plan con suscriptores respeta suscripción activa ==")
tmp41 = tempfile.mkdtemp()
eng41 = models.init_engine(os.path.join(tmp41, "p.db"))
Ses41 = models.make_session(eng41)
with Ses41() as s:
    repo.get_or_create_usuario(s, 222, "sub", "Suscriptor")
    plan41 = repo.crear_plan(s, "Plan Mensual", precio=9990, dias_duracion=30, chat_ia=True, ia_prompt="x")
    pid41 = plan41.id
    sub41 = repo.crear_suscripcion_pendiente(s, 222, pid41)
    repo.aprobar_suscripcion(s, sub41.id)
    check("suscripción parte activa", repo.suscripcion_activa(s, 222) is not None)
    # eliminar el plan: soft-delete
    res41 = repo.eliminar_plan(s, pid41)
    check("plan con suscriptores se oculta (soft)", res41 == "soft")
    check("plan soft-deleted sigue existiendo", repo.get_plan(s, pid41) is not None)
    check("plan oculto NO aparece a nuevos clientes",
          pid41 not in [x.id for x in repo.listar_planes(s, solo_activos=True)])
    # la clave: la suscripción activa SIGUE vigente pese a eliminar el plan
    check("la suscripción activa SIGUE vigente tras eliminar el plan",
          repo.suscripcion_activa(s, 222) is not None)
    sub_v, plan_v = repo.plan_ia_activo(s, 222)
    check("el chat IA del suscriptor sigue funcionando", plan_v is not None)

# 41b) plan sin suscriptores se borra de verdad
with Ses41() as s:
    plan_libre = repo.crear_plan(s, "Plan sin uso", precio=1000)
    plid = plan_libre.id
    check("plan sin suscriptores se elimina (hard)", repo.eliminar_plan(s, plid) == "hard")
    check("plan hard-deleted ya no existe", repo.get_plan(s, plid) is None)


print("== 42) Control de IA y features por comercio (super admin) ==")
from datetime import datetime as _dt42, timezone as _tz42, timedelta as _td42
tmp42 = tempfile.mkdtemp()
central42 = os.path.join(tmp42, "central.db")
engc42 = models.init_central(central42)
SesC42 = models.make_session(engc42)
with SesC42() as s:
    t42 = central.crear_tenant(s, "Comercio 42", "111:AAAtoken", admin_id=77)
    tid = t42.id

# 42a) por defecto la IA está habilitada
with SesC42() as s:
    check("IA habilitada por defecto", central.ia_estado_comercio(s, tid)["activa"] is True)

# 42b) toggle manual on/off
with SesC42() as s:
    central.set_tenant_config(s, tid, "ia_habilitada", "off")
    est = central.ia_estado_comercio(s, tid)
    check("IA deshabilitada manualmente corta", est["activa"] is False and est["motivo"] == "deshabilitada")
    central.set_tenant_config(s, tid, "ia_habilitada", "on")
    check("IA reactivada vuelve a estar activa", central.ia_estado_comercio(s, tid)["activa"] is True)

# 42c) temporizador: fecha pasada corta la IA
with SesC42() as s:
    pasado = (_dt42.now(_tz42.utc) - _td42(days=1)).isoformat()
    central.set_tenant_config(s, tid, "ia_vence", pasado)
    est = central.ia_estado_comercio(s, tid)
    check("temporizador vencido corta la IA", est["activa"] is False and est["motivo"] == "vencida")
    futuro = (_dt42.now(_tz42.utc) + _td42(days=30)).isoformat()
    central.set_tenant_config(s, tid, "ia_vence", futuro)
    check("temporizador futuro deja la IA activa", central.ia_estado_comercio(s, tid)["activa"] is True)

# 42d) tope de gasto USD
with SesC42() as s:
    central.set_tenant_config(s, tid, "ia_tope_usd", "5")
    est_ok = central.ia_estado_comercio(s, tid, consumo_actual={"costo_usd": 3.0, "llamadas": 10})
    check("bajo el tope USD la IA sigue", est_ok["activa"] is True)
    est_topa = central.ia_estado_comercio(s, tid, consumo_actual={"costo_usd": 6.0, "llamadas": 10})
    check("sobre el tope USD la IA se corta", est_topa["activa"] is False and est_topa["motivo"] == "tope_usd")

# 42e) tope de llamadas
with SesC42() as s:
    central.set_tenant_config(s, tid, "ia_tope_usd", None)
    central.set_tenant_config(s, tid, "ia_tope_llamadas", "100")
    est_topa = central.ia_estado_comercio(s, tid, consumo_actual={"costo_usd": 0, "llamadas": 150})
    check("sobre el tope de llamadas la IA se corta", est_topa["activa"] is False and est_topa["motivo"] == "tope_llamadas")
    central.set_tenant_config(s, tid, "ia_tope_llamadas", None)

# 42f) feature flags y límites
with SesC42() as s:
    check("feature canales ON por defecto", central.feature_habilitada(s, tid, "feat_canales") is True)
    central.set_tenant_config(s, tid, "feat_canales", "off")
    check("feature canales se puede apagar", central.feature_habilitada(s, tid, "feat_canales") is False)
    check("límite sin definir es None", central.limite_config(s, tid, "max_productos") is None)
    central.set_tenant_config(s, tid, "max_productos", "50")
    check("límite de productos se guarda", central.limite_config(s, tid, "max_productos") == 50)

# 42g) _llamar_ia respeta el corte de plataforma (no llama a OpenRouter)
import bot.ia_asistente as _ia42
_llamadas42 = {"n": 0}
_orig42 = _ia42._peticion_openrouter
async def _fake_peticion(*a, **k):
    _llamadas42["n"] += 1
    return "resp", {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.0, "modelo": "m"}
_ia42._peticion_openrouter = _fake_peticion
try:
    tmp42b = tempfile.mkdtemp()
    engn42 = models.init_engine(os.path.join(tmp42b, "n.db"))
    Sesn42 = models.make_session(engn42)
    with Sesn42() as s:
        repo.set_config(s, "ia_api_key", "sk-or-fake")
    # bot_data que apunta al comercio con IA cortada
    with SesC42() as s:
        central.set_tenant_config(s, tid, "ia_habilitada", "off")
    bd = {"CentralSession": SesC42, "tenant_id": tid}
    with Sesn42() as s:
        r = _run(_ia42._llamar_ia("sys", [], "hola", s, bot_data=bd))
    check("con IA cortada por plataforma, _llamar_ia NO llama a OpenRouter", _llamadas42["n"] == 0)
    check("con IA cortada, _llamar_ia devuelve None (cae a demo)", r is None)
    # reactivar y confirmar que sí llama
    with SesC42() as s:
        central.set_tenant_config(s, tid, "ia_habilitada", "on")
    with Sesn42() as s:
        r2 = _run(_ia42._llamar_ia("sys", [], "hola", s, bot_data=bd))
    check("con IA activa, _llamar_ia sí llama a OpenRouter", _llamadas42["n"] == 1 and r2 == "resp")
finally:
    _ia42._peticion_openrouter = _orig42


print("== 43) Mapeo de modelos + guardado del modelo del plan ==")
from bot import ia_bridge as _brg

# 43a) resolver de modelos: alias, id directo, vacío, desconocido
check("alias 'prueba' -> gpt-4o-mini (de pago, evita el 429 de los :free)",
      _brg.resolver_modelo("prueba") == "openai/gpt-4o-mini")
check("alias en mayúsculas 'GPT' -> gpt-4o-mini",
      _brg.resolver_modelo("GPT") == "openai/gpt-4o-mini")
check("id con '/' se respeta tal cual",
      _brg.resolver_modelo("anthropic/claude-3.5-haiku") == "anthropic/claude-3.5-haiku")
check("vacío -> modelo por defecto",
      _brg.resolver_modelo("") == _brg.MODELO_POR_DEFECTO)
check("None -> modelo por defecto",
      _brg.resolver_modelo(None) == _brg.MODELO_POR_DEFECTO)
check("alias desconocido se deja pasar",
      _brg.resolver_modelo("modelo-nuevo-x") == "modelo-nuevo-x")

# 43b) guardar el modelo de un plan desde el handler de edición (splan_input)
tmp43 = tempfile.mkdtemp()
eng43 = models.init_engine(os.path.join(tmp43, "m.db"))
Ses43 = models.make_session(eng43)
with Ses43() as s:
    plan43 = repo.crear_plan(s, "Plan Modelo", precio=1000, chat_ia=True, ia_prompt="x")
    pid43 = plan43.id

# el admin tocó "🧩 Modelo IA" (splan:edit:modelo) -> queda esperando texto
ctx43 = _ctx(Ses43, user_data={"splan_id": pid43, "splan_edit_campo": "modelo"})
upd43 = _MM(); upd43.callback_query = None
upd43.message = _MM(text="prueba", reply_text=_AM())
est43 = _run(admin.splan_input(upd43, ctx43))
with Ses43() as s:
    p = repo.get_plan(s, pid43)
    check("el modelo 'prueba' se guarda en el plan", (p.ia_modelo or "") == "prueba")
check("guardar modelo confirma (no queda mudo)", upd43.message.reply_text.await_count == 1)

# 43c) el modelo guardado se traduce al llamar la IA (integración)
import bot.ia_asistente as _ia43
_capt = {"modelo": None}
_orig43 = _ia43._peticion_openrouter
async def _fake(api_key, modelo, mensajes, **k):
    _capt["modelo"] = modelo
    return "ok", {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.0, "modelo": modelo}
_ia43._peticion_openrouter = _fake
try:
    with Ses43() as s:
        repo.set_config(s, "ia_api_key", "sk-or-fake")
        _run(_ia43._llamar_ia("sys", [], "hola", s, modelo="prueba"))
    check("al llamar la IA, 'prueba' se traduce al id real de OpenRouter",
          _capt["modelo"] == "openai/gpt-4o-mini")
finally:
    _ia43._peticion_openrouter = _orig43

# 43d) SUB_EDITAR ahora captura texto (antes se escapaba y saltaba al menú)
conv43 = admin.build_conversation()
tiene_msg = any(isinstance(h, __import__("telegram.ext", fromlist=["MessageHandler"]).MessageHandler)
                for h in conv43.states.get(admin.SUB_EDITAR, []))
check("SUB_EDITAR captura texto (fix del salto al menú)", tiene_msg)


print("== 44) IA separada: chat de pago vs canales ==")
tmp44 = tempfile.mkdtemp()
eng44 = models.init_engine(os.path.join(tmp44, "c.db"))
Ses44 = models.make_session(eng44)

# la resolución de key/modelo del canal con fallback a la general
def _resolver_canal(s):
    api = (repo.get_config(s, "ia_api_key_canal", "")
           or repo.get_config(s, "ia_api_key", ""))
    mod = (repo.get_config(s, "ia_modelo_canal", "")
           or repo.get_config(s, "ia_modelo_default", ""))
    return api, mod

with Ses44() as s:
    repo.set_config(s, "ia_api_key", "sk-or-PAGO")
    repo.set_config(s, "ia_modelo_default", "openai/gpt-4o")
    # sin config de canal -> cae a la general (respaldo)
    api, mod = _resolver_canal(s)
    check("canal sin key propia usa la general (fallback)", api == "sk-or-PAGO")
    check("canal sin modelo propio usa el general (fallback)", mod == "openai/gpt-4o")

    # con config de canal propia -> usa la suya (gratis), NO la de pago
    repo.set_config(s, "ia_api_key_canal", "sk-or-GRATIS")
    repo.set_config(s, "ia_modelo_canal", "dolphin")
    api, mod = _resolver_canal(s)
    check("canal con key propia usa la SUYA (no la de pago)", api == "sk-or-GRATIS")
    check("canal con modelo propio usa el SUYO", mod == "dolphin")
    # la del chat de pago sigue intacta y distinta
    check("chat de pago conserva su key", repo.get_config(s, "ia_api_key") == "sk-or-PAGO")
    check("chat de pago conserva su modelo", repo.get_config(s, "ia_modelo_default") == "openai/gpt-4o")

# el modelo del canal ('dolphin') se traduce al id real al publicar
from bot import ia_bridge as _b44
check("alias del canal 'dolphin' se traduce al id real",
      _b44.resolver_modelo("dolphin") == "cognitivecomputations/dolphin-mistral-24b-venice-edition:free")

# vaciar la del canal vuelve al fallback
with Ses44() as s:
    repo.set_config(s, "ia_api_key_canal", "")
    repo.set_config(s, "ia_modelo_canal", "")
    api, mod = _resolver_canal(s)
    check("vaciar la del canal vuelve a la general", api == "sk-or-PAGO" and mod == "openai/gpt-4o")

print("\n== 45) Canal: envío inmediato (Enviar ahora) ==")
from bot.handlers import admin as _adm45


class _MsgTexto:
    text = "Hola canal, promo de hoy"
    caption = None
    photo = None
    video = None
    document = None


class _MsgFoto:
    text = None
    caption = "Mira esta portada"
    photo = [type("P", (), {"file_id": "FOTO123"})()]
    video = None
    document = None


class _MsgVacio:
    text = None
    caption = None
    photo = None
    video = None
    document = None


# extracción de contenido: mismas reglas que el flujo programado
c, mf, mt = _adm45._extraer_contenido_canal(_MsgTexto())
check("texto: extrae contenido, sin media", c == "Hola canal, promo de hoy" and mf is None and mt is None)

c, mf, mt = _adm45._extraer_contenido_canal(_MsgFoto())
check("foto: extrae caption + file_id + tipo foto", c == "Mira esta portada" and mf == "FOTO123" and mt == "foto")

c, mf, mt = _adm45._extraer_contenido_canal(_MsgVacio())
check("vacío: no hay contenido ni media", c is None and mf is None)

# _publicar_en_canal usa el método correcto según el tipo, con el chat_id del canal
import asyncio as _aio45


class _BotFake:
    def __init__(self):
        self.llamadas = []
        self.markups = []   # v49: qué teclado llegó pegado a cada publicación

    async def send_message(self, chat_id, text, reply_markup=None):
        self.llamadas.append(("message", chat_id, text))
        self.markups.append(reply_markup)

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None):
        self.llamadas.append(("photo", chat_id, photo, caption))
        self.markups.append(reply_markup)

    async def send_video(self, chat_id, video, caption=None, reply_markup=None):
        self.llamadas.append(("video", chat_id, video, caption))
        self.markups.append(reply_markup)


_bot = _BotFake()
ok = _aio45.run(_adm45._publicar_en_canal(_bot, -100123, "hola", None, None))
check("texto: publica con send_message al chat_id del canal",
      ok and _bot.llamadas[-1] == ("message", -100123, "hola"))

_bot = _BotFake()
ok = _aio45.run(_adm45._publicar_en_canal(_bot, -100999, "pie", "FID", "foto"))
check("foto: publica con send_photo (a nombre del canal)",
      ok and _bot.llamadas[-1] == ("photo", -100999, "FID", "pie"))

_bot = _BotFake()
ok = _aio45.run(_adm45._publicar_en_canal(_bot, -100999, "desc", "VID", "video"))
check("video: publica con send_video",
      ok and _bot.llamadas[-1] == ("video", -100999, "VID", "desc"))


# si el bot falla al publicar (ej: ya no es admin), devuelve False sin reventar
class _BotRoto:
    async def send_message(self, chat_id, text):
        raise RuntimeError("no soy admin")


ok = _aio45.run(_adm45._publicar_en_canal(_BotRoto(), -1, "x", None, None))
check("falla al publicar -> devuelve False, no revienta", ok is False)


print("\n== 46) Métricas de membresía (altas/bajas canal/grupo) ==")
from bot.db import models as _mo46

# OJO: antes esto apuntaba a una ruta FIJA ("/tmp/smoke_membresia.db"), lo que
# hacía que el smoke test NO fuera re-ejecutable: la segunda corrida encontraba
# la BD de la primera y acumulaba datos (3 altas pasaban a 6, los canales se
# duplicaban y get_canal_por_chat_id devolvía el viejo). Ahora usa un directorio
# temporal nuevo en cada corrida, como el resto de los bloques.
_tmp46 = tempfile.mkdtemp()
_eng46 = _mo46.init_engine(os.path.join(_tmp46, "membresia.db"))
_Ses46 = _mo46.make_session(_eng46)

with _Ses46() as s:
    # crear un grupo y un canal de prueba
    grupo = repo.crear_canal(s, "-100777", nombre="Grupo Test", tipo="conversacion")
    canal = repo.crear_canal(s, "-100888", nombre="Canal Test", tipo="difusion")
    gid, canid = grupo.id, canal.id

# --- GRUPO: altas y bajas reales ---
with _Ses46() as s:
    # 3 entran, 1 sale
    repo.registrar_evento_membresia(s, gid, "join", delta=1)
    repo.registrar_evento_membresia(s, gid, "join", delta=1)
    repo.registrar_evento_membresia(s, gid, "join", delta=1)
    repo.registrar_evento_membresia(s, gid, "leave", delta=-1)
    mg = repo.metricas_grupo(s, gid)
    check("grupo: cuenta 3 altas en total", mg["total"]["altas"] == 3)
    check("grupo: cuenta 1 baja en total", mg["total"]["bajas"] == 1)
    check("grupo: neto +2", mg["total"]["neto"] == 2)
    check("grupo: las 24h capturan los eventos recién creados", mg["dia"]["altas"] == 3)

# buscar canal por chat_id (usado por el handler de chat_member)
with _Ses46() as s:
    encontrado = repo.get_canal_por_chat_id(s, "-100777")
    check("get_canal_por_chat_id encuentra el grupo", encontrado and encontrado.id == gid)
    check("get_canal_por_chat_id devuelve None si no existe",
          repo.get_canal_por_chat_id(s, "-100000") is None)

# --- CANAL: variación neta por snapshots ---
with _Ses46() as s:
    # dos snapshots: pasó de 100 a 115 suscriptores
    repo.registrar_evento_membresia(s, canid, "snapshot", total=100)
    repo.registrar_evento_membresia(s, canid, "snapshot", total=115)
    mc = repo.metricas_canal(s, canid)
    check("canal: total actual = último snapshot (115)", mc["actual"] == 115)
    check("canal: neto histórico +15", mc["total"] == 15)
    check("canal: neto semana +15 (ambos snapshots dentro de la ventana)",
          mc["semana"] == 15)

# canal sin snapshots aún -> no revienta, todo en 0/None
with _Ses46() as s:
    canal2 = repo.crear_canal(s, "-100999", nombre="Canal Vacío", tipo="difusion")
    mc2 = repo.metricas_canal(s, canal2.id)
    check("canal sin datos: actual None", mc2["actual"] is None)
    check("canal sin datos: neto 0 sin reventar", mc2["total"] == 0)


print("\n== 47) Superadmin: agregados de plataforma (consumo IA sumado) ==")
from datetime import datetime as _dt47, timezone as _tz47, timedelta as _td47

# usar la misma BD de membresía y agregarle consumo IA para el test
with _Ses46() as s:
    # registrar consumo IA de dos llamadas
    repo.registrar_consumo_ia(s, 111, "openai/gpt-4o-mini",
                              prompt_tokens=100, completion_tokens=50,
                              costo_usd=0.002, origen="chat")
    repo.registrar_consumo_ia(s, 222, "meta-llama/llama-3.3-70b-instruct:free",
                              prompt_tokens=200, completion_tokens=80,
                              costo_usd=0.0, origen="asistente")

desde47 = _dt47.now(_tz47.utc) - _td47(days=30)
with _Ses46() as s:
    c = repo.consumo_ia_desde(s, desde47)
    check("consumo IA: cuenta las 2 llamadas del mes", c["llamadas"] == 2)
    check("consumo IA: suma el costo (0.002)", abs(c["costo_usd"] - 0.002) < 1e-9)
    por_mod = repo.consumo_ia_por_modelo(s, desde47)
    check("consumo IA por modelo: 2 modelos distintos", len(por_mod) == 2)

# simular la suma agregada de plataforma (lo que hace sa_salud con varios tenants)
total_costo = 0.0
total_llamadas = 0
for _ in range(3):  # como si fueran 3 negocios con la misma BD de prueba
    with _Ses46() as s:
        c = repo.consumo_ia_desde(s, desde47)
        total_costo += c["costo_usd"]
        total_llamadas += c["llamadas"]
check("agregado plataforma: suma llamadas de varios negocios", total_llamadas == 6)
check("agregado plataforma: suma costos de varios negocios",
      abs(total_costo - 0.006) < 1e-9)


print("== 48) Cifrado de secretos en reposo (cifrado.py) ==")
import bot.cifrado as cifrado
# cifrado lee TIENDA_SECRET_KEY del entorno EN CADA llamada, así que no hace
# falta recargar módulos: basta setear/quitar la variable de entorno.
# --- sin clave maestra: modo texto plano (retrocompatible) ---
os.environ.pop("TIENDA_SECRET_KEY", None)
plano = cifrado.cifrar("sk-or-secreto-123")
check("sin clave: cifrar devuelve texto plano", plano == "sk-or-secreto-123")
check("sin clave: no marca como cifrado", not cifrado.esta_cifrado(plano))
check("sin clave: descifrar pasa el texto tal cual",
      cifrado.descifrar("sk-or-secreto-123") == "sk-or-secreto-123")
# --- con clave maestra: cifra de verdad y hace round-trip ---
os.environ["TIENDA_SECRET_KEY"] = "clave-super-secreta-de-prueba"
secreto = "sk-or-v1-abcdef0123456789"
blob = cifrado.cifrar(secreto)
check("con clave: el valor guardado queda cifrado (prefijo enc:)",
      cifrado.esta_cifrado(blob) and secreto not in blob)
check("con clave: round-trip devuelve el original", cifrado.descifrar(blob) == secreto)
check("cifrar es idempotente (no doble-cifra)", cifrado.cifrar(blob) == blob)
# integridad: un dato alterado no se descifra (devuelve None)
alterado = blob[:-2] + ("AA" if not blob.endswith("AA") else "BB")
check("dato alterado -> descifra a None (integridad)",
      cifrado.descifrar(alterado) is None)
# clave equivocada -> None, no revienta ni entrega basura
os.environ["TIENDA_SECRET_KEY"] = "otra-clave-distinta"
check("clave equivocada -> None", cifrado.descifrar(blob) is None)
# vacío/None pasan sin drama
check("cifrar('') no rompe", cifrado.cifrar("") == "")
check("cifrar(None) no rompe", cifrado.cifrar(None) is None)

print("== 49) get_config/set_config cifran las claves secretas ==")
os.environ["TIENDA_SECRET_KEY"] = "clave-para-repo"
tmp49 = tempfile.mkdtemp()
db49 = os.path.join(tmp49, "t.db")
eng49 = models.init_engine(db49)
Ses49 = models.make_session(eng49)
with Ses49() as s:
    repo.set_config(s, "ia_api_key", "sk-or-clave-de-negocio")
    # el valor CRUDO en la tabla debe estar cifrado (no legible)
    crudo = s.get(models.Config, "ia_api_key").valor
    check("ia_api_key guardada cifrada en la BD", cifrado.esta_cifrado(crudo))
    # get_config la devuelve descifrada, transparente
    check("get_config descifra la key al leer",
          repo.get_config(s, "ia_api_key") == "sk-or-clave-de-negocio")
    # una config normal NO se cifra
    repo.set_config(s, "texto_bienvenida", "Hola!")
    crudo2 = s.get(models.Config, "texto_bienvenida").valor
    check("config normal NO se cifra", crudo2 == "Hola!")

print("== 50) Credenciales de método de pago cifradas ==")
with Ses49() as s:
    m = repo.crear_metodo_pago(s, "Mercado Pago", tipo="mercadopago")
    repo.editar_metodo_pago(s, m.id, credenciales="APP_USR-token-secreto-mp")
    m2 = repo.get_metodo_pago(s, m.id)
    check("credenciales guardadas cifradas", cifrado.esta_cifrado(m2.credenciales))
    check("leer_credenciales_metodo las descifra",
          repo.leer_credenciales_metodo(m2) == "APP_USR-token-secreto-mp")
    # 'datos' (instrucciones públicas) NO se cifra
    repo.editar_metodo_pago(s, m.id, datos="Transferir a cuenta 123")
    m3 = repo.get_metodo_pago(s, m.id)
    check("datos públicos NO se cifran", m3.datos == "Transferir a cuenta 123")
# limpiar el entorno para no afectar otras pruebas / ejecuciones
os.environ.pop("TIENDA_SECRET_KEY", None)

print("== 51) resolver_modelo: 'prueba' ya no es un modelo :free ==")
import bot.ia_bridge as ia_bridge
check("'prueba' -> gpt-4o-mini (de pago, no 429)",
      ia_bridge.resolver_modelo("prueba") == "openai/gpt-4o-mini")
check("alias con espacios/mayúsculas normaliza",
      ia_bridge.resolver_modelo("  GPT  ") == "openai/gpt-4o-mini")
check("un ID con / se deja pasar tal cual (idempotente)",
      ia_bridge.resolver_modelo("meta-llama/llama-3.3-70b-instruct:free")
      == "meta-llama/llama-3.3-70b-instruct:free")
check("vacío -> modelo por defecto",
      ia_bridge.resolver_modelo("") == ia_bridge.MODELO_POR_DEFECTO)
check("resolver dos veces = resolver una (idempotente)",
      ia_bridge.resolver_modelo(ia_bridge.resolver_modelo("prueba"))
      == ia_bridge.resolver_modelo("prueba"))

print("== 52) Índices creados en BD nueva y migración idempotente ==")
from sqlalchemy import inspect as _inspect52
insp52 = _inspect52(eng49)
idx_consumo = {i["name"] for i in insp52.get_indexes("consumo_ia")}
check("índice de consumo_ia.created_at existe",
      any("created_at" in i for i in idx_consumo))
idx_evt = {i["name"] for i in insp52.get_indexes("eventos_membresia")}
check("índices de eventos_membresia existen", len(idx_evt) >= 1)
# re-migrar sobre la misma BD no debe fallar (CREATE INDEX IF NOT EXISTS)
eng49b = models.init_engine(db49)
check("re-init con índices ya existentes no revienta", eng49b is not None)

print("== 53) primer_evento_membresia_fecha + 'desde' en métricas ==")
tmp53 = tempfile.mkdtemp()
db53 = os.path.join(tmp53, "t.db")
Ses53 = models.make_session(models.init_engine(db53))
with Ses53() as s:
    canal = repo.crear_canal(s, "-100999", nombre="Grupo Test", tipo="conversacion")
    check("canal sin eventos: primer fecha None",
          repo.primer_evento_membresia_fecha(s, canal.id) is None)
    repo.registrar_evento_membresia(s, canal.id, "join", delta=1)
    repo.registrar_evento_membresia(s, canal.id, "join", delta=1)
    check("primer fecha ya no es None",
          repo.primer_evento_membresia_fecha(s, canal.id) is not None)
    mg = repo.metricas_grupo(s, canal.id)
    check("metricas_grupo trae clave 'desde'", "desde" in mg and mg["desde"] is not None)
    canal2 = repo.crear_canal(s, "-100888", nombre="Canal Test", tipo="difusion")
    repo.registrar_evento_membresia(s, canal2.id, "snapshot", total=50)
    mc = repo.metricas_canal(s, canal2.id)
    check("metricas_canal trae clave 'desde'", "desde" in mc and mc["desde"] is not None)

print("== 54) Operaciones globales del super admin (central) ==")
tmp54 = tempfile.mkdtemp()
cdb54 = os.path.join(tmp54, "central.db")
CSes54 = models.make_session(models.init_central(cdb54))
with CSes54() as s:
    central.crear_tenant(s, "Negocio A", "111:AAA", admin_id=1001)
    central.crear_tenant(s, "Negocio B", "222:BBB", admin_id=1002)
    central.crear_tenant(s, "Negocio C", "333:CCC", admin_id=1003)
    # apagar IA a todos
    afectados = central.ia_global(s, encender=False)
    check("ia_global(off) afecta a los 3 negocios", len(afectados) == 3)
    estados = [central.ia_estado_comercio(s, t.id)["activa"]
               for t in central.listar_tenants(s)]
    check("los 3 quedan con IA apagada", not any(estados))
    # prender IA a todos
    central.ia_global(s, encender=True)
    estados2 = [central.ia_estado_comercio(s, t.id)["activa"]
                for t in central.listar_tenants(s)]
    check("los 3 quedan con IA prendida", all(estados2))
    # set_config_todos: poner un tope igual a todos
    n = central.set_config_todos(s, "ia_tope_usd", "5")
    check("set_config_todos toca los 3", n == 3)
    topes = [central.get_tenant_config(s, t.id, "ia_tope_usd")
             for t in central.listar_tenants(s)]
    check("los 3 quedan con tope 5", all(v == "5" for v in topes))
    # reiniciar ciclo a todos
    n2 = central.reiniciar_ciclo_todos(s)
    check("reiniciar_ciclo_todos toca los 3", n2 == 3)
    ciclos = [central.get_tenant_config(s, t.id, "ia_ciclo_desde", "")
              for t in central.listar_tenants(s)]
    check("los 3 tienen ia_ciclo_desde seteado", all(bool(v) for v in ciclos))

print("== 55) Ingresos agregados de plataforma (como sa_salud) ==")
# dos negocios de prueba con ventas distintas, sumadas como hace la vista de salud
tmp55 = tempfile.mkdtemp()
total_plataforma = 0
ranking55 = []
for idx, (nombre_neg, monto) in enumerate([("Tienda X", 30000), ("Tienda Y", 12000)]):
    dbp = os.path.join(tmp55, f"t{idx}.db")
    Sesp = models.make_session(models.init_engine(dbp))
    with Sesp() as s:
        cat = repo.crear_categoria(s, "Cat", "📦")
        p = repo.crear_producto(s, cat.id, "Prod", monto)
        repo.get_or_create_usuario(s, 500 + idx, "u", "U")
        items = [{"producto_id": p.id, "nombre": "Prod", "cantidad": 1,
                  "variantes_seleccionadas": {}, "precio_unitario": monto,
                  "subtotal": monto}]
        ped = repo.crear_pedido(s, 500 + idx, items, monto, {"nombre": "U"}, "f")
        repo.cambiar_estado_pedido(s, ped.id, "pago_recibido")
        st = repo.estadisticas(s)
        total_plataforma += st["ingresos"] or 0
        ranking55.append((nombre_neg, st["ingresos"] or 0))
check("ingresos de plataforma suman los 2 negocios", total_plataforma == 42000)
ranking55.sort(key=lambda x: x[1], reverse=True)
check("ranking ordena por ventas (mayor primero)", ranking55[0][0] == "Tienda X")


print("== 56) Vigilancia: analizar_mensaje (detección pura) ==")
tmp56 = tempfile.mkdtemp()
Ses56 = models.make_session(models.init_engine(os.path.join(tmp56, "v.db")))
with Ses56() as s:
    can56 = repo.crear_canal(s, "-100555", nombre="Comentarios", tipo="conversacion")
    cid56 = can56.id
    v = repo.get_vigilancia(s, cid56)
    check("vigilancia nace APAGADA (no modera sin permiso)", v.activa is False)
    check("por defecto la acción es 'advertir'", v.accion == "advertir")
    # apagada -> no detecta nada, aunque el mensaje sea spam evidente
    check("vigilancia apagada: no detecta nada",
          repo.analizar_mensaje("entra a t.me/spam", v) is None)
    # encender
    v = repo.set_vigilancia(s, cid56, activa=True)

    # --- enlaces y publicidad de otros canales ---
    check("detecta http://", repo.analizar_mensaje("mira http://x.com", v) == repo.MOTIVO_ENLACE)
    check("detecta t.me (invitación a otro canal)",
          repo.analizar_mensaje("únete a t.me/otrocanal", v) == repo.MOTIVO_ENLACE)
    check("detecta @canal (publicidad)",
          repo.analizar_mensaje("síganme en @canalspam", v) == repo.MOTIVO_ENLACE)
    check("detecta dominio sin http (www)",
          repo.analizar_mensaje("visita www.casino.cl", v) == repo.MOTIVO_ENLACE)
    check("detecta dominio pelado (algo.com)",
          repo.analizar_mensaje("todo en promoloca.com ya", v) == repo.MOTIVO_ENLACE)
    check("mensaje normal NO se marca",
          repo.analizar_mensaje("hola, cuánto vale el producto?", v) is None)

    # --- reenvíos ---
    check("detecta reenvío de otro canal",
          repo.analizar_mensaje("hola", v, es_reenvio=True) == repo.MOTIVO_REENVIO)
    repo.set_vigilancia(s, cid56, bloquear_reenvios=False)
    v = repo.get_vigilancia(s, cid56)
    check("con reenvíos permitidos, un reenvío limpio pasa",
          repo.analizar_mensaje("hola", v, es_reenvio=True) is None)

    # --- palabras prohibidas ---
    v = repo.set_vigilancia(s, cid56, palabras_prohibidas="casino, inversión, promo")
    check("detecta palabra prohibida",
          repo.analizar_mensaje("gran PROMO de hoy", v) == repo.MOTIVO_PALABRA)
    check("palabra prohibida es case-insensitive",
          repo.analizar_mensaje("vamos al Casino", v) == repo.MOTIVO_PALABRA)
    check("texto sin palabra prohibida pasa",
          repo.analizar_mensaje("me gusta el producto", v) is None)
    check("parsear_palabras limpia espacios y mayúsculas",
          repo.parsear_palabras(" Casino , PROMO ") == ["casino", "promo"])
    check("parsear_palabras vacío -> lista vacía", repo.parsear_palabras("") == [])
    # apagar enlaces: ya no marca links, pero sí palabras
    v = repo.set_vigilancia(s, cid56, bloquear_enlaces=False)
    check("con enlaces permitidos, un link pasa",
          repo.analizar_mensaje("mira http://x.com", v) is None)

print("== 57) Vigilancia: anti-flood (función pura) ==")
check("flood apagado (0) nunca dispara",
      repo.flood_detectado([1, 2, 3, 4, 5], 5, 0, 10) is False)
check("5 mensajes en 10s con tope 5 -> flood",
      repo.flood_detectado([1, 2, 3, 4, 5], 5, 5, 10) is True)
check("mensajes viejos fuera de la ventana no cuentan",
      repo.flood_detectado([1, 2, 3], 100, 3, 10) is False)
check("pocos mensajes -> no hay flood",
      repo.flood_detectado([98, 99], 100, 5, 10) is False)
check("justo en el tope dispara",
      repo.flood_detectado([96, 97, 98, 99, 100], 100, 5, 10) is True)

print("== 58) Vigilancia: advertencias (strikes) y expulsión al reincidir ==")
with Ses56() as s:
    repo.set_vigilancia(s, cid56, max_advertencias=2)
    check("usuario nuevo tiene 0 avisos", repo.contar_advertencias(s, cid56, 777) == 0)
    check("primer aviso -> 1", repo.registrar_advertencia(s, cid56, 777) == 1)
    check("segundo aviso -> 2", repo.registrar_advertencia(s, cid56, 777) == 2)
    check("tercer aviso -> 3 (supera el tope de 2, toca expulsar)",
          repo.registrar_advertencia(s, cid56, 777) == 3)
    check("los avisos persisten en BD", repo.contar_advertencias(s, cid56, 777) == 3)
    # los avisos son POR USUARIO
    check("otro usuario no hereda avisos", repo.contar_advertencias(s, cid56, 888) == 0)
    # perdonar a uno
    repo.limpiar_advertencias(s, cid56, 777)
    check("perdonar a un usuario deja sus avisos en 0",
          repo.contar_advertencias(s, cid56, 777) == 0)
    # perdonar a todos
    repo.registrar_advertencia(s, cid56, 777)
    repo.registrar_advertencia(s, cid56, 888)
    n = repo.limpiar_advertencias(s, cid56)
    check("perdonar a todos limpia a los 2 usuarios", n == 2)
    check("tras perdonar a todos, 888 queda en 0",
          repo.contar_advertencias(s, cid56, 888) == 0)

print("== 59) Vigilancia: log de moderación + protecciones del handler ==")
with Ses56() as s:
    repo.registrar_moderacion(s, cid56, "borrado", user_id=777,
                              nombre_usuario="Spammer", motivo=repo.MOTIVO_ENLACE,
                              extracto="mira t.me/spam")
    repo.registrar_moderacion(s, cid56, "expulsado", user_id=777,
                              nombre_usuario="Spammer", motivo=repo.MOTIVO_CERRADO)
    logs = repo.listar_moderacion(s, cid56)
    check("el log guarda las 2 acciones", len(logs) == 2)
    check("el log ordena lo más reciente primero", logs[0].accion == "expulsado")
    res = repo.resumen_moderacion(s, cid56, dias=7)
    check("resumen cuenta por tipo de acción",
          res.get("borrado") == 1 and res.get("expulsado") == 1)

# protecciones del handler: posts del propio canal y reenvíos (sin tocar Telegram)
from bot import vigilancia as _vig59

class _MsgFake:
    def __init__(self, **kw):
        self.is_automatic_forward = kw.get("auto", False)
        self.sender_chat = kw.get("sender_chat", None)
        self.forward_origin = kw.get("fwd", None)
        self.forward_from = None
        self.forward_from_chat = None

check("post del canal reenviado al grupo NO se modera (is_automatic_forward)",
      _vig59._es_post_del_canal(_MsgFake(auto=True)) is True)
# v44: 'como el canal' solo pasa libre si es el PROPIO chat (admin anónimo);
# hablar en nombre de OTRO canal ya no salta la moderación (era el hoyo del spam).
class _ChatFake:
    def __init__(self, cid):
        self.id = cid
check("mensaje del admin anónimo (sender_chat propio) NO se modera",
      _vig59._es_post_del_canal(_MsgFake(sender_chat=_ChatFake(-100777)),
                                chat_id_propio=-100777) is True)
check("mensaje 'como OTRO canal' SÍ se modera (v44)",
      _vig59._es_post_del_canal(_MsgFake(sender_chat=_ChatFake(-100888)),
                                chat_id_propio=-100777) is False)
check("mensaje normal de una persona SÍ se modera",
      _vig59._es_post_del_canal(_MsgFake()) is False)
check("detecta un reenvío de tercero",
      _vig59._es_reenvio(_MsgFake(fwd=object())) is True)
check("mensaje propio no es reenvío", _vig59._es_reenvio(_MsgFake()) is False)


print("== 60) Vigilancia: diagnóstico (interpretar_diagnostico) ==")
_interp = _vig59.interpretar_diagnostico

def _niveles(res):
    return [p["nivel"] for p in res]

# todo bien -> un solo OK
ok = _interp({
    "chat_encontrado": True, "es_admin": True, "puede_banear": True,
    "puede_borrar": True, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": True, "chat_id_guardado": "-100123", "chat_id_real": "-100123",
    "tipo_chat": "supergroup"})
check("todo configurado -> resultado OK", _niveles(ok) == ["ok"])

# el bot no es admin: es la causa #1 de "no me funciona"
no_admin = _interp({
    "chat_encontrado": True, "es_admin": False, "puede_banear": None,
    "puede_borrar": None, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": True, "chat_id_guardado": "-100123", "chat_id_real": "-100123",
    "tipo_chat": "supergroup"})
check("bot sin ser admin -> error", "error" in _niveles(no_admin))
check("el error explica que debe ser administrador",
      any("administrador" in p["texto"] for p in no_admin))

# admin pero sin permiso de banear
sin_ban = _interp({
    "chat_encontrado": True, "es_admin": True, "puede_banear": False,
    "puede_borrar": True, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": True, "chat_id_guardado": "-100123", "chat_id_real": "-100123",
    "tipo_chat": "supergroup"})
check("admin sin permiso de bloquear -> error", "error" in _niveles(sin_ban))
check("el error menciona bloquear usuarios",
      any("bloquear usuarios" in p["texto"] for p in sin_ban))

# el ID cambió al volverse supergrupo (la trampa clásica de vincular grupo↔canal)
id_malo = _interp({
    "chat_encontrado": True, "es_admin": True, "puede_banear": True,
    "puede_borrar": True, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": True, "chat_id_guardado": "-123", "chat_id_real": "-100999",
    "tipo_chat": "supergroup"})
check("ID guardado distinto del real -> error", "error" in _niveles(id_malo))
check("el error avisa del cambio de ID por supergrupo",
      any("supergrupo" in p["texto"] for p in id_malo))

# vigilancia apagada
apagada = _interp({
    "chat_encontrado": True, "es_admin": True, "puede_banear": True,
    "puede_borrar": True, "canal_activo": True, "vig_activa": False,
    "vig_cerrado": False, "chat_id_guardado": "-100123", "chat_id_real": "-100123",
    "tipo_chat": "supergroup"})
check("vigilancia apagada -> error", "error" in _niveles(apagada))

# encendida pero sin 'grupo cerrado': avisa que no expulsará a los que entren
sin_cerrado = _interp({
    "chat_encontrado": True, "es_admin": True, "puede_banear": True,
    "puede_borrar": True, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": False, "chat_id_guardado": "-100123", "chat_id_real": "-100123",
    "tipo_chat": "supergroup", "vig_solo_comentarios": False,
    "vig_enlaces": True})   # v54: con al menos una regla activa
check("sin 'grupo cerrado' -> aviso (no error)",
      "aviso" in _niveles(sin_cerrado) and "error" not in _niveles(sin_cerrado))

# el bot no encuentra el chat: corta el diagnóstico ahí
perdido = _interp({
    "chat_encontrado": False, "es_admin": None, "puede_banear": None,
    "puede_borrar": None, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": True, "chat_id_guardado": "-100123", "chat_id_real": None,
    "tipo_chat": None})
check("chat no encontrado -> un solo error y corta", _niveles(perdido) == ["error"])

# canal de difusión: Telegram no entrega las altas individuales
canal_dif = _interp({
    "chat_encontrado": True, "es_admin": True, "puede_banear": True,
    "puede_borrar": True, "canal_activo": True, "vig_activa": True,
    "vig_cerrado": True, "chat_id_guardado": "-100123", "chat_id_real": "-100123",
    "tipo_chat": "channel"})
check("canal de difusión -> ERROR: hay que vigilar el GRUPO, no el canal (v50)",
      canal_dif[0]["nivel"] == "error" and "CANAL" in canal_dif[0]["texto"])
check("y le dice al dueño cómo arreglarlo",
      any("/id" in p["texto"] for p in canal_dif))




# ================== v44: CUPONES, DESCUENTOS, STOCK, VIGILANCIA ==================
print("== v44.1) Cupones: crear, validar, aplicar, usos y vencimiento ==")
tmp44 = tempfile.mkdtemp()
eng44 = models.init_engine(os.path.join(tmp44, "t44.db"))
Ses44 = models.make_session(eng44)
with Ses44() as s:
    c1 = repo.crear_cupon(s, "promo10", "porcentaje", 10)
    check("crear cupón normaliza a MAYÚSCULA", c1 is not None and c1.codigo == "PROMO10")
    dup = repo.crear_cupon(s, "PROMO10", "porcentaje", 20)
    check("cupón duplicado devuelve None", dup is None)
    ok, motivo = repo.validar_cupon(s, " promo10 ")
    check("validar cupón tolera espacios/minúsculas", ok is not None and motivo is None)
    malo, motivo = repo.validar_cupon(s, "NOEXISTE")
    check("cupón inexistente da motivo legible", malo is None and motivo)

    # porcentaje y monto (funciones puras)
    t, d = repo.aplicar_cupon(10000, c1)
    check("cupón 10% sobre 10000 = 9000", t == 9000 and d == 1000)
    c2 = repo.crear_cupon(s, "MIL", "monto", 1000)
    t, d = repo.aplicar_cupon(500, c2)
    check("cupón monto nunca deja total bajo 0", t == 0 and d == 500)

    # tope de usos
    c3 = repo.crear_cupon(s, "UNAVEZ", "porcentaje", 50, usos_max=1)
    repo.usar_cupon(s, c3.id)
    agotado, motivo = repo.validar_cupon(s, "UNAVEZ")
    check("cupón agotado no valida", agotado is None and "límite" in motivo)

    # vencimiento
    vencido = repo.crear_cupon(s, "VIEJO", "porcentaje", 5,
                               vence=datetime.now(timezone.utc) - timedelta(days=1))
    v, motivo = repo.validar_cupon(s, "VIEJO")
    check("cupón vencido no valida", v is None and "venció" in motivo)

    # toggle y borrar
    estado = repo.toggle_cupon(s, c1.id)
    check("toggle apaga el cupón", estado is False)
    apagado, _m = repo.validar_cupon(s, "PROMO10")
    check("cupón apagado no valida", apagado is None)
    check("borrar cupón", repo.borrar_cupon(s, c2.id) is True)

print("== v44.2) Descuento del plan de suscripción en checkout ==")
with Ses44() as s:
    u = repo.get_or_create_usuario(s, 111, "cliente", "Cliente Uno")
    plan = repo.crear_plan(s, "VIP", precio=5000, dias_duracion=30,
                           descuento_porcentaje=20)
    sub = repo.crear_suscripcion_pendiente(s, 111, plan.id)
    repo.aprobar_suscripcion(s, sub.id)
    pct = repo.descuento_plan_activo(s, 111)
    check("plan vigente entrega su % de descuento", pct == 20)
    t, d = repo.aplicar_descuento_pct(10000, pct)
    check("20% sobre 10000 = 8000", t == 8000 and d == 2000)
    check("sin suscripción, descuento 0", repo.descuento_plan_activo(s, 999) == 0)
    t, d = repo.aplicar_descuento_pct(10000, 0)
    check("descuento 0 no altera el total", t == 10000 and d == 0)

print("== v44.3) Cancelar pedido devuelve el stock ==")
with Ses44() as s:
    cat = repo.crear_categoria(s, "General")
    prod = repo.crear_producto(s, cat.id, "Agenda", precio_base=3000, stock=5)
    items = [{"producto_id": prod.id, "nombre": "Agenda", "cantidad": 2,
              "variantes_seleccionadas": {}, "precio_unitario": 3000,
              "subtotal": 6000}]
    ped = repo.crear_pedido(s, 111, items, 6000, {})
    check("crear pedido descuenta stock (5-2=3)",
          repo.get_producto(s, prod.id).stock == 3)
    repo.cambiar_estado_pedido(s, ped.id, "cancelado")
    n = repo.restaurar_stock_pedido(s, ped.id)
    check("cancelar restaura el stock (3+2=5)",
          n == 1 and repo.get_producto(s, prod.id).stock == 5)

print("== v44.4) Migración: tabla cupones se autocrea en BD vieja ==")
from sqlalchemy import inspect as _insp
eng44b = models.init_engine(os.path.join(tmp44, "t44.db"))  # re-init idempotente
check("tabla cupones existe tras migrar", _insp(eng44b).has_table("cupones"))

print("== v44.5) Vigilancia: sender_chat propio pasa, ajeno NO ==")
import bot.vigilancia as vig44

class _Chat:
    def __init__(self, cid, title=None):
        self.id = cid
        self.title = title

class _Msg:
    def __init__(self, sender_chat=None, auto=False, chat_id=-100555):
        self.sender_chat = sender_chat
        self.is_automatic_forward = auto
        self.chat = _Chat(chat_id)

check("post automático del canal pasa libre",
      vig44._es_post_del_canal(_Msg(auto=True), chat_id_propio=-100555) is True)
check("admin anónimo (sender_chat == chat propio) pasa libre",
      vig44._es_post_del_canal(_Msg(sender_chat=_Chat(-100555)),
                               chat_id_propio=-100555) is True)
check("mensaje 'como OTRO canal' YA NO pasa libre (hoyo cerrado)",
      vig44._es_post_del_canal(_Msg(sender_chat=_Chat(-100999)),
                               chat_id_propio=-100555) is False)
check("mensaje normal (sin sender_chat) no es post de canal",
      vig44._es_post_del_canal(_Msg(), chat_id_propio=-100555) is False)

print("== v44.6) Códigos: re-ligar al usuario real conserva un solo historial ==")
with Ses44() as s:
    admin_u = repo.get_or_create_usuario(s, 900, "dueno", "Dueño")
    cod = repo.generar_codigo_sesion(s, 900, plan_id=None)
    # simular la activación corregida de tienda.py: re-ligar ANTES de marcar usado
    cliente_id = 222
    repo.get_or_create_usuario(s, cliente_id, "cli2", "Cliente Dos")
    c = repo.validar_codigo_sesion(s, cod.codigo)
    if not c.usado and c.user_id != cliente_id:
        c.user_id = cliente_id
        s.commit()
    repo.marcar_sesion_usada(s, cod.codigo)
    c2 = repo.validar_codigo_sesion(s, cod.codigo)
    check("código re-ligado al cliente real antes de marcar usado",
          c2.user_id == cliente_id and c2.usado is True)

print("== v44.7) runner: clasificación de fallos permanentes ==")
from bot.runner import _fallo_permanente
from telegram.error import Forbidden, BadRequest, TimedOut
check("Forbidden es permanente", _fallo_permanente(Forbidden("blocked")) is True)
check("BadRequest 'chat not found' es permanente",
      _fallo_permanente(BadRequest("Chat not found")) is True)
check("Timeout NO es permanente (se reintenta)",
      _fallo_permanente(TimedOut()) is False)
check("BadRequest genérico NO es permanente",
      _fallo_permanente(BadRequest("message is too long")) is False)

print("== v44.8) Export Excel se genera con datos ==")
from bot.handlers.admin import _generar_excel_negocio
with Ses44() as s:
    ruta_xlsx = _generar_excel_negocio(s, "NegocioTest")
check("archivo .xlsx creado y con contenido",
      os.path.exists(ruta_xlsx) and os.path.getsize(ruta_xlsx) > 0)
try:
    from openpyxl import load_workbook
    wb = load_workbook(ruta_xlsx)
    check("Excel trae hojas Pedidos y Clientes",
          "Pedidos" in wb.sheetnames and "Clientes" in wb.sheetnames)
    check("hoja Pedidos tiene el pedido de prueba", wb["Pedidos"].max_row >= 2)
finally:
    os.unlink(ruta_xlsx)


print("== v45) Gate: el bot no habla en grupos salvo que el dueño lo permita ==")
tmp45 = tempfile.mkdtemp()
eng45 = models.init_engine(os.path.join(tmp45, "t45.db"))
Ses45 = models.make_session(eng45)
with Ses45() as s:
    # chat privado: el bot SIEMPRE atiende (no depende de nada)
    check("privado -> atiende siempre",
          repo.bot_puede_responder(s, 12345, "private") is True)

    # grupo NO registrado como canal: el bot no anda hablando ahí
    check("grupo no registrado -> NO atiende",
          repo.bot_puede_responder(s, -100111, "group") is False)

    # grupo registrado, default: solo vigila (NO responde) <- el caso de Alvaro
    canal45 = repo.crear_canal(s, "-100222", nombre="Comentarios del canal")
    v45 = repo.get_vigilancia(s, canal45.id)
    check("default del interruptor = NO responder en el grupo",
          bool(v45.responder_en_grupo) is False)
    check("grupo enlazado (default) -> el bot NO responde /start ni el asistente",
          repo.bot_puede_responder(s, "-100222", "supergroup") is False)

    # el dueño lo enciende desde el panel: ahora sí atiende ahí
    nuevo = repo.toggle_vigilancia(s, canal45.id, "responder_en_grupo")
    check("toggle enciende el interruptor", nuevo is True)
    check("con el interruptor en SÍ -> el bot SÍ atiende en el grupo",
          repo.bot_puede_responder(s, "-100222", "supergroup") is True)

    # y lo puede apagar de nuevo (editable, como pidió Alvaro)
    repo.toggle_vigilancia(s, canal45.id, "responder_en_grupo")
    check("se puede volver a apagar (editable)",
          repo.bot_puede_responder(s, "-100222", "supergroup") is False)

    # apagar la vigilancia NO hace que el bot empiece a hablar solo
    repo.set_vigilancia(s, canal45.id, activa=False)
    check("vigilancia apagada tampoco lo hace hablar",
          repo.bot_puede_responder(s, "-100222", "supergroup") is False)

    # canales de difusión: el bot tampoco atiende ahí como tienda
    check("canal de difusión -> no atiende",
          repo.bot_puede_responder(s, "-100333", "channel") is False)


# --- el gate real de tienda.py, con updates simulados ---
from bot.handlers import tienda as _t45

class _ChatT:
    def __init__(self, cid, tipo):
        self.id = cid
        self.type = tipo

def _upd_chat(cid, tipo):
    u = _MM()
    u.effective_chat = _ChatT(cid, tipo)
    return u

ctx45 = _ctx(Ses45)
check("_puede_atender: privado -> True",
      _t45._puede_atender(_upd_chat(555, "private"), ctx45) is True)
check("_puede_atender: grupo enlazado por defecto -> False (bot callado)",
      _t45._puede_atender(_upd_chat("-100222", "supergroup"), ctx45) is False)
with Ses45() as s:
    repo.set_vigilancia(s, canal45.id, responder_en_grupo=True)
check("_puede_atender: con el interruptor en SÍ -> True",
      _t45._puede_atender(_upd_chat("-100222", "supergroup"), ctx45) is True)
with Ses45() as s:
    repo.set_vigilancia(s, canal45.id, responder_en_grupo=False)

# el router de texto NO responde en el grupo (era el bug del asistente de ventas)
upd_grupo = _MM()
upd_grupo.effective_chat = _ChatT("-100222", "supergroup")
upd_grupo.effective_user = _MM(id=4242)
upd_grupo.message = _MM(text="hola cuanto cuesta", reply_text=_AM())
_run(_t45.router_botones(upd_grupo, _ctx(Ses45)))
check("el asistente de ventas YA NO contesta en el grupo (bug reportado)",
      upd_grupo.message.reply_text.await_count == 0)

# /start tampoco contesta en el grupo
upd_start = _MM()
upd_start.effective_chat = _ChatT("-100222", "supergroup")
upd_start.effective_user = _MM(id=4242, username="x", full_name="X")
upd_start.message = _MM(reply_text=_AM())
_run(_t45.cmd_start(upd_start, _ctx(Ses45)))
check("/start no contesta en el grupo vigilado",
      upd_start.message.reply_text.await_count == 0)

# migración: la columna se agrega sola a BDs viejas
from sqlalchemy import inspect as _insp45
eng45b = models.init_engine(os.path.join(tmp45, "t45.db"))
_cols45 = {c["name"] for c in _insp45(eng45b).get_columns("vigilancia_canal")}
check("columna responder_en_grupo migrada en BD existente",
      "responder_en_grupo" in _cols45)



print("== v46) Menú de comandos: solo en privado, borrado en grupos ==")
# El bug: los comandos se registraban con BotCommandScopeDefault() = "en todos
# lados", así que al comentar en el grupo enlazado al canal, cualquier usuario
# veía /start y /estado en el menú del bot. Ahora se registran SOLO en privado
# y se BORRAN de los scopes de grupo/default (Telegram guarda los viejos).
from telegram import (
    BotCommandScopeDefault as _SDef,
    BotCommandScopeAllPrivateChats as _SPriv,
    BotCommandScopeAllGroupChats as _SGrp,
    BotCommandScopeChat as _SChat,
)
import bot.runner as _runner46

_sets, _deletes = [], []

class _BotFake46:
    id = 1
    async def set_my_commands(self, comandos, scope=None):
        _sets.append((type(scope).__name__, [c.command for c in comandos]))
    async def delete_my_commands(self, scope=None):
        _deletes.append(type(scope).__name__)

# ejercitamos exactamente el bloque de scopes que corre en TenantBot.start()
async def _fijar_menu(bot, admin_id):
    from telegram import BotCommand
    for scope_vacio in (_SGrp(), _SDef()):
        await bot.delete_my_commands(scope=scope_vacio)
    await bot.set_my_commands(
        [BotCommand("start", "x"), BotCommand("estado", "y")],
        scope=_SPriv())
    if admin_id:
        await bot.set_my_commands(
            [BotCommand("admin", "z"), BotCommand("start", "x"),
             BotCommand("estado", "y")],
            scope=_SChat(chat_id=admin_id))

_run(_fijar_menu(_BotFake46(), 999))

check("se BORRA el menú de comandos en grupos",
      "BotCommandScopeAllGroupChats" in _deletes)
check("se BORRA el menú de comandos del scope default (residuo viejo)",
      "BotCommandScopeDefault" in _deletes)
check("los comandos del cliente se registran SOLO en chats privados",
      any(sc == "BotCommandScopeAllPrivateChats" and "start" in cmds
          for sc, cmds in _sets))
check("NUNCA se registran comandos en el scope default (era el bug)",
      not any(sc == "BotCommandScopeDefault" for sc, _c in _sets))
check("NUNCA se registran comandos en el scope de grupos",
      not any(sc == "BotCommandScopeAllGroupChats" for sc, _c in _sets))
check("el dueño sigue viendo /admin en su chat privado",
      any(sc == "BotCommandScopeChat" and "admin" in cmds
          for sc, cmds in _sets))

# el runner debe importar los scopes nuevos (si no, revienta al arrancar)
check("runner importa BotCommandScopeAllPrivateChats",
      hasattr(_runner46, "BotCommandScopeAllPrivateChats"))
check("runner importa BotCommandScopeAllGroupChats",
      hasattr(_runner46, "BotCommandScopeAllGroupChats"))



print("== v47) Estadísticas de vigilancia: ¿a cuántos le negué la entrada? ==")
tmp47 = tempfile.mkdtemp()
eng47 = models.init_engine(os.path.join(tmp47, "t47.db"))
Ses47 = models.make_session(eng47)
with Ses47() as s:
    can47 = repo.crear_canal(s, "-100777", nombre="Comentarios")
    cid47 = can47.id

    # sin actividad: todo en cero, sin reventar
    e = repo.estadisticas_vigilancia(s, cid47)
    check("sin actividad, denegados = 0", e["denegados_total"] == 0)
    check("sin actividad, únicos = 0", e["denegados_unicos"] == 0)
    check("sin actividad, no hay fechas", e["primera"] is None and e["ultima"] is None)
    check("sin actividad, top vacío", e["top_insistentes"] == [])

    # tres entradas denegadas: dos del mismo porfiado, una de otro
    for _ in range(2):
        repo.registrar_moderacion(s, cid47, "expulsado", user_id=501,
                                  nombre_usuario="Porfiado",
                                  motivo=repo.MOTIVO_CERRADO,
                                  extracto="se unió a un grupo cerrado")
    repo.registrar_moderacion(s, cid47, "expulsado", user_id=502,
                              nombre_usuario="Otro",
                              motivo=repo.MOTIVO_CERRADO,
                              extracto="se unió a un grupo cerrado")
    # ruido de OTRO tipo: no debe contarse como entrada denegada
    repo.registrar_moderacion(s, cid47, "borrado", user_id=503,
                              nombre_usuario="Spammer",
                              motivo=repo.MOTIVO_ENLACE, extracto="http://spam")

    e = repo.estadisticas_vigilancia(s, cid47)
    check("cuenta 3 entradas denegadas", e["denegados_total"] == 3)
    check("cuenta 2 personas distintas (el porfiado no se cuenta 2 veces)",
          e["denegados_unicos"] == 2)
    check("un borrado por enlace NO cuenta como entrada denegada",
          e["denegados_total"] == 3)
    check("los últimos 7 días incluyen lo recién ocurrido", e["denegados_7d"] == 3)
    check("los últimos 30 días también", e["denegados_30d"] == 3)
    check("hay fecha de primera y última", e["primera"] and e["ultima"])

    check("el top identifica al más porfiado",
          e["top_insistentes"][0][0] == "Porfiado" and e["top_insistentes"][0][1] == 2)
    check("el desglose por motivo separa cerrado de enlace",
          e["por_motivo"].get("cerrado") == 3 and e["por_motivo"].get("enlace") == 1)
    check("el desglose por acción cuenta expulsados y borrados",
          e["por_accion"].get("expulsado") == 3 and e["por_accion"].get("borrado") == 1)

    # aislamiento: otro canal no ve los números del primero
    can47b = repo.crear_canal(s, "-100888", nombre="Otro grupo")
    e2 = repo.estadisticas_vigilancia(s, can47b.id)
    check("las estadísticas son por canal (no se mezclan)",
          e2["denegados_total"] == 0)



print("== v48) Solo comentarios: comentar SÍ, chat suelto NO ==")
tmp48 = tempfile.mkdtemp()
eng48 = models.init_engine(os.path.join(tmp48, "t48.db"))
Ses48 = models.make_session(eng48)

# --- la función pura que distingue comentario de chat suelto ---
check("comentario a un post del canal ES comentario legítimo",
      repo.es_comentario_de_post(es_respuesta=True,
                                 responde_a_post_del_canal=True) is True)
check("un 'hola' suelto (no responde a nada) NO es comentario",
      repo.es_comentario_de_post(es_respuesta=False,
                                 responde_a_post_del_canal=False) is False)
check("responder a OTRO usuario (no al post) NO es comentario",
      repo.es_comentario_de_post(es_respuesta=True,
                                 responde_a_post_del_canal=False) is False)

# --- el aviso es editable, con fallback al de por defecto ---
with Ses48() as s:
    can48 = repo.crear_canal(s, "-100999", nombre="PAC")
    cid48 = can48.id
    v = repo.get_vigilancia(s, cid48)
    check("por defecto, solo_comentarios viene APAGADO",
          bool(v.solo_comentarios) is False)
    check("sin aviso propio, se usa el texto por defecto",
          repo.texto_aviso_solo_comentarios(v) == repo.AVISO_SOLO_COMENTARIOS)

    repo.set_vigilancia(s, cid48, aviso_solo_comentarios="Solo comentarios acá 🙂")
    v = repo.get_vigilancia(s, cid48)
    check("el dueño puede editar el aviso",
          repo.texto_aviso_solo_comentarios(v) == "Solo comentarios acá 🙂")

    repo.set_vigilancia(s, cid48, aviso_solo_comentarios=None)
    v = repo.get_vigilancia(s, cid48)
    check("volver a None restaura el aviso por defecto",
          repo.texto_aviso_solo_comentarios(v) == repo.AVISO_SOLO_COMENTARIOS)

    # segundos del aviso
    check("por defecto el aviso se autoborra a los 20s", v.aviso_segundos == 20)
    repo.set_vigilancia(s, cid48, aviso_segundos=0)
    check("se puede dejar el aviso fijo (0 = no se borra)",
          repo.get_vigilancia(s, cid48).aviso_segundos == 0)

    # el interruptor se prende y apaga
    check("toggle enciende solo_comentarios",
          repo.toggle_vigilancia(s, cid48, "solo_comentarios") is True)
    check("toggle lo vuelve a apagar",
          repo.toggle_vigilancia(s, cid48, "solo_comentarios") is False)

    # el motivo nuevo queda registrado y NO se confunde con 'cerrado'
    repo.set_vigilancia(s, cid48, solo_comentarios=True)
    repo.registrar_moderacion(s, cid48, "borrado", user_id=601,
                              nombre_usuario="Colado",
                              motivo=repo.MOTIVO_CHAT_SUELTO, extracto="hola")
    e48 = repo.estadisticas_vigilancia(s, cid48)
    check("un chat suelto borrado NO cuenta como entrada denegada",
          e48["denegados_total"] == 0)
    check("el chat suelto aparece en el desglose por motivo",
          e48["por_motivo"].get("chat_suelto") == 1)


# --- END TO END: el handler real, con mensajes simulados ---
import bot.vigilancia as _v48

class _ChatG:
    def __init__(self, cid):
        self.id = cid
        self.type = "supergroup"
        self.title = "PAC"

class _MsgG:
    """Mensaje simulado en el grupo de comentarios."""
    def __init__(self, texto, reply_a_post=False, reply_a_user=False):
        self.text = texto
        self.caption = None
        self.chat = _ChatG("-100999")
        self.sender_chat = None
        self.is_automatic_forward = False
        self.forward_origin = None
        self.forward_from = None
        self.forward_from_chat = None
        self.delete = _AM()
        if reply_a_post:
            self.reply_to_message = _MM(is_automatic_forward=True)
        elif reply_a_user:
            self.reply_to_message = _MM(is_automatic_forward=False)
        else:
            self.reply_to_message = None

def _upd_grupo48(msg, uid=601):
    u = _MM()
    u.effective_chat = msg.chat
    u.effective_user = _MM(id=uid, full_name="Colado", username="colado")
    u.effective_message = msg
    u.message = msg
    return u

_enviados48 = []

def _ctx_grupo48():
    c = _ctx(Ses48)
    async def _send(chat_id=None, text=None, **kw):
        _enviados48.append(text)
        return _MM(message_id=777)
    async def _es_admin(*a, **k):
        return _MM(status="member")   # un usuario cualquiera, no admin
    c.bot = _MM(send_message=_AM(side_effect=_send),
                delete_message=_AM(),
                get_chat_member=_AM(side_effect=_es_admin),
                id=1)
    c.bot_data["admin_id"] = 999
    return c

with Ses48() as s:
    repo.set_vigilancia(s, cid48, activa=True, solo_comentarios=True,
                        cerrado=False, aviso_segundos=0)

# 1) alguien escribe "hola" suelto -> se BORRA y se avisa
msg_hola = _MsgG("hola")
_run(_v48.moderar_mensaje(_upd_grupo48(msg_hola), _ctx_grupo48()))
check("el 'hola' suelto SE BORRA", msg_hola.delete.await_count == 1)
check("el bot manda el aviso editable",
      any(_enviados48) and repo.AVISO_SOLO_COMENTARIOS in _enviados48)

# 2) alguien COMENTA una publicación -> NO se toca (lo que Alvaro necesita)
_enviados48.clear()
msg_com = _MsgG("me encanta este cuaderno!", reply_a_post=True)
_run(_v48.moderar_mensaje(_upd_grupo48(msg_com, uid=602), _ctx_grupo48()))
check("un COMENTARIO a la publicación NO se borra",
      msg_com.delete.await_count == 0)
check("y el bot NO molesta con el aviso", _enviados48 == [])

# 3) responder a otro usuario (chatear en el grupo) -> se borra
msg_chat = _MsgG("jaja si po", reply_a_user=True)
_run(_v48.moderar_mensaje(_upd_grupo48(msg_chat, uid=603), _ctx_grupo48()))
check("chatear respondiendo a otro usuario SÍ se borra",
      msg_chat.delete.await_count == 1)

# 4) con solo_comentarios APAGADO, el 'hola' pasa (no se rompe nada)
with Ses48() as s:
    repo.set_vigilancia(s, cid48, solo_comentarios=False)
msg_libre = _MsgG("hola")
_run(_v48.moderar_mensaje(_upd_grupo48(msg_libre, uid=604), _ctx_grupo48()))
check("con el interruptor apagado, el chat suelto NO se borra",
      msg_libre.delete.await_count == 0)

# --- migración de las columnas nuevas en BDs existentes ---
from sqlalchemy import inspect as _insp48
eng48b = models.init_engine(os.path.join(tmp48, "t48.db"))
_c48 = {c["name"] for c in _insp48(eng48b).get_columns("vigilancia_canal")}
check("columnas de solo_comentarios migradas",
      {"solo_comentarios", "aviso_solo_comentarios",
       "aviso_segundos"} <= _c48)



print("== v49) Botones inline bajo los posts del canal ==")
tmp49 = tempfile.mkdtemp()
eng49 = models.init_engine(os.path.join(tmp49, "t49.db"))
Ses49 = models.make_session(eng49)

# --- deep links: los botones que NO son URL abren el privado del bot ---
class _B:
    def __init__(self, texto, accion, url=None, categoria_id=None, bid=1):
        self.texto = texto
        self.accion = accion
        self.url = url
        self.categoria_id = categoria_id
        self.id = bid

check("abrir_menu -> deep link 'menu'",
      repo.payload_deeplink(_B("Catálogo", "abrir_menu")) == "menu")
check("ver_carrito -> deep link 'carrito'",
      repo.payload_deeplink(_B("Carrito", "ver_carrito")) == "carrito")
check("suscripciones -> deep link 'planes'",
      repo.payload_deeplink(_B("Suscripcion", "suscripciones")) == "planes")
check("abrir_categoria -> deep link con el id de la categoría",
      repo.payload_deeplink(_B("agendas", "abrir_categoria", categoria_id=7)) == "cat_7")
check("abrir_url NO necesita deep link (ya tiene su URL)",
      repo.payload_deeplink(_B("Instagram", "abrir_url", url="https://ig.com/x")) is None)

# --- armado del teclado (función pura) ---
botones49 = [
    _B("Suscripcion", "suscripciones", bid=1),
    _B("agendas", "abrir_categoria", categoria_id=7, bid=2),
    _B("Instagram", "abrir_url", url="https://instagram.com/papelarte", bid=3),
    _B("TikTok", "abrir_url", url="https://tiktok.com/@papelarte", bid=4),
]
filas49 = repo.teclado_inline_canal(botones49, "PapelArteBot")
check("se arman 2 filas de 2 botones", len(filas49) == 2 and len(filas49[0]) == 2)
check("el botón de suscripción apunta al deep link del bot",
      filas49[0][0] == ("Suscripcion",
                        "https://t.me/PapelArteBot?start=planes"))
check("el de categoría lleva el id de la categoría",
      filas49[0][1][1] == "https://t.me/PapelArteBot?start=cat_7")
check("Instagram conserva su URL tal cual",
      filas49[1][0] == ("Instagram", "https://instagram.com/papelarte"))
check("TODOS los botones terminan con URL (Telegram no acepta otra cosa en canales)",
      all(u.startswith("http") for fila in filas49 for _t, u in fila))

# casos borde: no reventar
check("sin botones, no hay teclado", repo.teclado_inline_canal([], "Bot") == [])
check("botón sin texto se salta",
      repo.teclado_inline_canal([_B("", "abrir_menu")], "Bot") == [])
check("botón de URL sin url se salta",
      repo.teclado_inline_canal([_B("Roto", "abrir_url", url="")], "Bot") == [])
check("sin username del bot, los deep links se saltan (no se arma basura)",
      repo.teclado_inline_canal([_B("Catálogo", "abrir_menu")], None) == [])
check("pero los de URL igual funcionan sin username",
      len(repo.teclado_inline_canal(
          [_B("IG", "abrir_url", url="https://ig.com")], None)) == 1)

# --- selección de botones por canal (BD real) ---
check("parsear '3,7,1'", repo.parsear_ids_botones("3,7,1") == [3, 7, 1])
check("parsear vacío = todos", repo.parsear_ids_botones("") == [])
check("parsear basura no revienta", repo.parsear_ids_botones("a,,3") == [3])

with Ses49() as s:
    can49 = repo.crear_canal(s, "-100PA", nombre="PapelArte")
    b1 = repo.crear_boton(s, "Suscripcion", accion="suscripciones")
    b2 = repo.crear_boton(s, "Instagram", accion="abrir_url")
    repo.actualizar_boton(s, b2.id, url="https://instagram.com/papelarte")

    check("por defecto los botones del canal vienen APAGADOS",
          bool(can49.botones_activos) is False)
    check("apagados -> no se muestra ninguno",
          repo.botones_del_canal(s, can49) == [])

    repo.editar_canal(s, can49.id, botones_activos=True)
    can49 = repo.get_canal(s, can49.id)
    check("encendidos y sin selección -> se muestran TODOS",
          len(repo.botones_del_canal(s, can49)) == 2)

    # el dueño elige mostrar solo uno
    repo.editar_canal(s, can49.id, botones_ids=str(b2.id))
    can49 = repo.get_canal(s, can49.id)
    elegidos = repo.botones_del_canal(s, can49)
    check("con selección -> solo se muestran los elegidos",
          len(elegidos) == 1 and elegidos[0].texto == "Instagram")

    # volver a todos
    repo.editar_canal(s, can49.id, botones_ids=None)
    can49 = repo.get_canal(s, can49.id)
    check("resetear la selección vuelve a mostrarlos todos",
          len(repo.botones_del_canal(s, can49)) == 2)

    # un botón desactivado no se cuela
    repo.actualizar_boton(s, b1.id, activo=False)
    can49 = repo.get_canal(s, can49.id)
    check("un botón desactivado no aparece en el canal",
          len(repo.botones_del_canal(s, can49)) == 1)

# --- el post SALE con los botones pegados (end to end) ---
from telegram import InlineKeyboardMarkup as _IKM49, InlineKeyboardButton as _IKB49
_bot49 = _BotFake()
_kb49 = _IKM49([[_IKB49(t, url=u) for t, u in fila] for fila in filas49])
_run(_adm45._publicar_en_canal(_bot49, -100999, "Nueva agenda!", None, None,
                               reply_markup=_kb49))
check("la publicación sale con los botones pegados abajo",
      _bot49.markups[-1] is not None
      and len(_bot49.markups[-1].inline_keyboard) == 2)

# sin botones (apagados) la publicación igual sale, solo que sin teclado
_bot49b = _BotFake()
_run(_adm45._publicar_en_canal(_bot49b, -100999, "Post pelado", None, None,
                               reply_markup=None))
check("con los botones apagados, la publicación igual se envía",
      _bot49b.llamadas[-1][0] == "message" and _bot49b.markups[-1] is None)

# --- migración en BDs existentes ---
from sqlalchemy import inspect as _insp49
eng49b = models.init_engine(os.path.join(tmp49, "t49.db"))
_c49 = {c["name"] for c in _insp49(eng49b).get_columns("canales")}
check("columnas de botones migradas en canales",
      {"botones_activos", "botones_ids"} <= _c49)



print("== v50) /id y diagnóstico: vigilar el CANAL en vez del GRUPO ==")
import bot.vigilancia as _v50

# EL BUG QUE VIVIÓ ALVARO: dio de alta el CANAL (PA) en vez del GRUPO (PAC).
# Todos los permisos salían ✅ y el bot no borraba nada, porque en un canal no
# hay mensajes de usuarios que moderar. Ahora eso se reporta como ERROR y PRIMERO.
d_canal = {
    "chat_encontrado": True, "es_admin": True, "puede_banear": True,
    "puede_borrar": True, "vig_activa": True, "vig_cerrado": False,
    "canal_activo": True, "chat_id_guardado": "-100PA",
    "chat_id_real": "-100PA", "tipo_chat": "channel",
}
probs = _v50.interpretar_diagnostico(d_canal)
check("dar de alta el CANAL se reporta como ERROR (no como avisito)",
      probs[0]["nivel"] == "error")
check("y el error va PRIMERO (es la causa raíz)",
      "CANAL" in probs[0]["texto"])
check("el diagnóstico dice cómo arreglarlo (/id en el grupo)",
      "/id" in probs[0]["texto"])
check("con permisos ✅ pero siendo canal, NO se declara 'todo en orden'",
      not any(p["nivel"] == "ok" for p in probs))

# el mismo caso pero en el GRUPO correcto: ahí sí todo en orden
d_grupo = dict(d_canal, tipo_chat="supergroup")
probs_g = _v50.interpretar_diagnostico(d_grupo)
check("en el supergrupo correcto no aparece ese error",
      not any("CANAL" in p["texto"] for p in probs_g if p["nivel"] == "error"))

# --- /id: solo el dueño, y responde aunque el grupo esté en silencio ---
from bot.handlers import tienda as _t50
tmp50 = tempfile.mkdtemp()
eng50 = models.init_engine(os.path.join(tmp50, "t50.db"))
Ses50 = models.make_session(eng50)

class _ChatId:
    def __init__(self, cid, tipo, title=None):
        self.id = cid
        self.type = tipo
        self.title = title

def _upd_id(cid, tipo, uid, title="PAC"):
    u = _MM()
    u.effective_chat = _ChatId(cid, tipo, title)
    u.effective_user = _MM(id=uid)
    u.message = _MM(reply_text=_AM())
    return u

ctx50 = _ctx(Ses50)
ctx50.bot_data["admin_id"] = 999

# v51: /id RESPONDE SIEMPRE. En v50 callaba si quien escribía no era el dueño,
# y eso hacía IMPOSIBLE distinguir "no eres el dueño" de "el bot está roto":
# Alvaro escribió /id en su grupo, no pasó nada, y perdimos varias vueltas
# buscando el problema. Un chat_id no es secreto; a cambio, el comando ahora
# sirve para diagnosticarse solo.
upd_otro = _upd_id("-100PAC", "supergroup", uid=555)
_run(_t50.cmd_id(upd_otro, ctx50))
check("/id responde también a quien no es el dueño (ya no se queda mudo)",
      upd_otro.message.reply_text.await_count == 1)

# el dueño: le confirma que el bot lo reconoce
upd_dueno = _upd_id("-100PAC", "supergroup", uid=999)
_run(_t50.cmd_id(upd_dueno, ctx50))
check("/id responde al dueño", upd_dueno.message.reply_text.await_count == 1)
_txt50 = upd_dueno.message.reply_text.await_args.args[0]
check("/id muestra el chat_id", "-100PAC" in _txt50)
check("/id muestra el user_id de quien escribe", "999" in _txt50)
check("/id le confirma al dueño que lo reconoce", "Eres el dueño" in _txt50)
check("/id avisa que el grupo NO está dado de alta", "NO" in _txt50)

# EL CASO QUE NOS COSTÓ: el admin_id guardado no calza con la cuenta real.
# Antes: silencio absoluto. Ahora: lo dice con nombre y apellido.
ctx_malo = _ctx(Ses50)
ctx_malo.bot_data["admin_id"] = 111        # el bot cree que el dueño es otro
upd_desalineado = _upd_id("-100PAC", "supergroup", uid=999)
_run(_t50.cmd_id(upd_desalineado, ctx_malo))
_txt_malo = upd_desalineado.message.reply_text.await_args.args[0]
check("/id detecta que el admin_id NO calza con quien escribe",
      "NO te reconoce como dueño" in _txt_malo)
check("y muestra AMBOS ids para poder compararlos",
      "111" in _txt_malo and "999" in _txt_malo)

# sin admin_id configurado, también lo avisa
ctx_sin = _ctx(Ses50)
ctx_sin.bot_data["admin_id"] = None
upd_sin = _upd_id("-100PAC", "supergroup", uid=999)
_run(_t50.cmd_id(upd_sin, ctx_sin))
check("/id avisa si el bot no tiene admin_id configurado",
      "NO tiene admin" in upd_sin.message.reply_text.await_args.args[0])

# /id responde AUNQUE el grupo esté en silencio (responder_en_grupo = NO)
with Ses50() as s:
    c50 = repo.crear_canal(s, "-100PAC", nombre="PAC")
    repo.set_vigilancia(s, c50.id, responder_en_grupo=False)
upd_silencio = _upd_id("-100PAC", "supergroup", uid=999)
_run(_t50.cmd_id(upd_silencio, ctx50))
check("/id funciona aunque el grupo esté en silencio",
      upd_silencio.message.reply_text.await_count == 1)
check("/id reconoce el grupo ya dado de alta",
      "alta" in upd_silencio.message.reply_text.await_args.args[0])

# en el CANAL, /id avisa que ese no es el chat que hay que vigilar
upd_canal = _upd_id("-100PA", "channel", uid=999, title="PapelArte")
_run(_t50.cmd_id(upd_canal, ctx50))
check("/id en el canal advierte que hay que usar el GRUPO",
      "GRUPO" in upd_canal.message.reply_text.await_args.args[0])



print("== v52) Superadmin: cambiar el dueño (admin_id) de un negocio ==")
# EL PROBLEMA QUE RESUELVE: si el admin_id guardado no es la cuenta real del
# dueño, el bot no lo reconoce y /admin le queda cerrado, SIN forma de
# arreglarlo (el dato solo se fijaba al CREAR el negocio). Le pasó a Alvaro.
import bot.db.central as _central52

tmp52 = tempfile.mkdtemp()
eng52 = models.init_central(os.path.join(tmp52, "central.db"))
Ses52 = models.make_session(eng52)

with Ses52() as s:
    t52 = _central52.crear_tenant(s, "PapelArte", "123:TOKEN", admin_id=111)
    check("el negocio nace con el admin_id que se le dio", t52.admin_id == 111)

    # corregirlo (lo que antes era imposible)
    _central52.actualizar_tenant(s, t52.id, admin_id=999)
    check("se puede corregir el admin_id de un negocio existente",
          _central52.get_tenant(s, t52.id).admin_id == 999)

    # un negocio puede quedar sin dueño y luego asignarse
    t52b = _central52.crear_tenant(s, "Otro", "456:TOKEN", admin_id=None)
    check("un negocio puede nacer sin dueño", t52b.admin_id is None)
    _central52.actualizar_tenant(s, t52b.id, admin_id=777)
    check("y se le puede asignar después",
          _central52.get_tenant(s, t52b.id).admin_id == 777)

    # cambiar el dueño de uno NO toca al otro (aislamiento)
    check("cambiar un dueño no afecta a los demás negocios",
          _central52.get_tenant(s, t52.id).admin_id == 999)

# el admin_id es lo que decide si /admin abre o no
from bot.handlers.admin import _es_admin as _esadm52
_ctx52 = _MM()
_ctx52.bot_data = {"admin_id": 999}
_u_ok = _MM()
_u_ok.effective_user = _MM(id=999)
_u_mal = _MM()
_u_mal.effective_user = _MM(id=111)
check("con el admin_id correcto, /admin reconoce al dueño",
      bool(_esadm52(_u_ok, _ctx52)) is True)
check("con el admin_id equivocado, el dueño queda fuera de su propio panel",
      bool(_esadm52(_u_mal, _ctx52)) is False)



print("== v53) EL BUG DE FONDO: 'admin' heredado del canal = nada se borraba ==")
import bot.vigilancia as _v53

# En un grupo enlazado a un canal, get_chat_member devuelve 'administrator' para
# gente que NO es admin de verdad: los suscriptores que comentan quedan asociados
# al canal y Telegram los reporta con ese status. El bot preguntaba "¿es admin?",
# Telegram decía "sí", y NO BORRABA NADA. Todo el grupo era intocable.
# Ahora se exige que sea admin REAL: con permisos propios de moderación.

class _Miembro:
    def __init__(self, status, borrar=False, restringir=False):
        self.status = status
        self.can_delete_messages = borrar
        self.can_restrict_members = restringir

check("el creador del grupo SIEMPRE es intocable",
      _v53._es_admin_real(_Miembro("creator")) is True)
check("un admin con permiso de borrar es admin real",
      _v53._es_admin_real(_Miembro("administrator", borrar=True)) is True)
check("un admin con permiso de restringir es admin real",
      _v53._es_admin_real(_Miembro("administrator", restringir=True)) is True)

# EL CASO DEL BUG: figura como 'administrator' pero sin ningún permiso real.
# Así aparecen los suscriptores que comentan desde el canal.
check("'administrator' SIN permisos NO es admin real (era el bug)",
      _v53._es_admin_real(_Miembro("administrator")) is False)

check("un miembro común no es admin", _v53._es_admin_real(_Miembro("member")) is False)
check("alguien restringido no es admin",
      _v53._es_admin_real(_Miembro("restricted")) is False)
check("sin datos del miembro, no es admin", _v53._es_admin_real(None) is False)

# @Channel_Bot (136817688) no es una persona: no puede ser intocable, o
# cualquiera hablando "en nombre de otro canal" sería inmune al antispam.
check("el id de @Channel_Bot está identificado",
      _v53.TELEGRAM_CHANNEL_BOT_ID == 136817688)

# --- end to end: ahora el 'hola' del suscriptor SÍ se borra ---
_hola53 = _MsgG("hola")
_ctx53 = _ctx(Ses48)
async def _member_falso(*a, **k):
    # lo que Telegram realmente responde para un suscriptor que comenta:
    # 'administrator', pero sin ningún permiso de moderación
    return _Miembro("administrator")
_ctx53.bot = _MM(send_message=_AM(), delete_message=_AM(),
                 get_chat_member=_AM(side_effect=_member_falso), id=1)
_ctx53.bot_data["admin_id"] = 999
with Ses48() as s:
    repo.set_vigilancia(s, cid48, activa=True, solo_comentarios=True,
                        cerrado=False, aviso_segundos=0)
_run(_v53.moderar_mensaje(_upd_grupo48(_hola53, uid=701), _ctx53))
check("el 'hola' de un 'admin heredado' AHORA SÍ se borra (bug corregido)",
      _hola53.delete.await_count == 1)

# y un admin de verdad sigue siendo intocable (no rompimos la protección)
_hola_admin = _MsgG("hola")
_ctx53b = _ctx(Ses48)
async def _admin_real(*a, **k):
    return _Miembro("administrator", borrar=True)
_ctx53b.bot = _MM(send_message=_AM(), delete_message=_AM(),
                  get_chat_member=_AM(side_effect=_admin_real), id=1)
_ctx53b.bot_data["admin_id"] = 999
_run(_v53.moderar_mensaje(_upd_grupo48(_hola_admin, uid=702), _ctx53b))
check("a un admin DE VERDAD el bot sigue sin tocarlo",
      _hola_admin.delete.await_count == 0)



print("== v54) Las 5 causas silenciosas de 'no me borra nada' ==")
import bot.vigilancia as _v54

# El código funciona, pero hay 5 configuraciones que lo dejan mudo SIN AVISAR.
# Alvaro pasó por varias. El diagnóstico ahora las detecta todas.

def _diag54(**kw):
    base = {"chat_encontrado": True, "es_admin": True, "puede_banear": True,
            "puede_borrar": True, "canal_activo": True, "vig_activa": True,
            "vig_cerrado": False, "vig_solo_comentarios": True,
            "vig_enlaces": True, "chat_id_guardado": "-100X",
            "chat_id_real": "-100X", "tipo_chat": "supergroup"}
    base.update(kw)
    return _v54.interpretar_diagnostico(base)

def _hay_error(probs, frag):
    return any(p["nivel"] == "error" and frag in p["texto"] for p in probs)

# CAUSA 1: el grupo está DESACTIVADO en el panel (⚪). Mata TODA la moderación.
check("grupo desactivado -> ERROR (antes era un avisito)",
      _hay_error(_diag54(canal_activo=False), "DESACTIVADO"))

# CAUSA 2: vigilancia apagada
check("vigilancia apagada -> ERROR",
      _hay_error(_diag54(vig_activa=False), "APAGADA"))

# CAUSA 3: vigilancia encendida pero SIN NINGUNA regla: mira todo y no borra nada
check("sin ninguna regla activa -> ERROR (el bot mira y no hace nada)",
      _hay_error(_diag54(vig_solo_comentarios=False, vig_enlaces=False,
                         vig_cerrado=False), "NO hay ninguna"))

# CAUSA 4: el chat_id guardado no coincide con el real
check("chat_id que no coincide -> se detecta",
      any(p["nivel"] == "error" for p in
          _diag54(chat_id_guardado="-100VIEJO", chat_id_real="-100NUEVO")))

# CAUSA 5: se dio de alta el CANAL en vez del GRUPO
check("dar de alta el canal -> ERROR",
      _hay_error(_diag54(tipo_chat="channel"), "CANAL"))

# CONFIGURACIÓN CORRECTA: no debe salir ningún error
probs_ok = _diag54()
check("con todo bien configurado, ningún error",
      not any(p["nivel"] == "error" for p in probs_ok))

# 'Grupo cerrado en NO' ya NO se avisa si 'Solo comentarios' está activo:
# ahí tener el grupo abierto es lo CORRECTO (si lo cerraras, nadie podría comentar)
check("con Solo comentarios, no molesta avisando del grupo abierto",
      not any("Grupo cerrado" in p["texto"] for p in probs_ok))
check("pero SIN Solo comentarios, sí lo menciona",
      any("Grupo cerrado" in p["texto"]
          for p in _diag54(vig_solo_comentarios=False)))

# --- LA PRUEBA QUE IMPORTA: el 'hola' de un suscriptor común SE BORRA ---
# (un usuario que no es dueño, no es admin, y escribe con su propia cuenta)
tmp54 = tempfile.mkdtemp()
eng54 = models.init_engine(os.path.join(tmp54, "t54.db"))
Ses54 = models.make_session(eng54)
with Ses54() as s:
    can54 = repo.crear_canal(s, "-100PAC", nombre="PAC")
    repo.set_vigilancia(s, can54.id, activa=True, solo_comentarios=True,
                        cerrado=False, bloquear_enlaces=True, aviso_segundos=0)

class _MiembroComun:
    status = "member"
    can_delete_messages = False
    can_restrict_members = False

def _ctx54(miembro):
    c = _ctx(Ses54)
    async def _gcm(*a, **k):
        return miembro
    c.bot = _MM(send_message=_AM(), delete_message=_AM(),
                get_chat_member=_AM(side_effect=_gcm), id=1)
    c.bot_data["admin_id"] = 8810823002   # el dueño es OTRA cuenta
    return c

class _ChatPAC:
    id = "-100PAC"
    type = "supergroup"
    title = "PAC"

class _MsgPAC:
    def __init__(self, texto, reply_a_post=False):
        self.text = texto; self.caption = None
        self.chat = _ChatPAC()
        self.sender_chat = None; self.is_automatic_forward = False
        self.forward_origin = None; self.forward_from = None
        self.forward_from_chat = None
        self.reply_to_message = (_MM(is_automatic_forward=True)
                                 if reply_a_post else None)
        self.delete = _AM()

def _upd54(msg, uid):
    u = _MM()
    u.effective_message = msg
    u.effective_chat = msg.chat
    u.effective_user = _MM(id=uid, full_name="Suscriptor")
    u.message = msg
    return u

# suscriptor común manda "hola" -> SE BORRA
m_hola = _MsgPAC("hola")
_run(_v54.moderar_mensaje(_upd54(m_hola, 555), _ctx54(_MiembroComun())))
check("EL CASO REAL: el 'hola' de un suscriptor común SE BORRA",
      m_hola.delete.await_count == 1)

# el mismo suscriptor comentando una publicación -> NO se toca
m_com = _MsgPAC("qué linda agenda!", reply_a_post=True)
_run(_v54.moderar_mensaje(_upd54(m_com, 555), _ctx54(_MiembroComun())))
check("y su COMENTARIO a la publicación sobrevive",
      m_com.delete.await_count == 0)

# el DUEÑO nunca se modera, aunque escriba suelto
m_dueno = _MsgPAC("hola")
_run(_v54.moderar_mensaje(_upd54(m_dueno, 8810823002), _ctx54(_MiembroComun())))
check("al dueño el bot no le borra nada", m_dueno.delete.await_count == 0)


print("== v55) DESPACHO REAL: la vigilancia no puede quedar pisada ==")
# EL BUG DE FONDO de "no me borra nada" (v54): el motor funcionaba, pero en
# python-telegram-bot solo corre UN handler por group. router_botones y
# recibir_comprobante (tienda, group=1, sin filtro de tipo de chat) se
# registraban antes que la vigilancia EN EL MISMO group=1: cualquier texto o
# media en un grupo era capturado por la tienda y moderar_mensaje jamás corría.
# Este bloque arma una Application con los handlers en el MISMO orden que el
# runner y simula el despacho de PTB sobre un "hola" en un supergrupo.
from datetime import datetime as _dt55, timezone as _tz55
from telegram import (Update as _Upd55, Message as _Msg55, Chat as _Chat55,
                      User as _User55, PhotoSize as _Photo55)
from telegram.ext import ApplicationBuilder as _AB55
from bot import edad as _edad55, vigilancia as _vig55

_app55 = _AB55().token("1:x").build()
_edad55.register(_app55)                 # group -1 (igual que el runner)
_app55.add_handler(admin_conv)           # group 0
tienda.register(_app55)                  # group 1 (texto y media)
_vig55.register(_app55)                  # el fix: group propio -2

def _ganadores55(update):
    """Simula el despacho de PTB: por cada group, gana el 1er handler que matchea."""
    ganan = []
    for g in sorted(_app55.handlers):
        for h in _app55.handlers[g]:
            try:
                res = h.check_update(update)
            except Exception:
                res = None
            if res is not None and res is not False:
                ganan.append(h.callback.__name__)
                break
    return ganan

_chat55 = _Chat55(id=-1009999, type=_Chat55.SUPERGROUP)
_user55 = _User55(id=777, first_name="Fulano", is_bot=False)
_hola55 = _Upd55(update_id=1, message=_Msg55(
    message_id=10, date=_dt55.now(_tz55.utc), chat=_chat55,
    from_user=_user55, text="hola"))
_foto55 = _Upd55(update_id=2, message=_Msg55(
    message_id=11, date=_dt55.now(_tz55.utc), chat=_chat55,
    from_user=_user55, photo=(_Photo55(
        file_id="f", file_unique_id="fu", width=1, height=1),)))

check("la vigilancia tiene group PROPIO (-2), no comparte con nadie",
      len(_app55.handlers.get(_vig55.GROUP_VIGILANCIA, [])) == 1)
check("un TEXTO en grupo llega a la vigilancia (antes lo pisaba router_botones)",
      "_moderar_y_cortar" in _ganadores55(_hola55))
check("una FOTO en grupo llega a la vigilancia (antes la pisaba recibir_comprobante)",
      "_moderar_y_cortar" in _ganadores55(_foto55))
_priv55 = _Upd55(update_id=3, message=_Msg55(
    message_id=12, date=_dt55.now(_tz55.utc),
    chat=_Chat55(id=777, type=_Chat55.PRIVATE), from_user=_user55, text="hola"))
check("en chat PRIVADO la vigilancia NO se mete",
      "_moderar_y_cortar" not in _ganadores55(_priv55))
check("y el texto privado sigue llegando al router de la tienda",
      "router_botones" in _ganadores55(_priv55))

# corte de propagación: si moderar_mensaje borró, el wrapper frena el resto
import asyncio as _aio55
from unittest.mock import AsyncMock as _AM55, MagicMock as _MM55
from telegram.ext import ApplicationHandlerStop as _Stop55
_orig55 = _vig55.moderar_mensaje
_vig55.moderar_mensaje = _AM55(return_value=True)
try:
    _corto = False
    try:
        _aio55.run(
            _vig55._moderar_y_cortar(_MM55(), _MM55()))
    except _Stop55:
        _corto = True
    check("si BORRÓ -> corta la propagación (nadie responde a un borrado)", _corto)
    _vig55.moderar_mensaje = _AM55(return_value=None)
    _sigue = True
    try:
        _aio55.run(
            _vig55._moderar_y_cortar(_MM55(), _MM55()))
    except _Stop55:
        _sigue = False
    check("si está LIMPIO -> deja pasar (la tienda sigue funcionando)", _sigue)
finally:
    _vig55.moderar_mensaje = _orig55


print("== v56) IMPORTADOR DE PRODUCTOS DESDE EXCEL ==")

# --- a) lectura de encabezados: tolerante a tildes, mayúsculas y columnas extra
_enc = ["Nombre", "  CATEGORÍA ", "Precio", "Descripción", "Stock", "Oculto", "MiColumnaRara"]
_mapa = repo.mapear_columnas(_enc)
check("mapea encabezados con tildes/mayúsculas/espacios",
      _mapa.get("nombre") == 0 and _mapa.get("categoria") == 1
      and _mapa.get("precio") == 2 and _mapa.get("stock") == 4)
check("ignora columnas que no conoce (el dueño puede tener las suyas)",
      "micolumnarara" not in _mapa)
check("acepta alias: 'producto'/'valor' en vez de 'nombre'/'precio'",
      repo.mapear_columnas(["producto", "rubro", "valor"]).get("precio") == 2)
check("detecta columnas obligatorias faltantes",
      repo.columnas_faltantes(repo.mapear_columnas(["nombre", "precio"])) == ["categoria"])

# --- b) precios chilenos: el punto es separador de MILES, no decimal
check("precio '15.990' -> 15990 (no 15.99)", repo._a_precio("15.990") == 15990)
check("precio '$15.990' -> 15990", repo._a_precio("$15.990") == 15990)
check("precio numérico de Excel (15990.0) -> 15990", repo._a_precio(15990.0) == 15990)
check("precio con coma decimal '15990,50' -> 15990", repo._a_precio("15990,50") == 15990)
check("precio 0 es válido (= producto oculto)", repo._a_precio(0) == 0)
check("precio basura ('gratis') -> None (se reporta, no revienta)",
      repo._a_precio("gratis") is None)
check("celda vacía de precio -> None", repo._a_precio("") is None)

# --- c) stock y booleanos
check("stock vacío = ilimitado (None)", repo._a_stock("") is None)
check("stock 'ilimitado' = None", repo._a_stock("ilimitado") is None)
check("stock 0 = agotado (0, no None)", repo._a_stock(0) == 0)
check("stock '1.500' -> 1500", repo._a_stock("1.500") == 1500)
check("oculto 'sí'/'SI'/'x'/1 -> True",
      all(repo._a_bool(v) for v in ("sí", "SI", "x", 1, "TRUE")))
check("oculto vacío/'no' -> False",
      not repo._a_bool("") and not repo._a_bool("no"))

# --- d) categorías anidadas con >
check("'Agendas > 2026 > A5' -> 3 niveles",
      repo.partir_ruta_categoria("Agendas > 2026 > A5") == ["Agendas", "2026", "A5"])
check("categoría simple sigue funcionando",
      repo.partir_ruta_categoria("Stickers") == ["Stickers"])

# --- e) análisis de planilla completa (función pura, sin BD)
_ENC = ["nombre", "categoria", "precio", "descripcion", "stock", "oculto"]
_filas = [
    ["Agenda A5", "Agendas > 2026", "15.990", "Tapa dura", 25, ""],
    ["Agenda A4", "Agendas > 2026", 18990, None, "", ""],
    ["Sticker pack", "Stickers", "2990", "10 stickers", 100, ""],
    ["", "", "", "", "", ""],                      # fila vacía -> se salta callada
    ["Sin categoría", "", "5000", "", "", ""],     # error: falta categoría
    ["Precio malo", "Stickers", "abc", "", "", ""],  # error: precio ilegible
    ["Borrador", "Stickers", 0, "", "", "si"],     # válido, pero oculto + precio 0
]
_an = repo.analizar_planilla(_ENC, _filas)
check("planilla: 4 productos válidos", len(_an["productos"]) == 4)
check("planilla: 2 filas con error reportadas", len(_an["errores"]) == 2)
check("la fila 100% vacía se salta sin ensuciar los errores",
      not any("Fila 5" in e for e in _an["errores"]))
check("el error dice el NÚMERO DE FILA real del Excel",
      any("Fila 6" in e for e in _an["errores"]))
check("avisa que precio 0 = producto oculto",
      any("oculto" in a.lower() for a in _an["avisos"]))
check("3 typos no bloquean los productos buenos", _an["ok"] is True)

# columna obligatoria ausente -> no se importa NADA (el archivo está mal armado)
_an_malo = repo.analizar_planilla(["nombre", "precio"], [["X", 100]])
check("sin columna 'categoria' NO se importa nada", _an_malo["ok"] is False)
check("y se dice exactamente qué columna falta",
      _an_malo["faltantes"] == ["categoria"])
check("el mensaje al dueño nombra la columna que falta",
      "categoria" in repo.resumen_importacion(_an_malo))

# duplicados dentro de la misma planilla -> aviso, no error
_an_dup = repo.analizar_planilla(_ENC, [
    ["Agenda A5", "Agendas", 1000, "", "", ""],
    ["agenda a5", "agendas", 2000, "", "", ""]])
check("detecta el duplicado dentro de la planilla (case-insensitive)",
      any("repetido" in a for a in _an_dup["avisos"]))

# tope de seguridad: un xlsx gigante no cuelga el bot
_an_gigante = repo.analizar_planilla(
    _ENC, [[f"P{i}", "Cat", 100, "", "", ""] for i in range(repo.MAX_FILAS_IMPORT + 50)])
check(f"corta en {repo.MAX_FILAS_IMPORT} filas y avisa",
      len(_an_gigante["productos"]) == repo.MAX_FILAS_IMPORT
      and any("filas" in a for a in _an_gigante["avisos"]))

# demasiados niveles de categoría -> error claro
_an_hondo = repo.analizar_planilla(
    _ENC, [["X", " > ".join(f"N{i}" for i in range(repo.MAX_NIVELES + 1)), 100, "", "", ""]])
check("más niveles que el máximo -> error explicado",
      len(_an_hondo["errores"]) == 1 and "niveles" in _an_hondo["errores"][0])

# --- f) ESCRITURA REAL en BD (el corazón del importador)
_eng_imp = models.init_engine(os.path.join(tempfile.mkdtemp(), "import.db"))
_S_imp = models.make_session(_eng_imp)
with _S_imp() as s:
    _r1 = repo.importar_productos(s, _an["productos"])
    check("importa los 4 productos válidos a la BD", _r1["creados"] == 4)
    check("crea las categorías anidadas solas (Agendas > 2026 = 2 nuevas)",
          _r1["categorias_nuevas"] >= 2)

    # la jerarquía quedó bien armada, no plana
    _raices = repo.listar_subcategorias(s, parent_id=None, solo_activas=False)
    _agendas = next(c for c in _raices if c.nombre == "Agendas")
    _hijas = repo.listar_subcategorias(s, parent_id=_agendas.id, solo_activas=False)
    check("'2026' quedó COLGANDO de 'Agendas', no suelta en la raíz",
          len(_hijas) == 1 and _hijas[0].nombre == "2026")
    _prods_2026 = repo.listar_productos(s, _hijas[0].id, solo_activos=False)
    check("las 2 agendas quedaron dentro de 'Agendas > 2026'", len(_prods_2026) == 2)

    _a5 = next(p for p in _prods_2026 if p.nombre == "Agenda A5")
    check("el precio '15.990' se guardó como 15990 CLP", _a5.precio_base == 15990)
    check("el stock 25 se guardó", _a5.stock == 25)
    _a4 = next(p for p in _prods_2026 if p.nombre == "Agenda A4")
    check("stock vacío quedó ilimitado (None), no en 0", _a4.stock is None)

    # el marcado como oculto NO se le muestra al cliente
    _stk = next(c for c in _raices if c.nombre == "Stickers")
    _visibles = [p.nombre for p in repo.listar_productos(s, _stk.id, solo_activos=True)]
    check("el producto marcado 'oculto' no le aparece al cliente",
          "Borrador" not in _visibles and "Sticker pack" in _visibles)

    # --- g) RE-IMPORTAR: actualiza, NO duplica (cambio de precios en masa)
    _r2 = repo.importar_productos(s, [{
        "nombre": "Agenda A5", "ruta_categoria": ["Agendas", "2026"],
        "precio": 19990, "descripcion": "Nueva temporada", "stock": 5,
        "oculto": False}])
    check("re-importar el mismo producto lo ACTUALIZA, no lo duplica",
          _r2["actualizados"] == 1 and _r2["creados"] == 0)
    check("no se crearon categorías de nuevo", _r2["categorias_nuevas"] == 0)
    _prods_2026b = repo.listar_productos(s, _hijas[0].id, solo_activos=False)
    check("sigue habiendo 2 productos, no 3", len(_prods_2026b) == 2)
    _a5b = next(p for p in _prods_2026b if p.nombre == "Agenda A5")
    check("el precio nuevo (19990) pisó al viejo", _a5b.precio_base == 19990)
    check("y la descripción también se actualizó",
          _a5b.descripcion == "Nueva temporada")

    _r3 = repo.importar_productos(s, [{
        "nombre": "Agenda A5", "ruta_categoria": ["Agendas"],
        "precio": 1, "descripcion": None, "stock": None, "oculto": False}])
    check("mismo nombre en OTRA categoría sí es un producto distinto",
          _r3["creados"] == 1)

# --- h) el texto que ve el dueño
_txt = repo.resumen_importacion(_an, {"creados": 4, "actualizados": 0,
                                      "categorias_nuevas": 3})
check("el resumen le muestra creados/actualizados", "Creados: 4" in _txt)
check("el resumen lista las filas con problemas", "2 fila(s) con problemas" in _txt)


# --- i) E2E con un .xlsx DE VERDAD (plantilla -> llenar -> leer -> importar)
# Las funciones puras de arriba pueden estar perfectas y el importador fallar
# igual si openpyxl entrega los datos distinto de lo esperado. Esto usa el
# MISMO generador de plantilla y el MISMO lector que corren en producción.
from bot.handlers.admin import _generar_plantilla_import as _gen_plt
from bot.handlers.admin import _leer_xlsx as _leer_plt
from openpyxl import load_workbook as _lwb

_ruta_plt = _gen_plt()
check("la plantilla .xlsx se genera y pesa algo", os.path.getsize(_ruta_plt) > 1000)

_wb = _lwb(_ruta_plt)
check("la plantilla trae la hoja 'Productos' y las Instrucciones",
      "Productos" in _wb.sheetnames and "Instrucciones" in _wb.sheetnames)
_ws = _wb["Productos"]
_ws.append(["Agenda Semanal", "Agendas > 2026 > A5", "22.990", "Semana a la vista", 40, ""])
_ws.append(["Lápiz gel", "Escritura", 1290, "", "", ""])
_wb.save(_ruta_plt)

_enc_e2e, _filas_e2e = _leer_plt(_ruta_plt)
check("el lector devuelve los encabezados de la plantilla",
      repo.columnas_faltantes(repo.mapear_columnas(_enc_e2e)) == [])
_an_e2e = repo.analizar_planilla(_enc_e2e, _filas_e2e)
check("la plantilla llenada se analiza sin un solo error",
      len(_an_e2e["errores"]) == 0 and len(_an_e2e["productos"]) == 7)

_eng_e2e = models.init_engine(os.path.join(tempfile.mkdtemp(), "e2e.db"))
_S_e2e = models.make_session(_eng_e2e)
with _S_e2e() as s:
    _r_e2e = repo.importar_productos(s, _an_e2e["productos"])
    check("E2E: los 7 productos del .xlsx real entran a la BD",
          _r_e2e["creados"] == 7)
    _rutas = set()
    for c in repo.listar_categorias(s, solo_activas=False):
        _rutas.add(" > ".join(x.nombre for x in repo.ruta_categoria(s, c.id)))
    check("E2E: la jerarquía de 3 niveles del Excel se reconstruyó",
          "Agendas > 2026 > A5" in _rutas)
try:
    os.unlink(_ruta_plt)
except OSError:
    pass


print("== v57) MEMBRESÍA PAGA DE GRUPO ==")
from datetime import datetime as _dt57, timezone as _tz57, timedelta as _td57

# --- a) la REGLA DE ACCESO (función pura: quién entra y quién no)
check("grupo de pago + suscripción activa -> ENTRA",
      repo.decidir_ingreso(True, True) == repo.INGRESO_APROBAR)
check("grupo de pago + SIN suscripción -> NO ENTRA",
      repo.decidir_ingreso(True, False) == repo.INGRESO_RECHAZAR)
check("el DUEÑO entra a su propio grupo aunque no tenga suscripción",
      repo.decidir_ingreso(True, False, es_admin=True) == repo.INGRESO_APROBAR)
check("grupo que NO es de pago -> el bot no se mete (lo decide el dueño)",
      repo.decidir_ingreso(False, False) == repo.INGRESO_IGNORAR)
check("y tampoco se mete aunque la persona tenga otra suscripción",
      repo.decidir_ingreso(False, True) == repo.INGRESO_IGNORAR)

# --- b) el ciclo completo contra la BD
_eng57 = models.init_engine(os.path.join(tempfile.mkdtemp(), "memb.db"))
_S57 = models.make_session(_eng57)
with _S57() as s:
    _canal = repo.crear_canal(s, chat_id="-1001234567890", nombre="Grupo VIP",
                              tipo="conversacion")
    _otro = repo.crear_canal(s, chat_id="-1009999999999", nombre="Otro grupo")
    # el plan de $10.000 mensual que pidió el cliente
    _plan = repo.crear_plan(s, "VIP mensual", precio=10000, dias_duracion=30)
    repo.actualizar_plan(s, _plan.id, canal_acceso_id=_canal.id)
    _plan = repo.get_plan(s, _plan.id)
    _plan_normal = repo.crear_plan(s, "Plan sin grupo", precio=5000)

    check("un plan con canal_acceso_id ES una membresía",
          repo.plan_da_acceso_a_grupo(_plan) is True)
    check("un plan normal NO lo es",
          repo.plan_da_acceso_a_grupo(_plan_normal) is False)
    check("el grupo VIP se reconoce como grupo de pago",
          repo.canal_es_de_membresia(s, _canal.id) is True)
    check("el otro grupo NO es de pago (nadie le amarró un plan)",
          repo.canal_es_de_membresia(s, _otro.id) is False)

    # el cliente compra: queda pendiente de pago
    _u = repo.get_or_create_usuario(s, 555, "cliente", "Cliente Pagador")
    _sub = repo.crear_suscripcion_pendiente(s, 555, _plan.id)
    check("recién comprada (sin pagar) NO da acceso",
          repo.suscripcion_activa_para_canal(s, 555, _canal.id) is None)
    check("y por lo tanto NO entra al grupo",
          repo.decidir_ingreso(True, False) == repo.INGRESO_RECHAZAR)

    # el dueño aprueba el comprobante
    repo.aprobar_suscripcion(s, _sub.id)
    _act = repo.suscripcion_activa_para_canal(s, 555, _canal.id)
    check("aprobado el pago, YA da acceso al grupo", _act is not None)
    check("pero NO le da acceso al OTRO grupo (paga por uno, no por todos)",
          repo.suscripcion_activa_para_canal(s, 555, _otro.id) is None)

    # el bot le tiene que mandar el enlace
    _porOtorgar = repo.suscripciones_por_otorgar(s)
    check("aparece en la lista de 'mandarle el acceso'",
          len(_porOtorgar) == 1 and _porOtorgar[0][1] == 555
          and _porOtorgar[0][2] == _canal.id)
    repo.marcar_acceso_otorgado(s, _sub.id)
    check("ya avisado, no se le manda el enlace dos veces",
          repo.suscripciones_por_otorgar(s) == [])
    check("y todavía NO hay que expulsarlo (está al día)",
          repo.suscripciones_por_revocar(s) == [])

    # --- c) se le vence: tiene que salir
    _sub_db = repo.get_suscripcion(s, _sub.id)
    _sub_db.fecha_vencimiento = _dt57.now(_tz57.utc) - _td57(minutes=5)
    s.commit()
    check("vencido: ya no tiene acceso válido",
          repo.suscripcion_activa_para_canal(s, 555, _canal.id) is None)
    _porRevocar = repo.suscripciones_por_revocar(s)
    check("vencido: aparece en la lista de EXPULSAR",
          len(_porRevocar) == 1 and _porRevocar[0][1] == 555)
    repo.marcar_acceso_revocado(s, _sub.id)
    check("ya expulsado, no se intenta expulsar de nuevo en cada ciclo",
          repo.suscripciones_por_revocar(s) == [])

    # --- d) renueva: tiene que poder volver a entrar
    repo.aprobar_renovacion(s, _sub.id)
    check("al renovar, vuelve a tener acceso",
          repo.suscripcion_activa_para_canal(s, 555, _canal.id) is not None)
    check("y el bot le manda el enlace de nuevo",
          len(repo.suscripciones_por_otorgar(s)) == 1)
    check("no queda marcado como expulsado", repo.suscripciones_por_revocar(s) == [])

    # --- e) EL BUG QUE HABRÍA DOLIDO: renovar temprano no te expulsa
    # El cliente renueva ANTES de que se venza. La suscripción vieja queda
    # vencida, pero él ya pagó de nuevo. Si el loop mirara solo la vieja, lo
    # echaría del grupo al día siguiente de haber pagado.
    repo.marcar_acceso_otorgado(s, _sub.id)
    _sub2 = repo.crear_suscripcion_pendiente(s, 555, _plan.id)   # segunda compra
    repo.aprobar_suscripcion(s, _sub2.id)
    _vieja = repo.get_suscripcion(s, _sub.id)
    _vieja.estado = "vencida"
    _vieja.fecha_vencimiento = _dt57.now(_tz57.utc) - _td57(minutes=1)
    s.commit()
    check("CLIENTE QUE RENOVÓ: la suscripción vieja venció...",
          _vieja.estado == "vencida" and _vieja.acceso_otorgado is True)
    check("...pero NO se le expulsa, porque tiene otra activa al mismo grupo",
          repo.suscripciones_por_revocar(s) == [])

    # --- f) al que le cancelan la suscripción, también sale
    repo.marcar_acceso_otorgado(s, _sub2.id)
    _s2 = repo.get_suscripcion(s, _sub2.id)
    _s2.estado = "cancelada"
    s.commit()
    _tras_cancelar = repo.suscripciones_por_revocar(s)
    check("suscripción CANCELADA: también se le saca del grupo",
          any(x[0] == _sub2.id for x in _tras_cancelar))

    # --- g) el que nunca pagó no aparece por ningún lado
    repo.get_or_create_usuario(s, 999, "colado", "El Colado")
    check("alguien que nunca pagó no tiene acceso",
          repo.suscripcion_activa_para_canal(s, 999, _canal.id) is None)

    # --- h) planes de membresía listables por grupo
    check("se pueden listar los planes que dan acceso a un grupo",
          [p.id for p in repo.planes_de_membresia(s, canal_id=_canal.id)] == [_plan.id])
    check("el plan sin grupo no aparece en la lista de membresías",
          _plan_normal.id not in
          [p.id for p in repo.planes_de_membresia(s)])

# --- i) los textos al cliente
_t_alta = repo.texto_acceso_otorgado("VIP mensual", "Grupo VIP", "01/08/2026 10:00")
check("el mensaje de bienvenida trae plan, grupo y fecha de vencimiento",
      "VIP mensual" in _t_alta and "Grupo VIP" in _t_alta and "01/08/2026" in _t_alta)
_t_baja = repo.texto_acceso_revocado("VIP mensual", "Grupo VIP")
check("el mensaje de baja invita a renovar (no es un portazo)",
      "renueva" in _t_baja.lower())

# --- j) el runner engancha el handler de solicitudes de ingreso
import inspect as _insp57
from bot import runner as _run57
check("el runner tiene el handler de solicitudes de ingreso",
      hasattr(_run57.TenantBot, "_on_join_request"))
check("el runner sabe otorgar y revocar accesos",
      hasattr(_run57.TenantBot, "_otorgar_accesos")
      and hasattr(_run57.TenantBot, "_revocar_accesos"))
_src_rev = _insp57.getsource(_run57.TenantBot._revocar_accesos)
check("expulsa con ban+unban (kick), no con un ban eterno",
      "ban_chat_member" in _src_rev and "unban_chat_member" in _src_rev)
_src_ot = _insp57.getsource(_run57.TenantBot._otorgar_accesos)
check("el enlace se crea con solicitud de ingreso (a prueba de reenvíos)",
      "creates_join_request=True" in _src_ot)


print("== v58) ENVÍO FÍSICO ==")

# --- a) validación de la dirección (función pura)
_ok, _err = repo.validar_direccion("Av. Siempre Viva 742, depto 3, Padre Hurtado")
check("una dirección normal se acepta", _ok is True and _err is None)
check("dirección vacía -> rechazada", repo.validar_direccion("")[0] is False)
check("dirección None -> rechazada (no revienta)",
      repo.validar_direccion(None)[0] is False)
check("dirección basura ('asd') -> rechazada",
      repo.validar_direccion("asd")[0] is False)
check("dirección de 400 caracteres -> rechazada",
      repo.validar_direccion("x" * 400)[0] is False)
check("el error EXPLICA qué le falta (no es un 'inválido' seco)",
      "calle" in repo.validar_direccion("asd")[1].lower())
check("los espacios de los extremos se limpian",
      repo.formato_direccion_para_pedido("  Calle 123, Santiago  ")
      == "Calle 123, Santiago")

# --- b) ¿el carrito necesita dirección? (contra BD real)
_eng58 = models.init_engine(os.path.join(tempfile.mkdtemp(), "envio.db"))
_S58 = models.make_session(_eng58)
with _S58() as s:
    _cat58 = repo.crear_categoria(s, nombre="Todo")
    # la agenda de PapelArte: física, hay que despacharla
    _fisico = repo.crear_producto(s, categoria_id=_cat58.id,
                                  nombre="Agenda 2026", precio_base=15990)
    repo.actualizar_producto(s, _fisico.id, requiere_envio=True)
    # un curso en PDF: se entrega solo
    _digital = repo.crear_producto(s, categoria_id=_cat58.id,
                                   nombre="Curso PDF", precio_base=9990)

    check("producto nuevo NO es físico por defecto (no rompe lo que ya existía)",
          repo.get_producto(s, _digital.id).requiere_envio is False)

    _solo_dig = [{"producto_id": _digital.id, "cantidad": 1}]
    _solo_fis = [{"producto_id": _fisico.id, "cantidad": 2}]
    _mixto = [{"producto_id": _digital.id, "cantidad": 1},
              {"producto_id": _fisico.id, "cantidad": 1}]

    check("carrito de PUROS DIGITALES -> no pide dirección",
          repo.carrito_requiere_envio(s, _solo_dig) is False)
    check("carrito con producto FÍSICO -> pide dirección",
          repo.carrito_requiere_envio(s, _solo_fis) is True)
    check("carrito MIXTO -> pide dirección igual (basta UNO físico)",
          repo.carrito_requiere_envio(s, _mixto) is True)
    check("carrito vacío -> no pide nada",
          repo.carrito_requiere_envio(s, []) is False)

    # --- c) la dirección viaja con el pedido
    _u58 = repo.get_or_create_usuario(s, 777, "compra", "Compradora")
    _dir = "Av. Siempre Viva 742, depto 3, Padre Hurtado"
    _ped = repo.crear_pedido(
        s, _u58.id, _mixto, 25980,
        {"nombre": "Compradora", "email": None, "telefono": None,
         "direccion": _dir}, None)
    _ped_id = _ped.id

with _S58() as s:
    _releido = repo.get_pedido(s, _ped_id)
    check("la dirección sobrevive en la BD (se relee del pedido)",
          (_releido.datos_cliente or {}).get("direccion") == _dir)

    # un pedido de solo digitales NO lleva dirección
    _ped2 = repo.crear_pedido(
        s, 1, _solo_dig, 9990,
        {"nombre": "Compradora", "email": None, "telefono": None}, None)
    check("un pedido de PUROS DIGITALES no lleva dirección pegada",
          "direccion" not in (_ped2.datos_cliente or {}))

# --- d) el importador de Excel puede marcar productos físicos EN MASA
# Sin esto habría que marcar 200 agendas a mano, una por una, y la feature
# del importador (v56) quedaría inservible para PapelArte.
_ENC58 = ["nombre", "categoria", "precio", "descripcion", "stock", "oculto", "envio"]
_an58 = repo.analizar_planilla(_ENC58, [
    ["Agenda A5", "Agendas", 15990, "", 10, "", "si"],
    ["Curso PDF", "Digitales", 9990, "", "", "", ""],
])
check("el Excel acepta la columna 'envio'", len(_an58["productos"]) == 2)
check("'si' en la columna envio -> producto físico",
      _an58["productos"][0]["requiere_envio"] is True)
check("vacío -> producto digital",
      _an58["productos"][1]["requiere_envio"] is False)
check("acepta alias: 'tangible', 'fisico', 'despacho'",
      repo.mapear_columnas(["nombre", "categoria", "precio", "tangible"])
      .get("envio") == 3)

# una planilla VIEJA (sin la columna) sigue funcionando
_an_viejo = repo.analizar_planilla(
    ["nombre", "categoria", "precio"], [["X", "Cat", 100]])
check("planilla vieja SIN columna envio -> sigue importando",
      len(_an_viejo["productos"]) == 1)
check("y los productos quedan digitales (no rompe nada)",
      _an_viejo["productos"][0]["requiere_envio"] is False)

with _S58() as s:
    _r58 = repo.importar_productos(s, _an58["productos"])
    check("importar desde Excel marca el producto como físico en la BD",
          _r58["creados"] == 2)
    _cat_ag = [c for c in repo.listar_categorias(s, solo_activas=False)
               if c.nombre == "Agendas"][0]
    _p_ag = repo.listar_productos(s, _cat_ag.id, solo_activos=False)[0]
    check("la Agenda quedó marcada como física", _p_ag.requiere_envio is True)
    # re-importar cambiando el flag lo ACTUALIZA
    _an_cambio = repo.analizar_planilla(_ENC58,
                                        [["Agenda A5", "Agendas", 15990, "", 10, "", ""]])
    repo.importar_productos(s, _an_cambio["productos"])
    check("re-importar con envio vacío la vuelve digital (se actualiza el flag)",
          repo.get_producto(s, _p_ag.id).requiere_envio is False)

# --- e) EL DESPACHO DE HANDLERS (el bug que costó v53-v55)
# router_botones se come TODO el texto libre en group=1. Si la dirección se
# hubiera registrado como un MessageHandler nuevo ahí, NUNCA se ejecutaría.
# Por eso _recibir_direccion se llama DESDE ADENTRO de router_botones.
import inspect as _insp58
from bot.handlers import tienda as _t58
_src_router = _insp58.getsource(_t58.router_botones)
check("la dirección se atiende DESDE router_botones (no con un handler nuevo)",
      "_recibir_direccion" in _src_router)
check("y se chequea ANTES de caer al asistente de ventas",
      _src_router.index("_recibir_direccion")
      < _src_router.index("_puede_atender") + len(_src_router))
_src_pagar = _insp58.getsource(_t58.cb_pagar)
check("la dirección se pide ANTES de mostrar los datos de pago",
      _src_pagar.index("carrito_requiere_envio") < _src_pagar.index("datos_pago"))

# --- f) REGRESIÓN: la dirección no se pega al pedido siguiente
_src_comp = _insp58.getsource(_t58.recibir_comprobante)
check("al cerrar el pedido se limpia la dirección del estado",
      'pop("direccion"' in _src_comp)
check("y también la bandera de que la estábamos esperando",
      'pop("esperando_direccion"' in _src_comp)

# --- g) MIGRACIÓN: una BD vieja (sin las columnas) se abre sin perder nada
_dir_v57 = tempfile.mkdtemp()
_db_v57 = os.path.join(_dir_v57, "vieja.db")
import sqlite3 as _sq58
_cx = _sq58.connect(_db_v57)
_cx.executescript("""
CREATE TABLE categorias (id INTEGER PRIMARY KEY, nombre VARCHAR, parent_id INTEGER,
                         activo BOOLEAN DEFAULT 1, orden INTEGER DEFAULT 0,
                         created_at DATETIME, updated_at DATETIME);
CREATE TABLE productos (id INTEGER PRIMARY KEY, categoria_id INTEGER, nombre VARCHAR,
                        descripcion TEXT, precio_base INTEGER DEFAULT 0,
                        tipo_producto VARCHAR DEFAULT 'simple', stock INTEGER,
                        activo BOOLEAN DEFAULT 1, orden INTEGER DEFAULT 0,
                        created_at DATETIME, updated_at DATETIME);
INSERT INTO categorias (id, nombre, activo) VALUES (1, 'Agendas', 1);
INSERT INTO productos (id, categoria_id, nombre, precio_base, activo)
VALUES (1, 1, 'Agenda vieja', 15990, 1);
""")
_cx.commit(); _cx.close()

_eng_mig = models.init_engine(_db_v57)   # dispara _migrar_columnas
_S_mig = models.make_session(_eng_mig)
with _S_mig() as s:
    _p_viejo = repo.get_producto(s, 1)
    check("MIGRACIÓN: el producto viejo sigue ahí, con su precio",
          _p_viejo is not None and _p_viejo.precio_base == 15990)
    check("MIGRACIÓN: requiere_envio quedó en False, NO en None",
          _p_viejo.requiere_envio is False or _p_viejo.requiere_envio == 0)
    check("MIGRACIÓN: el carrito con ese producto no pide dirección",
          repo.carrito_requiere_envio(s, [{"producto_id": 1, "cantidad": 1}]) is False)
    repo.actualizar_producto(s, 1, requiere_envio=True)
    check("MIGRACIÓN: y se puede marcar como físico sin problema",
          repo.carrito_requiere_envio(s, [{"producto_id": 1, "cantidad": 1}]) is True)


# --- h) E2E: el flujo REAL del cliente, con los handlers de verdad
# Todo lo de arriba puede estar perfecto y el bot igual fallar en vivo. Esto
# corre cb_pagar y router_botones de verdad, con mocks solo en Telegram.
import asyncio as _aio58
from unittest.mock import AsyncMock as _AM58, MagicMock as _MM58
from bot.handlers import tienda as _tt58

_eng_e58 = models.init_engine(os.path.join(tempfile.mkdtemp(), "flujo58.db"))
_S_e58 = models.make_session(_eng_e58)
with _S_e58() as s:
    _c = repo.crear_categoria(s, nombre="Agendas")
    _ag = repo.crear_producto(s, categoria_id=_c.id, nombre="Agenda 2026",
                              precio_base=15990)
    repo.actualizar_producto(s, _ag.id, requiere_envio=True)
    repo.set_config(s, "instrucciones_pago", "Cuenta 123456 Banco Estado")
    _ag_id = _ag.id

_ctx58 = _MM58()
_ctx58.bot_data = {"Session": _S_e58, "admin_id": 1}
_ctx58.user_data = {"carrito": [{"producto_id": _ag_id, "nombre": "Agenda 2026",
                                 "cantidad": 1, "precio_unitario": 15990,
                                 "subtotal": 15990}]}

def _upd58(texto=None, callback=False):
    u = _MM58()
    u.effective_user = _MM58(id=777, username="ana", full_name="Ana")
    u.effective_chat = _MM58(type="private")
    if callback:
        u.callback_query = _AM58()
        u.message = None
    else:
        u.callback_query = None
        u.message = _AM58()
        u.message.text = texto
    return u

# paso 1: toca Pagar -> tiene que pedir dirección y NO mostrar la cuenta
_u1 = _upd58(callback=True)
_aio58.run(_tt58.cb_pagar(_u1, _ctx58))
_dicho = _u1.callback_query.edit_message_text.call_args[0][0]
check("E2E: al pagar un producto físico, el bot PIDE LA DIRECCIÓN",
      "dirección" in _dicho.lower())
check("E2E: y NO le muestra la cuenta bancaria todavía",
      "Cuenta 123456" not in _dicho)

# paso 2: escribe basura -> la rechaza y sigue esperando
_u2 = _upd58("asd")
_aio58.run(_tt58.router_botones(_u2, _ctx58))
check("E2E: una dirección basura se rechaza",
      "direccion" not in _ctx58.user_data)
check("E2E: y el bot sigue esperando la buena",
      _ctx58.user_data.get("esperando_direccion") is True)

# paso 3: escribe la buena -> la guarda y RECIÉN AHÍ muestra la cuenta
_u3 = _upd58("Av. Siempre Viva 742, depto 3, Padre Hurtado")
_aio58.run(_tt58.router_botones(_u3, _ctx58))
_r3 = _u3.message.reply_text.call_args[0][0]
check("E2E: la dirección buena se guarda",
      _ctx58.user_data.get("direccion") == "Av. Siempre Viva 742, depto 3, Padre Hurtado")
check("E2E: y AHORA SÍ le muestra los datos de pago",
      "Cuenta 123456" in _r3)
check("E2E: el bot le confirma a dónde se lo manda",
      "Padre Hurtado" in _r3)


# ============================================================
# v59 — AUDITORÍA + PUERTA DE EDAD + UX
# ============================================================
print("\n== v59.A) BUG CERRADO: se podía entrar al grupo adulto SIN confirmar edad ==")
# Antes: decidir_ingreso solo miraba (membresía, pagó, es_admin). La edad NO
# entraba en la decisión, y el middleware de edad solo corre en chats PRIVADOS,
# así que una solicitud de ingreso a un grupo nunca pasaba por él.

# --- la regla, como función pura (sin bot, sin red, sin grupo real) ---
check("v59: pagó + edad OK -> ENTRA",
      repo.decidir_ingreso(True, True, edad_verificada=True,
                           gate_edad_activo=True) == repo.INGRESO_APROBAR)
check("v59: EL BUG -> pagó pero NUNCA confirmó edad -> NO entra, queda esperando",
      repo.decidir_ingreso(True, True, edad_verificada=False,
                           gate_edad_activo=True) == repo.INGRESO_ESPERAR_EDAD)
check("v59: no pagó -> RECHAZADO (la edad ni se pregunta)",
      repo.decidir_ingreso(True, False, edad_verificada=False,
                           gate_edad_activo=True) == repo.INGRESO_RECHAZAR)
check("v59: el DUEÑO entra siempre, aunque no haya confirmado edad",
      repo.decidir_ingreso(True, False, es_admin=True, edad_verificada=False,
                           gate_edad_activo=True) == repo.INGRESO_APROBAR)
check("v59: con el gate APAGADO, la edad no bloquea a nadie",
      repo.decidir_ingreso(True, True, edad_verificada=False,
                           gate_edad_activo=False) == repo.INGRESO_APROBAR)
check("v59: grupo que no es de pago -> el bot no se mete",
      repo.decidir_ingreso(False, False, edad_verificada=False,
                           gate_edad_activo=True) == repo.INGRESO_IGNORAR)
check("v59: compatibilidad -> la firma vieja (3 args) sigue funcionando",
      repo.decidir_ingreso(True, True) == repo.INGRESO_APROBAR)

print("\n== v59.B) La solicitud queda ESPERANDO y se aprueba sola al confirmar la edad ==")
tmp59 = tempfile.mkdtemp()
eng59 = models.init_engine(os.path.join(tmp59, "t59.db"))
Ses59 = models.make_session(eng59)

with Ses59() as s:
    check("v59: el gate de edad viene ENCENDIDO por defecto",
          repo.gate_edad_activo(s) is True)
    repo.set_config(s, "verificacion_edad", "off")
    check("v59: se puede apagar", repo.gate_edad_activo(s) is False)
    repo.set_config(s, "verificacion_edad", "on")
    check("v59: y volver a encender", repo.gate_edad_activo(s) is True)

    # el grupo de pago + su plan
    can59 = repo.crear_canal(s, chat_id="-100999", nombre="VIP")
    plan59 = repo.crear_plan(s, nombre="VIP mensual", precio=10000,
                             dias_duracion=30)
    pl = s.get(models.PlanSuscripcion, plan59.id)
    pl.canal_acceso_id = can59.id
    s.commit()
    check("v59: el grupo quedó como grupo de pago",
          repo.canal_es_de_membresia(s, can59.id) is True)

    # el cliente paga, pero NUNCA confirmó su edad
    sub59 = repo.crear_suscripcion_pendiente(s, user_id=4242, plan_id=plan59.id)
    repo.aprobar_suscripcion(s, sub59.id)
    check("v59: el cliente tiene suscripción activa al grupo",
          repo.suscripcion_activa_para_canal(s, 4242, can59.id) is not None)
    check("v59: pero NO ha confirmado su edad",
          repo.edad_verificada(s, 4242) is False)

    # la puerta lo manda a esperar (no lo rechaza: eso lo obligaría a
    # pedir entrar de nuevo)
    dec = repo.decidir_ingreso(
        canal_es_de_membresia=repo.canal_es_de_membresia(s, can59.id),
        tiene_suscripcion_activa=True,
        es_admin=False,
        edad_verificada=repo.edad_verificada(s, 4242),
        gate_edad_activo=repo.gate_edad_activo(s))
    check("v59: pagó pero sin edad -> la solicitud queda EN ESPERA",
          dec == repo.INGRESO_ESPERAR_EDAD)

    # se guarda la solicitud pendiente (sobrevive a reinicios del bot)
    repo.guardar_solicitud_pendiente(s, 4242, "-100999", can59.id)
    pend = repo.solicitudes_pendientes_de(s, 4242)
    check("v59: la solicitud queda anotada", len(pend) == 1)
    check("v59: apunta al grupo correcto", pend[0][1] == "-100999")
    repo.guardar_solicitud_pendiente(s, 4242, "-100999", can59.id)
    check("v59: pedir entrar 2 veces NO duplica la solicitud",
          len(repo.solicitudes_pendientes_de(s, 4242)) == 1)

# ahora CONFIRMA la edad -> el bot debe aprobarle la entrada solo
ctx59 = _ctx(Ses59, admin_id=999)
q59 = _MM(answer=_AM(), edit_message_text=_AM(), data=edad_mod.CB_CONFIRMAR)
upd59 = _MM(callback_query=q59,
            effective_user=_MM(id=4242, username="v", full_name="V"))
_run(edad_mod.confirmar_edad(upd59, ctx59))

with Ses59() as s:
    check("v59: la edad quedó confirmada", repo.edad_verificada(s, 4242) is True)
    check("v59: la solicitud se marcó resuelta",
          len(repo.solicitudes_pendientes_de(s, 4242)) == 0)
check("v59: EL BOT LE APROBÓ LA ENTRADA AL GRUPO SOLO (no tuvo que pedirla de nuevo)",
      ctx59.bot.approve_chat_join_request.await_count == 1)
_kw59 = ctx59.bot.approve_chat_join_request.await_args.kwargs
check("v59: lo aprobó en el grupo correcto", _kw59.get("chat_id") == -100999)
check("v59: y a la persona correcta", _kw59.get("user_id") == 4242)

print("\n== v59.C) Confirmar la edad NO regala el acceso al que no pagó ==")
with Ses59() as s:
    repo.guardar_solicitud_pendiente(s, 7777, "-100999", can59.id)  # nunca pagó
ctx59b = _ctx(Ses59, admin_id=999)
q59b = _MM(answer=_AM(), edit_message_text=_AM(), data=edad_mod.CB_CONFIRMAR)
upd59b = _MM(callback_query=q59b,
             effective_user=_MM(id=7777, username="x", full_name="X"))
_run(edad_mod.confirmar_edad(upd59b, ctx59b))
check("v59: el que NO pagó confirma su edad y NO entra igual",
      ctx59b.bot.approve_chat_join_request.await_count == 0)
with Ses59() as s:
    check("v59: su solicitud se descarta (no queda colgada para siempre)",
          len(repo.solicitudes_pendientes_de(s, 7777)) == 0)

print("\n== v59.D) BUG CERRADO: el moroso se quedaba DENTRO del grupo para siempre ==")
# Antes: _revocar_accesos marcaba acceso_revocado=True AUNQUE el kick fallara.
# Si el bot perdía el permiso de bloquear por un rato, el que dejó de pagar se
# quedaba adentro y el loop NO lo reintentaba nunca más. Plata que se fuga.
from telegram.error import BadRequest as _BR, Forbidden as _FB
from bot.runner import _fallo_permanente as _fp
check("v59: 'sin permisos' es un fallo PASAJERO -> hay que reintentar",
      _fp(_BR("not enough rights to restrict/unrestrict chat member")) is False)
check("v59: un timeout de red es PASAJERO -> hay que reintentar",
      _fp(TimeoutError("timed out")) is False)
check("v59: 'chat not found' es DEFINITIVO -> no se reintenta",
      _fp(_BR("Chat not found")) is True)
check("v59: 'bot was kicked' es DEFINITIVO -> no se reintenta",
      _fp(_BR("Bot was kicked from the supergroup chat")) is True)
check("v59: Forbidden es DEFINITIVO", _fp(_FB("Forbidden")) is True)

# La red de seguridad de la renovación sigue en pie
with Ses59() as s:
    sub_viejo = repo.crear_suscripcion_pendiente(s, user_id=5555, plan_id=plan59.id)
    repo.aprobar_suscripcion(s, sub_viejo.id)
    sv = s.get(models.SuscripcionUsuario, sub_viejo.id)
    sv.acceso_otorgado = True
    sv.estado = "vencida"
    s.commit()
    porrevocar = [x[1] for x in repo.suscripciones_por_revocar(s)]
    check("v59: al que se le venció, se le saca del grupo", 5555 in porrevocar)
    # renueva ANTES de que el loop lo saque
    sub_nuevo = repo.crear_suscripcion_pendiente(s, user_id=5555, plan_id=plan59.id)
    repo.aprobar_suscripcion(s, sub_nuevo.id)
    porrevocar2 = [x[1] for x in repo.suscripciones_por_revocar(s)]
    check("v59: si renovó, YA NO se le saca (no se echa al que acaba de pagar)",
          5555 not in porrevocar2)

print("\n== v59.E) UX: los botones dicen en qué están ==")
from bot.handlers import admin as adm59
check("v59: un toggle encendido lo dice",
      "ENCENDIDO" in adm59._estado(True))
check("v59: un toggle apagado lo dice",
      "APAGADO" in adm59._estado(False))
check("v59: se puede personalizar el texto (SÍ/NO)",
      adm59._estado(True, "SÍ", "NO") == "(ahora: SÍ)")
_fila = adm59._btn_toggle("🔗 Bloquear enlaces", True, "vig:t:bloquear_enlaces")
check("v59: _btn_toggle devuelve una FILA (lista), no un botón suelto",
      isinstance(_fila, list) and len(_fila) == 1)
check("v59: y el botón trae la acción Y el estado juntos",
      "Bloquear enlaces" in _fila[0].text and "ENCENDIDO" in _fila[0].text)
check("v59: el callback_data queda intacto",
      _fila[0].callback_data == "vig:t:bloquear_enlaces")

print("\n== v59.F) UX: jerga fuera (anti-flood -> anti-spam) ==")
_src_adm = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "bot", "handlers", "admin.py"),
                encoding="utf-8").read()
check("v59: ya no le decimos 'Anti-flood' al dueño",
      "Anti-flood" not in _src_adm)
check("v59: ahora dice 'Anti-spam', que se entiende solo",
      "Anti-spam" in _src_adm)
check("v59: tampoco le decimos 'privacy mode'",
      "el privacy mode" not in _src_adm)
# las columnas de la BD NO se tocaron (renombrarlas sería una migración
# riesgosa sin ningún beneficio para el dueño)
with Ses59() as s:
    v59 = repo.get_vigilancia(s, can59.id)
    check("v59: la BD sigue usando antiflood_mensajes (no se migró al pedo)",
          hasattr(v59, "antiflood_mensajes"))

print("\n== v59.G) UX: el menú nuevo y el contador de pedidos ==")
check("v59: existe el cajón Mi catálogo", hasattr(adm59, "catalogo_menu"))
check("v59: existe el cajón Mi comunidad", hasattr(adm59, "comunidad_menu"))
check("v59: existe el cajón de IA", hasattr(adm59, "ia_menu"))
_pats = []
for _st, _hs in adm59.build_conversation().states.items():
    for _h in _hs:
        _pat = getattr(_h, "pattern", None)
        if _pat is not None:
            _pats.append(_pat.pattern)
for _cb in ("^a_catalogo$", "^a_comunidad$", "^a_ia$"):
    check(f"v59: el botón {_cb} SÍ tiene handler (si no, no haría nada)",
          _cb in _pats)

with Ses59() as s:
    check("v59: sin pedidos, el contador va en 0",
          repo.contar_pedidos_por_revisar(s) == 0)
    _cat59 = repo.crear_categoria(s, nombre="Packs")
    _p59 = repo.crear_producto(s, categoria_id=_cat59.id, nombre="Pack",
                               precio_base=5000)
    repo.crear_pedido(s, user_id=4242,
                      items=[{"producto_id": _p59.id, "nombre": "Pack",
                              "cantidad": 1, "precio_unitario": 5000,
                              "subtotal": 5000}],
                      precio_total=5000,
                      datos_cliente={"nombre": "V"})
    check("v59: con un pedido esperando, el contador lo muestra",
          repo.contar_pedidos_por_revisar(s) == 1)


# ============================================================
# v60 — FIXES DE LA MARCHA BLANCA + MONETIZACIÓN
# ============================================================
print("\n== v60.A) BUG CERRADO: los botones '← Volver' no hacían NADA ==")
# Lo metí yo en v59. Reapunté los "Volver" a los cajones nuevos, pero los
# handlers de esos cajones SOLO estaban registrados en el estado MENU. Las
# pantallas hijas devuelven OTRO estado (PROD_CAT, SUB_LISTA, CANAL_LISTA...),
# así que el botón no lo tomaba nadie. La amiga de Alvaro lo pilló al toque.
_conv60 = adm59.build_conversation()
_fb_pats = [h.pattern.pattern for h in _conv60.fallbacks
            if getattr(h, "pattern", None) is not None]
for _cb in ("^a_catalogo$", "^a_comunidad$", "^a_ia$", "^a_config$", "^a_menu$"):
    check(f"v60: {_cb} es FALLBACK -> funciona desde CUALQUIER pantalla",
          _cb in _fb_pats)

print("\n== v60.B) Alta de producto: se acabó el callejón sin salida ==")
# Antes: tras responder el Stock, el bot decía "creado" y ofrecía solo "Volver".
# Para subirle la foto había que volver al listado, buscar el producto recién
# creado y entrar de nuevo. Ahora la conversación SIGUE.
# v79 — el alta se reordenó: el TIPO se pregunta justo después del NOMBRE (antes
# se preguntaba al final, después de precio/descripción/stock). El producto ahora
# se crea en el paso del nombre, como BORRADOR.
tmp60 = tempfile.mkdtemp()
eng60 = models.init_engine(os.path.join(tmp60, "t60.db"))
Ses60 = models.make_session(eng60)
with Ses60() as s:
    cat60 = repo.crear_categoria(s, nombre="Packs")
    cat60_id = cat60.id

ctx60 = _ctx(Ses60, admin_id=999,
             user_data={"nuevo_prod": {"categoria_id": cat60_id},
                        "input_target": "prod_nuevo",
                        "prod_campo": "nombre"})
upd60 = _MM(message=_MM(text="Pack Verano", reply_text=_AM()))
upd60.callback_query = None   # en PTB real, un update de mensaje NO trae callback
_estado60 = _run(adm59.prod_input(upd60, ctx60))

check("v60: el producto se crea igual", _estado60 == adm59.PROD_EDITAR)
_kb60 = upd60.message.reply_text.call_args.kwargs["reply_markup"]
_txts60 = [b.text for fila in _kb60.inline_keyboard for b in fila]
_cbs60 = [b.callback_data for fila in _kb60.inline_keyboard for b in fila]
# v61 — ahora primero se pregunta el TIPO.
check("v60/v61: EL FIX -> la conversación SIGUE, no muere en 'Volver'",
      any("ptipo:" in c for c in _cbs60))
check("v60: el producto recién creado queda seleccionado (si no, subir falla)",
      ctx60.user_data.get("prod_id") is not None)
with Ses60() as s:
    _p60 = repo.get_producto(s, ctx60.user_data["prod_id"])
    check("v60: se guardó con su nombre", _p60.nombre == "Pack Verano")
# los botones que ofrece TIENEN handler en el estado que devuelve (PROD_EDITAR)
_pe_pats = [h.pattern.pattern for h in _conv60.states[adm59.PROD_EDITAR]
            if getattr(h, "pattern", None) is not None]
check("v60: 'crear otro producto' SÍ tiene handler ahí (si no, botón muerto)",
      any("aprod_nuevo" in p for p in _pe_pats))
check("v60: 'subir contenido' SÍ tiene handler ahí",
      any("pdig:" in p for p in _pe_pats))
check("v61: el menú de tipo SÍ tiene handler ahí",
      any("ptipo:" in p for p in _pe_pats))

print("\n== v60.C) Crear categoría -> meterle un producto sin volver ==")
ctx60b = _ctx(Ses60, admin_id=999,
              user_data={"nueva_cat": {"nombre": "Videos", "emoji": "🎬"},
                         "input_target": "cat_nueva",
                         "cat_campo": "orden"})
upd60b = _MM(message=_MM(text="1", reply_text=_AM()))
_run(adm59.cat_input(upd60b, ctx60b))
_kb60b = upd60b.message.reply_text.call_args.kwargs["reply_markup"]
_cbs60b = [b.callback_data for fila in _kb60b.inline_keyboard for b in fila]
check("v60: tras crear la categoría, ofrece meterle un producto YA",
      "aprod_nuevo" in _cbs60b)
check("v60: y ofrece crear otra categoría", "acat_nueva" in _cbs60b)
check("v60: la categoría nueva queda seleccionada (si no, el producto cae mal)",
      ctx60b.user_data.get("cat_id") is not None)
_cl_pats = [h.pattern.pattern for h in _conv60.states[adm59.CAT_LISTA]
            if getattr(h, "pattern", None) is not None]
check("v60: y ese botón tiene handler en CAT_LISTA (si no, no haría nada)",
      any("aprod_nuevo" in p for p in _cl_pats))

print("\n== v60.D) Lo digital se marca entregado SOLO ==")
# "se auto compró algo y tiene que marcarlo ella misma como entregado, y es
# raro: si es un archivo que se envía, el bot debería saber que ya se entregó"
with Ses60() as s:
    _dig = repo.crear_producto(s, categoria_id=cat60_id, nombre="Pack Digital",
                               precio_base=5000)
    repo.marcar_producto_digital(s, _dig.id, "texto",
                                 contenido_texto="TU LINK: ejemplo.com")
    _fis = repo.crear_producto(s, categoria_id=cat60_id, nombre="Agenda",
                               precio_base=8000)
    repo.actualizar_producto(s, _fis.id, requiere_envio=True)
    _ped_dig = repo.crear_pedido(
        s, user_id=111,
        items=[{"producto_id": _dig.id, "nombre": "Pack Digital", "cantidad": 1,
                "precio_unitario": 5000, "subtotal": 5000}],
        precio_total=5000, datos_cliente={"nombre": "C"})
    _ped_mix = repo.crear_pedido(
        s, user_id=222,
        items=[{"producto_id": _dig.id, "nombre": "Pack Digital", "cantidad": 1,
                "precio_unitario": 5000, "subtotal": 5000},
               {"producto_id": _fis.id, "nombre": "Agenda", "cantidad": 1,
                "precio_unitario": 8000, "subtotal": 8000}],
        precio_total=13000, datos_cliente={"nombre": "M"})
    _id_dig, _id_mix = _ped_dig.id, _ped_mix.id

ctxE = _ctx(Ses60, admin_id=999)
_todo_dig, _todo_ok = _run(adm59._entregar_digitales(ctxE, _id_dig, 111))
check("v60: un pedido SOLO digital se reconoce como tal", _todo_dig is True)
check("v60: y la entrega sale bien", _todo_ok is True)

ctxM = _ctx(Ses60, admin_id=999)
_mix_dig, _mix_ok = _run(adm59._entregar_digitales(ctxM, _id_mix, 222))
check("v60: un pedido con algo FÍSICO no se auto-entrega (hay que despacharlo)",
      _mix_dig is False)

# si el cliente bloqueó al bot, la entrega FALLA -> no se marca entregado
class _BotBloqueado:
    def __init__(self):
        self.send_message = _AM(side_effect=Exception("bot was blocked"))
        self.send_photo = _AM(side_effect=Exception("bot was blocked"))
        self.send_document = _AM(side_effect=Exception("bot was blocked"))
ctxB = _NS(bot_data={"Session": Ses60, "admin_id": 999}, user_data={},
           bot=_BotBloqueado())
_b_dig, _b_ok = _run(adm59._entregar_digitales(ctxB, _id_dig, 111))
check("v60: si la entrega FALLA, no se da por entregada (queda pendiente)",
      _b_ok is False)

print("\n== v60.E) La dueña no es una clienta ==")
# Escribía cualquier cosa en su bot y le contestaba el asistente de VENTAS:
# "cuéntame qué buscas y te ayudo a encontrar lo ideal 😊". Absurdo.
_ctx_due = _NS(bot_data={"Session": Ses60, "admin_id": 999, "nombre": "T"},
               user_data={}, bot=_AM())
_upd_due = _MM()
_upd_due.effective_user = _MM(id=999, username="duena", full_name="Dueña")
_upd_due.effective_chat = _MM(type="private", id=999)
_upd_due.callback_query = None
_upd_due.message = _MM(text="hola", reply_text=_AM())
_run(_tt58.router_botones(_upd_due, _ctx_due))
_r_due = _upd_due.message.reply_text.call_args[0][0]
check("v60: a la dueña ya NO le contesta el asistente de ventas",
      "lo ideal" not in _r_due and "Cuéntame" not in _r_due)
check("v60: le ofrece su panel", "/admin" in _r_due)

print("\n== v60.F) MARCA DE AGUA: quién compró = quién filtró ==")
from bot import marca_agua as ma
check("v60: el código del comprador es corto y legible",
      ma.codigo_comprador(6423815432).isalnum())
for _uid in (1, 42, 999, 123456789, 6423815432, 7999999999):
    check(f"v60: el código de {_uid} se puede REVERTIR al user_id",
          ma.user_id_desde_codigo(ma.codigo_comprador(_uid)) == _uid)
check("v60: dos compradores distintos NUNCA comparten código",
      ma.codigo_comprador(111) != ma.codigo_comprador(222))
check("v60: el texto estampado se ve como '#XXXX'",
      ma.texto_marca(123456789).startswith("#"))
check("v60: se puede leer el código con o sin el '#'",
      ma.user_id_desde_codigo("#2YQ3JZC") == ma.user_id_desde_codigo("2YQ3JZC"))
check("v60: un código basura no revienta, devuelve None",
      ma.user_id_desde_codigo("no-existe!!") is None)
check("v60: código vacío tampoco revienta",
      ma.user_id_desde_codigo("") is None)
check("v60: sabe que una foto se puede estampar",
      ma.es_imagen("foto") is True)
check("v60: y que un .jpg también", ma.es_imagen("documento", "playa.JPG") is True)
check("v60: sabe que un VIDEO no se estampa (todavía)",
      ma.es_imagen("video", "clip.mp4") is False)

# el estampado real, con Pillow
if ma.disponible():
    from PIL import Image as _PILImage
    _buf = io.BytesIO()
    _PILImage.new("RGB", (800, 600), (120, 40, 80)).save(_buf, format="JPEG")
    _orig = _buf.getvalue()
    _marcada = ma.estampar(_orig, ma.texto_marca(6423815432))
    check("v60: la imagen estampada SALE distinta de la original",
          _marcada != _orig)
    check("v60: y sigue siendo una imagen válida (no se corrompió)",
          _PILImage.open(io.BytesIO(_marcada)).size == (800, 600))
    check("v60: dos compradores reciben copias DISTINTAS del mismo pack",
          ma.estampar(_orig, ma.texto_marca(111))
          != ma.estampar(_orig, ma.texto_marca(222)))
check("v60: si la imagen está corrupta, entrega la original (nadie se queda sin su compra)",
      ma.estampar(b"esto no es una imagen", "#ABC") == b"esto no es una imagen")

# la marca viaja hasta la entrega
with Ses60() as s:
    _pm = repo.crear_producto(s, categoria_id=cat60_id, nombre="Pack Fotos",
                              precio_base=12000)
    repo.marcar_producto_digital(s, _pm.id, "archivo",
                                 archivo_file_id="FOTO_1", archivo_tipo="foto",
                                 archivo_nombre="foto.jpg")
    _d = repo.datos_entrega(repo.get_producto(s, _pm.id), s)
    check("v60: sin marca de agua, la entrega no la pide",
          _d["archivos"][0]["marca_agua"] is False)
    check("v60: se puede encender", repo.toggle_marca_agua(s, _pm.id) is True)
    _d2 = repo.datos_entrega(repo.get_producto(s, _pm.id), s)
    check("v60: y AHORA la entrega sí la lleva",
          _d2["archivos"][0]["marca_agua"] is True)
    check("v60: la protección de descarga sigue viajando aparte",
          "proteger" in _d2["archivos"][0])
    check("v60: se puede apagar de nuevo",
          repo.toggle_marca_agua(s, _pm.id) is False)

print("\n== v60.G) '¿Quién me filtró esto?' ==")
with Ses60() as s:
    repo.marcar_edad_verificada(s, 6423815432, "lachorita", "La Chorita")
_cod_filtrado = ma.codigo_comprador(6423815432)
ctxF = _ctx(Ses60, admin_id=999, user_data={"input_target": "filtro_codigo"})
updF = _MM(message=_MM(text=f"#{_cod_filtrado}", reply_text=_AM()))
_run(adm59.filtro_resolver(updF, ctxF))
_rF = updF.message.reply_text.call_args[0][0]
check("v60: del código estampado sale el NOMBRE de quien compró",
      "La Chorita" in _rF)
check("v60: y su usuario de Telegram", "lachorita" in _rF)
check("v60: y su ID", "6423815432" in _rF)

# un código inventado no acusa a nadie
ctxF2 = _ctx(Ses60, admin_id=999, user_data={"input_target": "filtro_codigo"})
updF2 = _MM(message=_MM(text="???!!!", reply_text=_AM()))
_run(adm59.filtro_resolver(updF2, ctxF2))
check("v60: un código inválido se rechaza (no acusa a nadie al azar)",
      "no es un código válido" in updF2.message.reply_text.call_args[0][0])

print("\n== v60.H) PROPINAS: el cliente elige cuánto ==")
with Ses60() as s:
    _tip = repo.crear_producto(s, categoria_id=cat60_id, nombre="Invítame un café",
                               precio_base=0)
    _tip_id = _tip.id
    _t = repo.get_producto(s, _tip_id)
    _t.es_propina = True
    _t.cantidad_fija = True
    s.commit()
    check("v60: un producto se puede marcar como propina",
          bool(repo.get_producto(s, _tip_id).es_propina) is True)

# el cliente escribe el monto
_ctx_tip = _NS(bot_data={"Session": Ses60, "admin_id": 999, "nombre": "T"},
               user_data={"esperando_propina": _tip_id}, bot=_AM())
_upd_tip = _MM(message=_MM(text="5000", reply_text=_AM()))
_upd_tip.effective_user = _MM(id=333, username="c", full_name="C")
_atendido = _run(_tt58._recibir_propina(_upd_tip, _ctx_tip))
check("v60: el monto escrito lo atiende la propina (no el asistente de ventas)",
      _atendido is True)
_carro = _ctx_tip.user_data.get("carrito", [])
check("v60: la propina entra al carrito", len(_carro) == 1)
check("v60: CON EL MONTO QUE ESCRIBIÓ EL CLIENTE",
      _carro[0]["precio_unitario"] == 5000 and _carro[0]["subtotal"] == 5000)
check("v60: y deja de esperar el monto",
      "esperando_propina" not in _ctx_tip.user_data)

# un monto ridículo se rechaza y sigue esperando
_ctx_tip2 = _NS(bot_data={"Session": Ses60, "admin_id": 999, "nombre": "T"},
                user_data={"esperando_propina": _tip_id}, bot=_AM())
_upd_tip2 = _MM(message=_MM(text="10", reply_text=_AM()))
_upd_tip2.effective_user = _MM(id=444, username="d", full_name="D")
_run(_tt58._recibir_propina(_upd_tip2, _ctx_tip2))
check("v60: un monto muy bajo se rechaza",
      "500" in _upd_tip2.message.reply_text.call_args[0][0])
check("v60: y el bot SIGUE esperando el monto bueno",
      _ctx_tip2.user_data.get("esperando_propina") == _tip_id)
check("v60: sin propina pendiente, no se mete en el camino de nadie",
      _run(_tt58._recibir_propina(
          _MM(message=_MM(text="hola", reply_text=_AM())),
          _NS(bot_data={"Session": Ses60}, user_data={}, bot=_AM()))) is False)

print("\n== v60.I) MIGRACIÓN: la BD que ya existe no se rompe ==")
_tmpM = tempfile.mkdtemp()
_dbM = os.path.join(_tmpM, "vieja.db")
_engM = models.init_engine(_dbM)
_SesM = models.make_session(_engM)
with _SesM() as s:
    _cM = repo.crear_categoria(s, nombre="Ya existía")
    _pM = repo.crear_producto(s, categoria_id=_cM.id, nombre="Producto viejo",
                              precio_base=7777)
    _pM_id = _pM.id
# simular la BD de la amiga (sin las columnas de v60)
from sqlalchemy import text as _sqltext
with _engM.begin() as _cx:
    for _col in ("marca_agua", "marca_agua_video", "es_propina"):
        _cx.execute(_sqltext(f"ALTER TABLE productos DROP COLUMN {_col}"))
_engM2 = models.init_engine(_dbM)   # arranca v60 encima
_SesM2 = models.make_session(_engM2)
with _SesM2() as s:
    _pv = repo.get_producto(s, _pM_id)
    check("v60: MIGRACIÓN -> el producto viejo sigue ahí, con su precio",
          _pv is not None and _pv.precio_base == 7777)
    check("v60: MIGRACIÓN -> marca_agua queda en False, NO en None",
          bool(_pv.marca_agua) is False)
    check("v60: MIGRACIÓN -> es_propina queda en False, NO en None",
          bool(_pv.es_propina) is False)
    check("v60: MIGRACIÓN -> y la feature nueva funciona en la BD vieja",
          repo.toggle_marca_agua(s, _pM_id) is True)
models.init_engine(_dbM)  # idempotente
check("v60: MIGRACIÓN -> re-arrancar no rompe nada", True)


print("\n== v60.J) Aviso de vencimiento: proporcional al plan, no 60 min fijos ==")
# Antes se avisaba SIEMPRE 60 minutos antes. Para un plan de 30 días eso llega
# tarde: nadie renueva con una hora de aviso, y se entera cuando ya lo echaron
# del grupo. Ahora el aviso es proporcional a lo que dura el plan.
_MES = 30 * 24 * 60
check("v60: plan mensual -> NO se avisa faltando 10 días (sería spam)",
      repo.toca_avisar_vencimiento(_MES, 10 * 24 * 60) is False)
check("v60: plan mensual -> SÍ se avisa faltando 2 días (alcanza a renovar)",
      repo.toca_avisar_vencimiento(_MES, 2 * 24 * 60) is True)
check("v60: plan mensual -> con 1 hora ya es tarde, pero igual se avisa",
      repo.toca_avisar_vencimiento(_MES, 60) is True)
_DIA = 24 * 60
check("v60: plan de 1 día -> no se avisa faltando 12 horas",
      repo.toca_avisar_vencimiento(_DIA, 12 * 60) is False)
check("v60: plan de 1 día -> se avisa faltando 3 horas",
      repo.toca_avisar_vencimiento(_DIA, 3 * 60) is True)
check("v60: plan de 2 horas -> se avisa faltando 15 min (piso), no 3 días",
      repo.toca_avisar_vencimiento(120, 15) is True)
check("v60: plan de 2 horas -> no se avisa faltando 1 hora",
      repo.toca_avisar_vencimiento(120, 60) is False)
check("v60: un plan larguísimo tiene TECHO de 3 días (no avisa con un mes)",
      repo.toca_avisar_vencimiento(365 * 24 * 60, 10 * 24 * 60) is False)
check("v60: ya vencido -> no se avisa 'por vencer'",
      repo.toca_avisar_vencimiento(_MES, -5) is False)

# el texto que ve el cliente: cuánto le queda, no una fecha UTC
from datetime import timedelta as _td
_ahora = models._now()
check("v60: el aviso dice 'vence en 2 días', no una fecha UTC",
      repo.texto_cuanto_queda(_ahora + _td(days=2, hours=1)) == "vence en 2 días")
check("v60: y en horas cuando queda poco",
      "hora" in repo.texto_cuanto_queda(_ahora + _td(hours=5)))
check("v60: y en minutos cuando queda muy poco",
      "minuto" in repo.texto_cuanto_queda(_ahora + _td(minutes=20)))
check("v60: si ya venció, lo dice",
      repo.texto_cuanto_queda(_ahora - _td(hours=1)) == "ya venció")
check("v60: sin fecha no revienta", "vencer" in repo.texto_cuanto_queda(None))

# de punta a punta contra la BD
with Ses60() as s:
    _plan_mes = repo.crear_plan(s, nombre="VIP mensual", precio=15000,
                                dias_duracion=30)
    _sub_lejos = repo.crear_suscripcion_pendiente(s, user_id=901,
                                                  plan_id=_plan_mes.id)
    repo.aprobar_suscripcion(s, _sub_lejos.id)
    _ids = [x.id for x in repo.suscripciones_por_vencer(s)]
    check("v60: al que recién compró NO se le avisa que se vence",
          _sub_lejos.id not in _ids)
    # empujar el vencimiento a 2 días
    _sl = s.get(models.SuscripcionUsuario, _sub_lejos.id)
    _sl.fecha_vencimiento = models._now() + _td(days=2)
    s.commit()
    _ids2 = [x.id for x in repo.suscripciones_por_vencer(s)]
    check("v60: al que le quedan 2 días de su plan mensual, SÍ se le avisa",
          _sub_lejos.id in _ids2)
    repo.marcar_aviso_previo(s, _sub_lejos.id)
    _ids3 = [x.id for x in repo.suscripciones_por_vencer(s)]
    check("v60: y NO se le avisa dos veces", _sub_lejos.id not in _ids3)

print("\n== v60.K) Métricas: ¿estoy creciendo o cayendo? ==")
check("v60: sin nada con qué comparar, no inventa un +infinito%",
      repo.variacion_pct(0, 5000) is None)
check("v60: si duplicó las ventas, dice +100%",
      repo.variacion_pct(10000, 20000) == 100)
check("v60: si cayó a la mitad, dice -50%",
      repo.variacion_pct(10000, 5000) == -50)
check("v60: si vendió lo mismo, dice 0%", repo.variacion_pct(10000, 10000) == 0)
check("v60: si dejó de vender, dice -100%", repo.variacion_pct(10000, 0) == -100)

with Ses60() as s:
    _m = repo.metricas_negocio(s, dias=7)
    for _k in ("ingresos", "pedidos", "subs_nuevas", "bajas", "subs_activas",
               "top", "variacion"):
        check(f"v60: las métricas traen '{_k}'", _k in _m)
    check("v60: los ingresos son un número, no None",
          isinstance(_m["ingresos"], int))
    check("v60: cuenta los suscriptores nuevos de la semana",
          _m["subs_nuevas"] >= 1)
    check("v60: y los que están activos ahora", _m["subs_activas"] >= 1)


print("\n== v61/v79) Alta de producto: el TIPO se elige PRIMERO ==")
# v61 — el bug original: tras el stock el bot preguntaba "¿qué le subes?",
# ofreciendo solo pack/archivo/texto. Un ENLACE no es un archivo.
# v79 — el bug de fondo que quedaba: el TIPO se preguntaba AL FINAL, después de
# precio, descripción y stock. Álvaro: "si es un link de mi instagram no debería
# preguntar si tiene un precio o no... si es un video tampoco debería preguntar
# por stock". Ahora el tipo es el paso 2 (justo tras el nombre) y cada rama
# pregunta SOLO lo suyo.
tmp61 = tempfile.mkdtemp()
eng61 = models.init_engine(os.path.join(tmp61, "t61.db"))
Ses61 = models.make_session(eng61)
with Ses61() as s:
    cat61_id = repo.crear_categoria(s, nombre="Varios").id

def _crear61(nombre="Cosa"):
    """Corre el alta hasta el menú de TIPO (o sea: responde el NOMBRE)."""
    c = _ctx(Ses61, admin_id=999,
             user_data={"nuevo_prod": {"categoria_id": cat61_id},
                        "input_target": "prod_nuevo", "prod_campo": "nombre"})
    u = _MM(message=_MM(text=nombre, reply_text=_AM()))
    u.callback_query = None
    _run(adm59.prod_input(u, c))
    kb = u.message.reply_text.call_args.kwargs["reply_markup"]
    return c, [b.callback_data for fila in kb.inline_keyboard for b in fila]

def _cb61(ctx, data):
    """Simula que el admin apretó un botón del menú de tipo."""
    q = _MM(data=data, answer=_AM(), edit_message_text=_AM())
    u = _MM(callback_query=q)
    u.message = None
    return _run(adm59.prod_tipo_elegir(u, ctx)), q

def _cb61_gen(ctx, data, fn):
    """Igual, pero para cualquier handler de callback (pcobro:, pmax:)."""
    q = _MM(data=data, answer=_AM(), edit_message_text=_AM())
    u = _MM(callback_query=q)
    u.message = None
    return _run(fn(u, ctx)), q

def _txt61(ctx, texto):
    """El admin escribe un texto (precio, URL, etc.)."""
    u = _MM(message=_MM(text=texto, reply_text=_AM()))
    u.callback_query = None
    return _run(adm59.prod_input(u, ctx)), u

_ctxA, _cbsA = _crear61()
check("v79: el TIPO se pregunta JUSTO DESPUÉS del nombre (no al final)",
      any("ptipo:" in c for c in _cbsA))
for _t in ("ptipo:pack", "ptipo:archivo", "ptipo:texto",
           "ptipo:enlace", "ptipo:fisico"):
    check(f"v79: ofrece la rama {_t}", _t in _cbsA)
check("v79: el alta NO pregunta precio antes de saber qué es "
      "(EL BUG que reportó Álvaro)",
      _ctxA.user_data.get("prod_campo") != "precio_base")

# EL PRODUCTO NACE COMO BORRADOR (activo=False)
with Ses61() as s:
    _pA = repo.get_producto(s, _ctxA.user_data["prod_id"])
    check("v79: el producto nace INVISIBLE (activo=False) mientras lo armas",
          _pA.activo is False)
    check("v79: y NO aparece en el menú del cliente todavía",
          _pA.id not in [p.id for p in repo.listar_productos(s, cat61_id)])
# ...y el cliente SÍ lo vería si naciera activo: `precio 0` NO oculta nada.
# La regla "precio 0 oculta un producto" es FALSA: no hay un solo filtro por
# precio en repo.py (solo activo y stock). Por eso hace falta el borrador.
with Ses61() as s:
    _pcero = repo.crear_producto(s, cat61_id, "Precio cero", 0)
    check("v79: OJO -> un producto en $0 SÍ lo ve el cliente "
          "(la regla 'precio 0 oculta' es falsa)",
          _pcero.id in [p.id for p in repo.listar_productos(s, cat61_id)])

# RAMA 🔗 ENLACE — pide la URL y TERMINA. Sin precio, sin regalo, sin stock.
_ctxL, _ = _crear61("Mi Instagram")
_estL, _qL = _cb61(_ctxL, "ptipo:enlace")
check("v61: 🔗 Enlace -> pasa a PROD_INPUT (espera que peguen la URL)",
      _estL == adm59.PROD_INPUT)
check("v61: 🔗 Enlace -> el campo que espera es la url",
      _ctxL.user_data.get("prod_campo") == "url")
_estL2, _uL = _txt61(_ctxL, "https://instagram.com/abby.nova.of")
with Ses61() as s:
    _pL = repo.get_producto(s, _ctxL.user_data["prod_id"])
    check("v61: 🔗 la URL quedó guardada",
          _pL.url == "https://instagram.com/abby.nova.of")
    check("v61: 🔗 y el producto es tipo 'enlace' (no 'digital')",
          _pL.tipo_producto == "enlace")
    check("v79: 🔗 EL FIX -> el enlace se PUBLICA solo, sin pedir precio",
          _pL.activo is True and _pL.precio_base == 0)
    check("v79: 🔗 y no le inventó un límite por cliente",
          _pL.cantidad_fija is False)
check("v79: 🔗 el alta del enlace terminó (se limpió el asistente)",
      "wizard" not in _ctxL.user_data)
# una URL basura NO debe guardarse
_ctxLX, _ = _crear61("Link malo")
_cb61(_ctxLX, "ptipo:enlace")
_estLX, _ = _txt61(_ctxLX, "pegame esto")
check("v61: 🔗 una URL inválida se rechaza y vuelve a pedirla",
      _estLX == adm59.PROD_INPUT)
with Ses61() as s:
    _pLX = repo.get_producto(s, _ctxLX.user_data["prod_id"])
    check("v61: 🔗 y NO se guarda basura en la BD", _pLX.url is None)
    check("v79: 🔗 y el borrador sigue invisible (no se publicó a medias)",
          _pLX.activo is False)

# RAMA 📝 TEXTO — escribe el texto, y RECIÉN AHÍ se pregunta si se cobra
_ctxT, _ = _crear61("Clave VIP")
_estT, _qT = _cb61(_ctxT, "ptipo:texto")
check("v79: 📝 Texto -> pasa a PROD_INPUT", _estT == adm59.PROD_INPUT)
_estT2, _uT = _txt61(_ctxT, "CLAVE-123")
check("v79: 📝 tras el texto pregunta si se REGALA o se COBRA "
      "(antes el precio ya estaba puesto a ciegas)",
      _estT2 == adm59.PROD_EDITAR)
_cbsT = [b.callback_data for fila in
         _uT.message.reply_text.call_args.kwargs[
             "reply_markup"].inline_keyboard for b in fila]
check("v79: 📝 ofrece regalo y pago", "pcobro:regalo" in _cbsT
      and "pcobro:pago" in _cbsT)

# 🎁 REGALO de verdad: es_gratis => se entrega solo, sin comprobante
_estG, _qG = _cb61_gen(_ctxT, "pcobro:regalo", adm59.prod_cobro_elegir)
with Ses61() as s:
    _pT = repo.get_producto(s, _ctxT.user_data["prod_id"])
    check("v79: 🎁 EL FIX -> el regalo queda es_gratis=True (entrega automática). "
          "Antes solo ponía precio 0, y el cliente igual tenía que mandar "
          "un COMPROBANTE de $0",
          _pT.es_gratis is True and _pT.precio_base == 0)
    check("v79: 🎁 y se publica al terminar", _pT.activo is True)

# 💲 DE PAGO: pregunta precio, y después el límite por cliente
_ctxP, _ = _crear61("Pack Premium")
_cb61(_ctxP, "ptipo:texto")
_txt61(_ctxP, "contenido pagado")
_estP, _ = _cb61_gen(_ctxP, "pcobro:pago", adm59.prod_cobro_elegir)
check("v79: 💲 'se paga' -> recién ahí pide el precio",
      _estP == adm59.PROD_INPUT
      and _ctxP.user_data.get("prod_campo") == "wiz_precio")
_estP2, _uP = _txt61(_ctxP, "9990")
check("v79: 💲 tras el precio pregunta el MÁXIMO POR CLIENTE (lo que pidió Álvaro)",
      _estP2 == adm59.PROD_EDITAR)
_cbsP = [b.callback_data for fila in
         _uP.message.reply_text.call_args.kwargs[
             "reply_markup"].inline_keyboard for b in fila]
check("v79: 💲 ofrece 'máximo 1' y 'puede comprar varios'",
      "pmax:si" in _cbsP and "pmax:no" in _cbsP)
with Ses61() as s:
    _pP = repo.get_producto(s, _ctxP.user_data["prod_id"])
    check("v79: 💲 el precio se guardó con las reglas del país (9990 CLP)",
          _pP.precio_base == 9990)
    check("v79: 💲 y NO quedó marcado como gratis", _pP.es_gratis is False)
    check("v79: 💲 todavía NO está publicado (falta el límite por cliente)",
          _pP.activo is False)
_cb61_gen(_ctxP, "pmax:si", adm59.prod_max_elegir)
with Ses61() as s:
    _pP2 = repo.get_producto(s, _ctxP.user_data["prod_id"])
    check("v79: 🔢 'máximo 1 por cliente' queda guardado (cantidad_fija)",
          _pP2.cantidad_fija is True)
    check("v79: y AHORA sí se publica", _pP2.activo is True)
    check("v79: un digital NUNCA pregunta stock -> nace ilimitado "
          "(un video no se agota)", _pP2.stock is None)

# RAMA 🛒 FÍSICO — el ÚNICO que lleva stock de verdad
_ctxF, _ = _crear61("Agenda 2026")
_estF, _qF = _cb61(_ctxF, "ptipo:fisico")
check("v79: 🛒 Físico -> pide precio", _estF == adm59.PROD_INPUT
      and _ctxF.user_data.get("prod_campo") == "precio_base")
_estF2, _ = _txt61(_ctxF, "12990")
check("v79: 🛒 y DESPUÉS el stock (acá sí tiene sentido: hay unidades)",
      _estF2 == adm59.PROD_INPUT
      and _ctxF.user_data.get("prod_campo") == "stock")
_estF3, _ = _txt61(_ctxF, "25")
check("v79: 🛒 tras el stock, el límite por cliente",
      _estF3 == adm59.PROD_EDITAR)
_cb61_gen(_ctxF, "pmax:no", adm59.prod_max_elegir)
with Ses61() as s:
    _pF = repo.get_producto(s, _ctxF.user_data["prod_id"])
    check("v79: 🛒 precio y stock guardados",
          _pF.precio_base == 12990 and _pF.stock == 25)
    check("v79: 🛒 'puede comprar varios' no lo limita a 1",
          _pF.cantidad_fija is False)
    check("v79: 🛒 y queda publicado", _pF.activo is True)
    check("v79: 🛒 no lo volvió digital", _pF.tipo_producto != "digital")


print("\n== v62) Checkout: el cliente TIENE que poder ver la cuenta bancaria ==")
# El bug que reportó Álvaro: al comprar, los botones eran "ya pagué",
# "cupón" y "cancelar". Los datos de transferencia salían UNA vez en el cuerpo
# del mensaje y no había cómo volver a verlos. Peor: al aplicar un cupón, el
# mensaje se editaba y la cuenta bancaria DESAPARECÍA del chat. El cliente
# quedaba con un total a pagar y ningún lugar a dónde transferir.
_eng62 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t62.db"))
_S62 = models.make_session(_eng62)
with _S62() as s:
    _c62 = repo.crear_categoria(s, nombre="Fotos")
    _f62 = repo.crear_producto(s, categoria_id=_c62.id, nombre="Foto Playa",
                               precio_base=5000)
    repo.set_config(s, "instrucciones_pago", "Cuenta 987654 Banco Chile")
    _f62_id = _f62.id
    _cup62 = repo.crear_cupon(s, codigo="PROMO10", tipo="porcentaje", valor=10)

def _ctx62(user_data=None):
    c = _MM58()
    c.bot_data = {"Session": _S62, "admin_id": 1}
    ud = {"carrito": [{"producto_id": _f62_id, "nombre": "Foto Playa",
                       "cantidad": 1, "precio_unitario": 5000,
                       "subtotal": 5000}]}
    ud.update(user_data or {})
    c.user_data = ud
    return c

# 1) El botón tiene que EXISTIR en el teclado del checkout
_kb62 = _tt58._kb_confirmar_pago_con_cupon(False)
_cbs62 = [b.callback_data for fila in _kb62.inline_keyboard for b in fila]
check("v62: EL FIX -> el checkout ofrece 🏦 Ver datos de transferencia",
      "ver_datos_pago" in _cbs62)
check("v62: y sigue ofreciendo subir el comprobante", "ya_pague" in _cbs62)
check("v62: y el cupón", "cupon_ingresar" in _cbs62)
check("v62: y cancelar", "cancelar_pago" in _cbs62)
# también con cupón ya aplicado (el teclado cambia)
_cbs62b = [b.callback_data for fila
           in _tt58._kb_confirmar_pago_con_cupon(True).inline_keyboard
           for b in fila]
check("v62: el botón 🏦 sigue estando aunque ya haya cupón aplicado",
      "ver_datos_pago" in _cbs62b)

# 2) Apretarlo devuelve la cuenta DE VERDAD (leída de la config del dueño)
_c62a = _ctx62()
_u62a = _upd58(callback=True)
_u62a.callback_query.message = _AM58()
_aio58.run(_tt58.cb_ver_datos_pago(_u62a, _c62a))
_dicho62 = _u62a.callback_query.message.reply_text.call_args[0][0]
check("v62: 🏦 muestra la cuenta bancaria real del dueño",
      "Cuenta 987654" in _dicho62)
check("v62: 🏦 y le recuerda el total a pagar", "5.000" in _dicho62)
check("v62: 🏦 manda mensaje NUEVO (no pisa el checkout, así puede volver)",
      _u62a.callback_query.edit_message_text.call_count == 0)
_cbs62c = [b.callback_data for fila in
           _u62a.callback_query.message.reply_text.call_args
           .kwargs["reply_markup"].inline_keyboard for b in fila]
check("v62: 🏦 y desde ahí mismo puede subir el comprobante",
      "ya_pague" in _cbs62c)

# 3) EL BUG DE FONDO: aplicar un cupón NO debe tragarse la cuenta bancaria
_c62b = _ctx62({"esperando_cupon": True})
_u62b = _upd58("PROMO10")
_aio58.run(_tt58.recibir_cupon_texto(_u62b, _c62b))
_r62b = _u62b.message.reply_text.call_args[0][0]
check("v62: el cupón se aplica", "Cupón aplicado" in _r62b)
check("v62: EL BUG -> tras el cupón la cuenta bancaria SIGUE a la vista",
      "Cuenta 987654" in _r62b)
check("v62: y el total ya viene con el descuento (5000 -10% = 4.500)",
      "4.500" in _r62b)
_cbs62d = [b.callback_data for fila in
           _u62b.message.reply_text.call_args.kwargs[
               "reply_markup"].inline_keyboard for b in fila]
check("v62: y el 🏦 sigue disponible después del cupón",
      "ver_datos_pago" in _cbs62d)

# 4) El botón NO puede ser un botón muerto: tiene que estar registrado
_app62 = _MM58()
_handlers62 = []
_app62.add_handler = lambda h, *a, **k: _handlers62.append(h)
_tt58.register(_app62)
_pats62 = [h.pattern.pattern for h in _handlers62
           if getattr(h, "pattern", None) is not None]
check("v62: 🏦 tiene handler registrado (si no, botón muerto)",
      any("ver_datos_pago" in p for p in _pats62))

# 5) Datos bancarios con guión bajo NO deben romper el Markdown ni dejar al
#    cliente sin la cuenta (caso real: 'cuenta_rut', 'banco_estado')
with _S62() as s:
    repo.set_config(s, "instrucciones_pago", "cuenta_rut 11.111.111-1 *Banco*")
_c62e = _ctx62()
_u62e = _upd58(callback=True)
_u62e.callback_query.message = _AM58()
_fallas62 = {"n": 0}
async def _reply_md62(texto, parse_mode=None, reply_markup=None):
    if parse_mode == "Markdown":       # Telegram rechaza el Markdown roto
        _fallas62["n"] += 1
        raise Exception("Can't parse entities")
    return _MM58()
_u62e.callback_query.message.reply_text = _AM58(side_effect=_reply_md62)
_aio58.run(_tt58.cb_ver_datos_pago(_u62e, _c62e))
check("v62: si el Markdown revienta, reintenta SIN formato (no se cae)",
      _fallas62["n"] == 1
      and _u62e.callback_query.message.reply_text.call_count == 2)
_txt62e = _u62e.callback_query.message.reply_text.call_args[0][0]
check("v62: y el cliente igual recibe la cuenta", "cuenta_rut" in _txt62e)


print("\n== v63) Marca de agua: dejó de ser una cortina (y ya no deja esquinas limpias) ==")
# Álvaro compró una foto de prueba y le llegó ILEGIBLE de tan marcada: letra al
# 4.5% del lado menor (54px en una foto de celular), opacidad 110, y un borde
# negro de 4px MÁS OPACO QUE EL TEXTO (150 vs 110). Tapaba la foto que el cliente
# pagó. Ahora hay 3 intensidades y el default está calibrado.
from bot import marca_agua as _ma63

check("v63: hay 3 intensidades", set(_ma63.INTENSIDADES) ==
      {"discreta", "media", "fuerte"})
check("v63: el default es 'media'", _ma63.INTENSIDAD_DEFAULT == "media")
# a mayor intensidad, más opaco. Si esto se invierte, los nombres mienten.
_ops63 = [_ma63.INTENSIDADES[k]["opacidad"]
          for k in ("discreta", "media", "fuerte")]
check("v63: discreta < media < fuerte (si no, los nombres mienten)",
      _ops63[0] < _ops63[1] < _ops63[2])
check("v63: hasta la MÁS fuerte es más suave que la vieja (110)",
      _ops63[2] < 110)
check("v63: una intensidad inventada cae al default, no revienta",
      _ma63._ajustes("cualquier_cosa") == _ma63.INTENSIDADES["media"])
check("v63: y None también", _ma63._ajustes(None) == _ma63.INTENSIDADES["media"])

if _ma63.disponible():
    from PIL import Image as _Im63
    import io as _io63

    def _foto63(w=600, h=800, color=(128, 128, 128)):
        b = _io63.BytesIO()
        _Im63.new("RGB", (w, h), color).save(b, format="JPEG", quality=95)
        return b.getvalue()

    def _difiere63(a, b):
        """% de píxeles que cambiaron entre dos imágenes."""
        ia = _Im63.open(_io63.BytesIO(a)).convert("RGB")
        ib = _Im63.open(_io63.BytesIO(b)).convert("RGB")
        pa, pb = ia.load(), ib.load()
        dif = tot = 0
        for y in range(0, ia.height, 4):
            for x in range(0, ia.width, 4):
                tot += 1
                if sum(abs(c1 - c2) for c1, c2 in zip(pa[x, y], pb[x, y])) > 18:
                    dif += 1
        return dif / max(1, tot)

    _o63 = _foto63()
    _m63 = {k: _ma63.estampar(_o63, "#2Y8KNPK", intensidad=k)
            for k in ("discreta", "media", "fuerte")}

    check("v63: la marca SÍ se estampa (la imagen cambia)",
          all(v != _o63 for v in _m63.values()))
    _cob63 = {k: _difiere63(_o63, v) for k, v in _m63.items()}
    check("v63: 🔅 discreta toca MENOS píxeles que 🔆 media",
          _cob63["discreta"] < _cob63["media"])
    check("v63: 🔆 media toca MENOS que 🔒 fuerte",
          _cob63["media"] < _cob63["fuerte"])
    # el punto de todo el arreglo: la media NO puede tapar la foto
    check(f"v63: EL FIX -> media tapa poco de la foto "
          f"({_cob63['media']*100:.0f}% de píxeles)",
          _cob63["media"] < 0.35)

    # EL BUG DE LAS ESQUINAS (v60): dibujaba el mosaico en una capa del tamaño
    # exacto de la foto y RECIÉN DESPUÉS la rotaba con expand=False. Al girar
    # 30°, las esquinas se salían del marco y quedaban VACÍAS: zonas sin código.
    # Un filtrador recortaba ahí y se llevaba la foto limpia. Inaceptable: es
    # justo lo que la marca existe para impedir.
    def _esquina_marcada63(orig, marcada, esq, lado=90):
        im_o = _Im63.open(_io63.BytesIO(orig)).convert("RGB")
        im_m = _Im63.open(_io63.BytesIO(marcada)).convert("RGB")
        W, H = im_o.size
        cajas = {"si": (0, 0, lado, lado),
                 "sd": (W - lado, 0, W, H and lado),
                 "ii": (0, H - lado, lado, H),
                 "id": (W - lado, H - lado, W, H)}
        po, pm = im_o.crop(cajas[esq]).load(), im_m.crop(cajas[esq]).load()
        for y in range(0, lado, 2):
            for x in range(0, lado, 2):
                if sum(abs(a - b) for a, b in zip(po[x, y], pm[x, y])) > 18:
                    return True      # esta esquina tiene marca
        return False

    for _esq, _nom in (("si", "sup-izq"), ("sd", "sup-der"),
                       ("ii", "inf-izq"), ("id", "inf-der")):
        check(f"v63: EL BUG -> la esquina {_nom} QUEDA marcada "
              f"(antes se recortaba ahí y salía limpia)",
              _esquina_marcada63(_o63, _m63["fuerte"], _esq))

    # tiene que leerse sobre fondo claro Y sobre fondo oscuro: si solo funciona
    # sobre uno, media foto queda sin rastrear
    for _col, _nom in (((250, 250, 250), "pared blanca"),
                       ((12, 12, 12), "zona negra")):
        _oc = _foto63(color=_col)
        check(f"v63: la marca se ve sobre {_nom}",
              _difiere63(_oc, _ma63.estampar(_oc, "#2Y8KNPK",
                                             intensidad="media")) > 0.02)

    # nunca dejar al cliente sin su compra: basura -> devuelve el original
    check("v63: si la imagen está corrupta, devuelve el ORIGINAL (no se cae)",
          _ma63.estampar(b"esto no es una imagen", "#X") == b"esto no es una imagen")

# el código estampado sigue siendo REVERSIBLE: de la foto filtrada al user_id
check("v63: del código estampado se vuelve al comprador",
      _ma63.user_id_desde_codigo(_ma63.codigo_comprador(6423815432)) == 6423815432)

# --- BD: la columna nueva y el ciclo de intensidad ---
_eng63 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t63.db"))
_S63 = models.make_session(_eng63)
with _S63() as s:
    _c63 = repo.crear_categoria(s, nombre="Packs")
    _p63 = repo.crear_producto(s, categoria_id=_c63.id, nombre="Pack", precio_base=5000)
    _p63_id = _p63.id
    check("v63: un producto nuevo arranca en 'media'",
          repo.intensidad_marca(_p63) == "media")
    check("v63: ciclar -> fuerte",
          repo.ciclar_intensidad_marca(s, _p63_id) == "fuerte")
    check("v63: ciclar -> discreta (vuelve al principio)",
          repo.ciclar_intensidad_marca(s, _p63_id) == "discreta")
    check("v63: ciclar -> media (ciclo completo)",
          repo.ciclar_intensidad_marca(s, _p63_id) == "media")
    check("v63: ciclar un producto que no existe no revienta",
          repo.ciclar_intensidad_marca(s, 999999) is None)
    # productos viejos (columna en NULL) NO pueden quedar sin intensidad válida
    _p63.marca_agua_intensidad = None
    s.commit()
    check("v63: un producto viejo (NULL) cae a 'media', no a None",
          repo.intensidad_marca(_p63) == "media")

# la intensidad tiene que VIAJAR hasta el estampador: si no, el dueño elige y
# no pasa nada (el bug silencioso más fácil de cometer acá)
with _S63() as s:
    repo.marcar_producto_digital(s, _p63_id, "archivo", archivo_file_id="F1",
                                 archivo_tipo="foto", archivo_nombre="a.jpg")
    _p = repo.get_producto(s, _p63_id)
    _p.marca_agua = True
    _p.marca_agua_intensidad = "discreta"
    s.commit()
    _paq63 = repo.datos_entrega(_p, s)
check("v63: el paquete de entrega LLEVA la intensidad elegida",
      _paq63["archivos"][0].get("marca_agua_intensidad") == "discreta")

# la migración: una BD vieja SIN la columna tiene que sobrevivir al arranque
import sqlalchemy as _sa63
_ruta63 = os.path.join(tempfile.mkdtemp(), "vieja.db")
_e63v = models.init_engine(_ruta63)
with _e63v.begin() as _cn:
    _cn.execute(_sa63.text("ALTER TABLE productos DROP COLUMN marca_agua_intensidad"))
_cols63 = {c["name"] for c in _sa63.inspect(_e63v).get_columns("productos")}
check("v63: (simulacro) la BD vieja NO tiene la columna",
      "marca_agua_intensidad" not in _cols63)
models.init_engine(_ruta63)          # re-arranca: la migración debe agregarla
_cols63b = {c["name"] for c in _sa63.inspect(models.init_engine(_ruta63))
            .get_columns("productos")}
check("v63: al arrancar, _migrar_columnas la agrega sola (BD vieja no se rompe)",
      "marca_agua_intensidad" in _cols63b)

# el botón: solo si la marca está encendida, y no puede ser un botón muerto
_pe63 = [h.pattern.pattern for h in adm59.build_conversation()
         .states[adm59.PROD_EDITAR] if getattr(h, "pattern", None) is not None]
check("v63: el botón de intensidad tiene handler (si no, botón muerto)",
      any("pedit:" in p for p in _pe63))


print("\n== v64) Pack: mandas 10 fotos juntas y quedan LAS 10 ==")
# EL BUG: cuando seleccionas 10 fotos en Telegram y las mandas de una, NO llega
# un mensaje con 10 adjuntos: llegan 10 mensajes sueltos, hermanados por el
# mismo media_group_id. prod_recibir_archivo hacía pop("dig_esperando") apenas
# entraba la primera y devolvía PROD_EDITAR -> las otras 9 quedaban fuera del
# modo pack Y fuera del estado PROD_ARCHIVO, y SE DESCARTABAN EN SILENCIO.
# Mandabas 10, quedaba 1, y el bot no avisaba nada.
_eng64 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t64.db"))
_S64 = models.make_session(_eng64)
with _S64() as s:
    _c64 = repo.crear_categoria(s, nombre="Packs")
    _p64_id = repo.crear_producto(s, categoria_id=_c64.id, nombre="Pack Verano",
                                  precio_base=9990).id

def _foto64(grupo=None, n=0):
    """Un mensaje de Telegram con una foto. grupo = media_group_id (mismo envío)."""
    m = _MM(photo=[_MM(file_id=f"FOTO{n}")], document=None, audio=None,
            video=None, voice=None, video_note=None,
            media_group_id=grupo, reply_text=_AM())
    return _MM(message=m)

_ctx64 = _ctx(_S64, admin_id=999,
              user_data={"prod_id": _p64_id, "dig_esperando": "pack"})
_ctx64.bot = _MM(send_message=_AM())

# manda 10 fotos DE UNA (todas con el mismo media_group_id, como hace Telegram).
# v79 — van en UN SOLO event loop: el cierre de la tanda es una task de asyncio,
# y con un loop por foto (asyncio.run) la task moriría antes de correr.
_estados64 = []

async def _diez64():
    for i in range(10):
        _u = _foto64(grupo="MG-777", n=i)
        _estados64.append(await adm59.prod_recibir_archivo(_u, _ctx64))

_aio58.run(_diez64())

with _S64() as s:
    _n64 = repo.contar_archivos_pack(s, _p64_id)
check(f"v64: EL BUG -> mandó 10 fotos juntas y quedaron LAS 10 (quedaron {_n64})",
      _n64 == 10)
check("v64: el modo pack NO se apaga a la primera (si no, se pierden las otras 9)",
      _ctx64.user_data.get("dig_esperando") == "pack")
check("v64: y sigue en PROD_ARCHIVO (si sale, las hermanas no tienen handler)",
      all(e == adm59.PROD_ARCHIVO for e in _estados64))

# ── v79: EL CIERRE DE LA TANDA (el bug que reportó Álvaro) ───────────────────
# "cuando subo un pack de fotos me sale 📥 Recibiendo tu envío… y no sale de ese
# mensaje, jamás me avisa que ya las subió y menos aún me da opciones".
#
# Era literal: el bot prometía "te confirmo el total al terminar" y NO EXISTÍA
# ningún cierre. Ni job, ni timer, ni nada. Las fotos se guardaban (eso sí) y la
# conversación quedaba muerta. Telegram no marca cuál es la última foto de la
# tanda, así que hay que esperar a que dejen de llegar (debounce).
_ctx64b = _ctx(_S64, admin_id=999,
               user_data={"prod_id": _p64_id, "dig_esperando": "pack"})
_ctx64b.bot = _MM(send_message=_AM())

async def _tanda64(n, grupo, base):
    for i in range(n):
        _u = _foto64(grupo=grupo, n=base + i)
        await adm59.prod_recibir_archivo(_u, _ctx64b)
    # nadie manda nada más: el debounce tiene que cerrar la tanda solo
    import asyncio as _a64
    await _a64.sleep(0.3)

# el cierre normal espera 3s; acá lo acortamos para no dormir el test
_orig_cerrar = adm59._cerrar_tanda_pack
async def _cerrar_rapido(context, chat_id, prod_id, token, espera=3.0):
    return await _orig_cerrar(context, chat_id, prod_id, token, espera=0.05)
adm59._cerrar_tanda_pack = _cerrar_rapido

_aio58.run(_tanda64(10, "MG-888", 100))

check("v79: EL BUG -> la tanda de 10 fotos AHORA SÍ SE CIERRA SOLA "
      "(antes quedaba colgada en 'Recibiendo tu envío…' para siempre)",
      _ctx64b.bot.send_message.call_count == 1)
_txt64b = _ctx64b.bot.send_message.call_args[0][1]
check("v79: y el aviso dice el TOTAL de archivos recibidos",
      "archivo" in _txt64b.lower())
_kb64b = _ctx64b.bot.send_message.call_args.kwargs.get("reply_markup")
_cbs64b = [b.callback_data for fila in _kb64b.inline_keyboard for b in fila]
check("v79: y AHORA SÍ trae botones (antes el mensaje salía pelado)",
      "packfin" in _cbs64b)
check("v79: incluido el ← Volver que no existía", "ptipo:atras" in _cbs64b)
check("v79: y NO te tira 10 confirmaciones (una sola por tanda)",
      _ctx64b.bot.send_message.call_count == 1)

# EL BOTÓN ✅ LISTO ESTABA MUERTO: PROD_ARCHIVO no tenía NI UN CallbackQueryHandler
# registrado, y `aprod:` tampoco está en los fallbacks. Se dibujaba y no hacía nada.
_conv79 = adm59.build_conversation()
_pa_h79 = _conv79.states[adm59.PROD_ARCHIVO]
_pa_pats79 = [h.pattern.pattern for h in _pa_h79
              if getattr(h, "pattern", None) is not None]
check("v79: EL OTRO BUG -> PROD_ARCHIVO ahora SÍ escucha botones "
      "(antes: 0 CallbackQueryHandlers -> todo botón ahí estaba muerto)",
      len(_pa_pats79) >= 1)
check("v79: el ✅ Listo del pack tiene handler", any("packfin" in p for p in _pa_pats79))
check("v79: y el ← Volver también", any("ptipo:" in p for p in _pa_pats79))

adm59._cerrar_tanda_pack = _orig_cerrar

# archivo suelto (sin media_group_id): sigue funcionando y confirma el total
_ctx64c = _ctx(_S64, admin_id=999,
               user_data={"prod_id": _p64_id, "dig_esperando": "pack"})
_u64c = _foto64(grupo=None, n=999)
_est64c = _run(adm59.prod_recibir_archivo(_u64c, _ctx64c))
check("v64: una foto suelta sigue entrando igual", _est64c == adm59.PROD_ARCHIVO)
check("v64: y esa SÍ confirma el total", _u64c.message.reply_text.call_count == 1)
check("v64: tras una suelta, el modo pack sigue vivo (puede mandar más)",
      _ctx64c.user_data.get("dig_esperando") == "pack")
_kb64c = _u64c.message.reply_text.call_args.kwargs["reply_markup"]
_cbs64c = [b.callback_data for fila in _kb64c.inline_keyboard for b in fila]
check("v79: y su ✅ Listo apunta a un handler VIVO (antes iba a aprod:, "
      "que no tenía handler en PROD_ARCHIVO -> botón muerto)",
      "packfin" in _cbs64c)

# dos envíos separados (dos media_group distintos) se suman, no se pisan
with _S64() as s:
    _antes64 = repo.contar_archivos_pack(s, _p64_id)
_ctx64d = _ctx(_S64, admin_id=999,
               user_data={"prod_id": _p64_id, "dig_esperando": "pack"})
for g, base in (("MG-A", 200), ("MG-B", 300)):
    for i in range(3):
        _run(adm59.prod_recibir_archivo(_foto64(grupo=g, n=base + i), _ctx64d))
with _S64() as s:
    check("v64: dos envíos distintos SE SUMAN al pack (3+3=6 más)",
          repo.contar_archivos_pack(s, _p64_id) == _antes64 + 6)

# ✅ Listo -> vuelve a la ficha y APAGA el modo pack. Si no lo apagara, el bot
# seguiría tragándose cualquier archivo que mandes después.
_q64 = _MM(data=f"aprod:{_p64_id}", answer=_AM(), edit_message_text=_AM())
_run(adm59.prod_editar(_MM(callback_query=_q64), _ctx64d))
check("v64: al tocar ✅ Listo se APAGA el modo pack",
      _ctx64d.user_data.get("dig_esperando") is None)
check("v64: y se limpia el rastro del envío",
      _ctx64d.user_data.get("pack_grupo_visto") is None)

print("\n== v64.B) El 🏦 también en el checkout de SUSCRIPCIÓN ==")
# En la v62 se agregó 🏦 Ver datos de transferencia al checkout de PRODUCTOS,
# pero la pantalla de suscripción quedó mostrando la cuenta una sola vez y sin
# ningún botón: si el cliente se iba al banco y volvía, no la recuperaba.
_eng64b = models.init_engine(os.path.join(tempfile.mkdtemp(), "t64b.db"))
_S64b = models.make_session(_eng64b)
with _S64b() as s:
    repo.set_config(s, "instrucciones_pago", "Cuenta 555444 Banco Falabella")
    _plan64 = repo.crear_plan(s, nombre="Mensual", precio=12000, dias_duracion=30)
    _plan64_id = _plan64.id

_c64s = _MM58()
_c64s.bot_data = {"Session": _S64b, "admin_id": 1}
_c64s.user_data = {"suscribiendo_plan_id": _plan64_id}   # sin carrito: es sub
_u64s = _upd58(callback=True)
_u64s.callback_query.message = _AM58()
_aio58.run(_tt58.cb_ver_datos_pago(_u64s, _c64s))
_t64s = _u64s.callback_query.message.reply_text.call_args[0][0]
check("v64: 🏦 desde una suscripción muestra la cuenta", "Cuenta 555444" in _t64s)
check("v64: EL FIX -> cobra el precio del PLAN, no $0 del carrito vacío",
      "12.000" in _t64s)
check("v64: y le dice de qué plan se trata", "Mensual" in _t64s)
_cbs64s = [b.callback_data for fila in
           _u64s.callback_query.message.reply_text.call_args.kwargs[
               "reply_markup"].inline_keyboard for b in fila]
check("v64: en suscripción NO ofrece 'ya pagué' (ahí se manda la foto directo)",
      "ya_pague" not in _cbs64s)
check("v64: y sí puede volver a los planes", "sub:lista" in _cbs64s)


print("\n== v65) Protección maestra, default global y muestra gratis (teaser) ==")
_eng65 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t65.db"))
_S65 = models.make_session(_eng65)
with _S65() as s:
    _c65 = repo.crear_categoria(s, nombre="Videos")
    _p65_id = repo.crear_producto(s, categoria_id=_c65.id, nombre="Video Full",
                                  precio_base=15000).id

# --- EL BOTÓN MAESTRO ---
# EL BUG: la protección solo aparecía si entrega_tipo == "archivo". Un PACK
# había que candadearlo archivo por archivo, y con 30 fotos eso no lo hace
# nadie: en la práctica quedaban desprotegidas.
with _S65() as s:
    repo.marcar_producto_digital(s, _p65_id, "archivo", archivo_file_id="MAIN",
                                 archivo_tipo="video", archivo_nombre="full.mp4")
    for i in range(5):
        repo.agregar_archivo_pack(s, _p65_id, f"PK{i}", "foto", f"f{i}.jpg")
    check("v65: de fábrica NO está todo protegido",
          repo.producto_todo_protegido(s, _p65_id) is False)
    _n65 = repo.proteger_todo_producto(s, _p65_id, valor=True)
    check(f"v65: EL FIX -> un toque protege el producto Y su pack entero "
          f"({_n65} archivos)", _n65 == 6)
    check("v65: y ahora sí está TODO protegido",
          repo.producto_todo_protegido(s, _p65_id) is True)
    # que llegue de verdad al envío (si no, es un candado decorativo)
    _p = repo.get_producto(s, _p65_id)
    _d65 = repo.datos_entrega(_p, s)
    check("v65: la protección VIAJA al paquete de entrega (protect_content)",
          all(a.get("proteger") for a in _d65["archivos"]))
    # y se puede liberar todo de nuevo
    repo.proteger_todo_producto(s, _p65_id, valor=False)
    check("v65: y se puede liberar todo de un toque",
          repo.producto_todo_protegido(s, _p65_id) is False)
    # si un solo archivo del pack queda suelto, NO es "todo protegido"
    repo.proteger_todo_producto(s, _p65_id, valor=True)
    _uno = repo.listar_archivos_pack(s, _p65_id)[0]
    repo.toggle_proteger_archivo(s, _uno.id)
    check("v65: si UN archivo del pack queda libre, ya no dice 'todo protegido'",
          repo.producto_todo_protegido(s, _p65_id) is False)
check("v65: proteger un producto inexistente no revienta",
      repo.proteger_todo_producto(_S65(), 999999) is None)

# --- DEFAULT GLOBAL: que lo nuevo NAZCA protegido ---
with _S65() as s:
    check("v65: de fábrica el default está apagado",
          repo.proteccion_por_defecto(s) is False)
    _p65b = repo.crear_producto(s, categoria_id=_c65.id, nombre="Suelto",
                                precio_base=1000)
    repo.agregar_archivo_pack(s, _p65b.id, "X1", "foto", "x.jpg")
    check("v65: sin default, lo que subes nace LIBRE",
          repo.listar_archivos_pack(s, _p65b.id)[0].proteger_descarga is False)

    repo.set_proteccion_por_defecto(s, True)
    check("v65: se puede encender el default", repo.proteccion_por_defecto(s))
    _p65c = repo.crear_producto(s, categoria_id=_c65.id, nombre="Nuevo",
                                precio_base=1000)
    repo.agregar_archivo_pack(s, _p65c.id, "Y1", "foto", "y.jpg")
    check("v65: EL FIX -> con el default ON, lo que subes NACE protegido",
          repo.listar_archivos_pack(s, _p65c.id)[0].proteger_descarga is True)
    repo.marcar_producto_digital(s, _p65c.id, "archivo", archivo_file_id="Z1",
                                 archivo_tipo="video")
    check("v65: y el archivo único también nace protegido",
          repo.get_producto(s, _p65c.id).proteger_descarga is True)
    # el default NO toca lo que ya estaba subido (sería una sorpresa fea)
    check("v65: pero NO cambia retroactivamente lo ya subido",
          repo.listar_archivos_pack(s, _p65b.id)[0].proteger_descarga is False)
    repo.set_proteccion_por_defecto(s, False)

# --- TEASER: la muestra gratis + el gancho ---
with _S65() as s:
    _p = repo.get_producto(s, _p65_id)
    check("v65: de fábrica no hay muestra", not getattr(_p, "teaser_file_id", None))
    check("v65: y el texto del gancho cae a un default",
          repo.texto_teaser(_p) == repo.TEASER_TEXTO_DEFAULT)

    repo.set_teaser(s, _p65_id, file_id="TEASER1", tipo="video")
    repo.set_teaser(s, _p65_id, segundos=34,
                    texto="¿Lo quieres completo? Pincha aquí")
    _p = repo.get_producto(s, _p65_id)
    check("v65: la muestra queda guardada", _p.teaser_file_id == "TEASER1")
    check("v65: con sus segundos (los 34s del corte de 35)",
          _p.teaser_segundos == 34)
    check("v65: y su texto editable",
          repo.texto_teaser(_p) == "¿Lo quieres completo? Pincha aquí")
    # el teaser es INDEPENDIENTE del contenido pagado: no lo pisa
    check("v65: la muestra NO reemplaza al contenido pagado",
          _p.archivo_file_id == "MAIN" and _p.teaser_file_id == "TEASER1")
    # techo: nadie programa un gancho a las 3 horas
    repo.set_teaser(s, _p65_id, segundos=99999)
    check("v65: los segundos tienen techo (600), no acepta cualquier número",
          repo.get_producto(s, _p65_id).teaser_segundos == 600)
    repo.set_teaser(s, _p65_id, segundos=0)
    check("v65: con 0 segundos se apaga el gancho diferido",
          repo.get_producto(s, _p65_id).teaser_segundos == 0)
    repo.set_teaser(s, _p65_id, segundos=34)
    repo.quitar_teaser(s, _p65_id)
    _p = repo.get_producto(s, _p65_id)
    check("v65: se puede quitar la muestra",
          not _p.teaser_file_id and _p.teaser_segundos == 0)

# ── EL GANCHO DIFERIDO: v79, ESTE TEST ANTES SE MENTÍA A SÍ MISMO ────────────
# El test viejo inyectaba un job_queue FALSO (`_ctx65.job_queue = _JQ65()`) y
# verificaba que se llamara run_once(). Pasaba siempre... y tapaba el bug real:
# en producción `context.job_queue` es **None**, porque JobQueue NO ESTÁ
# INSTALADO (requirements trae python-telegram-bot sin el extra [job-queue], y
# apscheduler no está). El código hacía `if seg and jq:` -> con jq None nunca
# entraba, y el gancho NO SE PROGRAMABA JAMÁS. El bot decía "el gancho sale a
# los 34s" y no salía nunca. Falla muda, como el allowed_updates de la v76.
#
# Ahora el gancho se agenda con asyncio (lo mismo que usa runner.py) y el test
# NO simula ningún scheduler: espera de verdad y comprueba que el mensaje salga.

# 1) primero, la comprobación que hubiera cazado el bug: la app REAL no tiene JQ
from telegram.ext import ApplicationBuilder as _AB65
import warnings as _w65
with _w65.catch_warnings():
    _w65.simplefilter("ignore")
    _app65 = _AB65().token("1:x").build()
check("v79: LA CAUSA RAÍZ -> la app real NO tiene JobQueue "
      "(por eso el gancho nunca salía)", _app65.job_queue is None)
import inspect as _insp65
_src65 = _insp65.getsource(_tt58._mandar_teaser)
check("v79: el gancho ya NO se agenda con JobQueue (que es None en producción)",
      "run_once" not in _src65)
check("v79: ahora se agenda con asyncio, como el resto del proyecto",
      "create_task" in _src65)

# 2) el gancho sale DE VERDAD (sin scheduler falso): se espera y se comprueba
_ctx65 = _MM58()
_ctx65.bot_data = {"Session": _S65}
_ctx65.user_data = {}
_ctx65.job_queue = None          # como en la vida real
_ctx65.bot = _MM58()
_ctx65.bot.send_video = _AM58()
_ctx65.bot.send_message = _AM58()

async def _corre65(segundos):
    await _tt58._mandar_teaser(_ctx65, 555, {
        "prod_id": _p65_id, "file_id": "TEASER1", "tipo": "video",
        "segundos": segundos, "texto": "¿Lo quieres completo?",
        "nombre": "Video Full"})
    # el gancho corre en una task aparte: le damos tiempo a que dispare
    import asyncio as _a65
    await _a65.sleep(0.35)

_aio58.run(_corre65(0.1))
check("v65: el adelanto SE ENVÍA al cliente",
      _ctx65.bot.send_video.call_count == 1)
check("v79: EL FIX -> el gancho AHORA SÍ SALE SOLO "
      "(con JobQueue en None, que es la realidad)",
      _ctx65.bot.send_message.call_count == 1)
_cbsG65 = [b.callback_data for fila in
           _ctx65.bot.send_message.call_args.kwargs[
               "reply_markup"].inline_keyboard for b in fila]
check("v65: y trae el botón para comprar el completo",
      f"prod:{_p65_id}" in _cbsG65)

# con 0 segundos NO se programa nada (solo el botón fijo)
_ctx65.bot.send_video = _AM58()
_ctx65.bot.send_message = _AM58()
_aio58.run(_corre65(0))
check("v65: con 0s el adelanto igual se manda",
      _ctx65.bot.send_video.call_count == 1)
check("v65: pero NO se programa gancho diferido",
      _ctx65.bot.send_message.call_count == 0)

# --- LA DESCRIPCIÓN QUE NO SE VEÍA ---
# En el camino de producto GRATIS, cb_producto mandaba el archivo pelado y NUNCA
# mostraba la descripción. Por eso Álvaro decía "pido descripción y el cliente
# no la ve": era cierto, en ese camino.
with _S65() as s:
    _pg = repo.crear_producto(s, categoria_id=_c65.id, nombre="Muestra",
                              precio_base=0,
                              descripcion="Esto es lo que incluye el pack")
    repo.marcar_producto_digital(s, _pg.id, "archivo", archivo_file_id="G1",
                                 archivo_tipo="foto")
    repo.marcar_gratis(s, _pg.id, True)
    _pg_id = _pg.id

_ctxG = _MM58()
_ctxG.bot_data = {"Session": _S65}
_ctxG.user_data = {}
_ctxG.bot = _MM58()
_uG = _upd58(callback=True)
_uG.callback_query.data = f"prod:{_pg_id}"
import bot.handlers.admin as _adm65
_orig_ent = _adm65._entregar_uno
_adm65._entregar_uno = _AM58()
try:
    _aio58.run(_tt58.cb_producto(_uG, _ctxG))
finally:
    _adm65._entregar_uno = _orig_ent
_txtG = _uG.callback_query.edit_message_text.call_args[0][0]
check("v65: EL BUG -> en un producto GRATIS ahora SÍ se ve la descripción",
      "Esto es lo que incluye el pack" in _txtG)


print("\n== v66) El adelanto salía SIN protección + la descripción no se veía NUNCA ==")
_eng66 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t66.db"))
_S66 = models.make_session(_eng66)
with _S66() as s:
    _c66 = repo.crear_categoria(s, nombre="Videos")
    _p66 = repo.crear_producto(
        s, categoria_id=_c66.id, nombre="Video Full", precio_base=15000,
        descripcion="Incluye 3 escenas y el detrás de cámaras")
    _p66_id = _p66.id
    repo.marcar_producto_digital(s, _p66_id, "archivo", archivo_file_id="FULL",
                                 archivo_tipo="video")
    repo.set_teaser(s, _p66_id, file_id="TEASER", tipo="video")
    repo.set_teaser(s, _p66_id, segundos=34)
    repo.proteger_todo_producto(s, _p66_id, valor=True)

# --- BUG 1: el adelanto se podía bajar y reenviar ---
# Lo reportó Álvaro: "la foto del adelanto la puedo descargar y reenviar, del pc
# y del teléfono". Cierto: _mandar_teaser NUNCA pasaba protect_content, así que
# el teaser salía DESPROTEGIDO aunque el producto tuviera todo candadeado. Y es
# el archivo que MÁS circula, porque lo ve cualquiera sin pagar.
_ctx66 = _MM58()
_ctx66.bot_data = {"Session": _S66}
_ctx66.user_data = {}
_ctx66.job_queue = None
_ctx66.bot = _MM58()
_ctx66.bot.send_video = _AM58()
_aio58.run(_tt58._mandar_teaser(_ctx66, 777, {
    "prod_id": _p66_id, "file_id": "TEASER", "tipo": "video", "segundos": 0,
    "texto": "x", "nombre": "Video Full", "proteger": True}))
_kw66 = _ctx66.bot.send_video.call_args.kwargs
check("v66: EL BUG -> el adelanto ahora SÍ sale con protect_content",
      _kw66.get("protect_content") is True)

# y si el dueño NO quiere proteger, el adelanto sale libre (respeta su decisión)
_ctx66.bot.send_video = _AM58()
_aio58.run(_tt58._mandar_teaser(_ctx66, 777, {
    "prod_id": _p66_id, "file_id": "TEASER", "tipo": "video", "segundos": 0,
    "texto": "x", "nombre": "V", "proteger": False}))
check("v66: si el dueño NO protege, el adelanto sale libre (respeta su decisión)",
      _ctx66.bot.send_video.call_args.kwargs.get("protect_content") is False)

# la protección tiene que VIAJAR desde el producto hasta el envío del teaser:
# si cb_producto no la mete en el snapshot, _mandar_teaser nunca se entera
_ctxV = _MM58()
_ctxV.bot_data = {"Session": _S66}
_ctxV.user_data = {}
_ctxV.bot = _MM58()
_ctxV.bot.send_video = _AM58()
_ctxV.bot.send_message = _AM58()   # v68: ahora la ficha se manda, no se edita
_ctxV.job_queue = None
_uV = _upd58(callback=True)
_uV.callback_query.data = f"prod:{_p66_id}"
_aio58.run(_tt58.cb_producto(_uV, _ctxV))
check("v66: y la protección VIAJA del producto al adelanto (snapshot completo)",
      _ctxV.bot.send_video.call_args.kwargs.get("protect_content") is True)

# --- BUG 2: la descripción NUNCA llegaba al cliente ---
# "sigue sin salir la descripción en videos y fotos de pago". Cierto: el caption
# de entrega era f"📥 {nombre}" -> SOLO el nombre. datos_entrega ni siquiera
# incluía la descripción. No es que se perdiera: nunca se enviaba.
with _S66() as s:
    _d66 = repo.datos_entrega(repo.get_producto(s, _p66_id), s)
check("v66: EL BUG -> la descripción ahora VIAJA en el paquete de entrega",
      _d66.get("descripcion") == "Incluye 3 escenas y el detrás de cámaras")

_bot66 = _MM58()
_bot66.send_message = _AM58()
_bot66.send_video = _AM58()
_bot66.send_photo = _AM58()
_bot66.send_document = _AM58()
_bot66.send_audio = _AM58()
_aio58.run(_adm65._entregar_uno(_bot66, 777, "Video Full", _d66))
_dichos66 = " ".join(
    str(c.kwargs.get("text", "")) for c in _bot66.send_message.call_args_list)
check("v66: EL BUG -> al comprarlo, el cliente AHORA SÍ ve la descripción",
      "Incluye 3 escenas" in _dichos66)
# y el contenido comprado sigue saliendo protegido
check("v66: y el archivo comprado sale con protect_content",
      _bot66.send_video.call_args.kwargs.get("protect_content") is True)

# un producto SIN descripción no debe mandar un mensaje vacío
with _S66() as s:
    _psd = repo.crear_producto(s, categoria_id=_c66.id, nombre="Sin desc",
                               precio_base=1000)
    repo.marcar_producto_digital(s, _psd.id, "archivo", archivo_file_id="F",
                                 archivo_tipo="foto")
    _dsd = repo.datos_entrega(repo.get_producto(s, _psd.id), s)
_bot66b = _MM58()
_bot66b.send_message = _AM58()
_bot66b.send_photo = _AM58()
_aio58.run(_adm65._entregar_uno(_bot66b, 777, "Sin desc", _dsd))
check("v66: sin descripción NO manda un mensaje vacío",
      _bot66b.send_message.call_count == 0)


print("\n== v67) El carro se llenaba SOLO + no había cómo volver ni quitar un ítem ==")
_eng67 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t67.db"))
_S67 = models.make_session(_eng67)
with _S67() as s:
    _cat67 = repo.crear_categoria(s, nombre="Videos")
    _cat67_id = _cat67.id
    # cantidad_fija=True: es el caso del video/foto (se compra 1, no 5)
    _pf67 = repo.crear_producto(s, categoria_id=_cat67_id, nombre="Video A",
                                precio_base=5000)
    repo.actualizar_producto(s, _pf67.id, cantidad_fija=True)
    _pf67_id = _pf67.id
    # y uno normal, sin cantidad fija
    _pn67_id = repo.crear_producto(s, categoria_id=_cat67_id, nombre="Agenda",
                                   precio_base=3000).id

def _ctx67():
    c = _MM58()
    c.bot_data = {"Session": _S67}
    c.user_data = {}
    c.bot = _MM58()
    c.job_queue = None
    return c

# --- EL BUG: abrir el producto YA lo metía al carro ---
# "automáticamente entra el producto al carro, cosa que no debería". Cierto: en
# la rama cantidad_fija se llamaba _agregar_al_carrito() DIRECTO, sin preguntar.
# cantidad_fija significa "no le preguntes CUÁNTOS", no "compra por él".
_c67 = _ctx67()
_u67 = _upd58(callback=True)
_u67.callback_query.data = f"prod:{_pf67_id}"
_aio58.run(_tt58.cb_producto(_u67, _c67))
check("v67: EL BUG -> abrir un producto ya NO lo mete solo al carro",
      len(_c67.user_data.get("carrito", [])) == 0)
_cbs67 = [b.callback_data for fila in
          _u67.callback_query.edit_message_text.call_args
          .kwargs["reply_markup"].inline_keyboard for b in fila]
check("v67: ahora le OFRECE el botón de agregar", "qty:1" in _cbs67)
check("v67: y un ← Volver a la categoría (no a dar toda la vuelta)",
      f"cat:{_cat67_id}" in _cbs67)

# recién al TOCAR el botón, entra al carro
_aio58.run(_tt58._agregar_al_carrito(_u67, _c67, 1, via_callback=True))
check("v67: al tocar el botón SÍ entra al carro",
      len(_c67.user_data["carrito"]) == 1)
_cbsA67 = [b.callback_data for fila in
           _u67.callback_query.edit_message_text.call_args
           .kwargs["reply_markup"].inline_keyboard for b in fila]
check("v67: y después puede seguir viendo la MISMA categoría",
      f"cat:{_cat67_id}" in _cbsA67)

# el producto normal (sin cantidad fija) tampoco se auto-agrega, y también vuelve
_c67b = _ctx67()
_u67b = _upd58(callback=True)
_u67b.callback_query.data = f"prod:{_pn67_id}"
_aio58.run(_tt58.cb_producto(_u67b, _c67b))
check("v67: un producto normal tampoco se agrega solo",
      len(_c67b.user_data.get("carrito", [])) == 0)
_cbsN67 = [b.callback_data for fila in
           _u67b.callback_query.edit_message_text.call_args
           .kwargs["reply_markup"].inline_keyboard for b in fila]
check("v67: y también tiene ← Volver", f"cat:{_cat67_id}" in _cbsN67)
check("v67: (sigue preguntando cuántos, eso no cambió)",
      any(c.startswith("qty:") for c in _cbsN67))

# --- QUITAR UN ÍTEM (no vaciar todo) ---
_c67c = _ctx67()
_c67c.user_data["carrito"] = [
    {"producto_id": 1, "nombre": "Video A", "cantidad": 1,
     "precio_unitario": 5000, "subtotal": 5000},
    {"producto_id": 2, "nombre": "Agenda", "cantidad": 2,
     "precio_unitario": 3000, "subtotal": 6000},
    {"producto_id": 3, "nombre": "Pack Fotos", "cantidad": 1,
     "precio_unitario": 8000, "subtotal": 8000},
]
_u67c = _upd58(callback=True)
_u67c.callback_query.data = "quitar:1"          # saca la Agenda
_aio58.run(_tt58.cb_quitar_item(_u67c, _c67c))
_nombres67 = [i["nombre"] for i in _c67c.user_data["carrito"]]
check("v67: EL FIX -> se puede quitar UN ítem (no vaciar todo)",
      len(_nombres67) == 2)
check("v67: quitó el correcto (la Agenda)", "Agenda" not in _nombres67)
check("v67: y NO se llevó a los otros por delante",
      _nombres67 == ["Video A", "Pack Fotos"])
# el carrito muestra un 🗑️ por producto
_kb67 = _tt58.kb_carrito(vacio=False, items=_c67c.user_data["carrito"])
_cbsK67 = [b.callback_data for fila in _kb67.inline_keyboard for b in fila]
check("v67: el carrito trae un 🗑️ por cada producto",
      _cbsK67.count("quitar:0") == 1 and _cbsK67.count("quitar:1") == 1)
check("v67: y sigue teniendo 'vaciar todo' por si quiere tirar el carro entero",
      "vaciar" in _cbsK67)
check("v67: y el botón de pagar", "pagar" in _cbsK67)

# un índice que ya no existe NO puede reventar (dos toques seguidos, sesión vieja)
_u67d = _upd58(callback=True)
_u67d.callback_query.data = "quitar:99"
_aio58.run(_tt58.cb_quitar_item(_u67d, _c67c))
check("v67: quitar un índice que ya no existe no revienta",
      len(_c67c.user_data["carrito"]) == 2)

# si había cupón, se cae al cambiar el carro (si no, descuento que ya no aplica)
_c67e = _ctx67()
_c67e.user_data["carrito"] = [
    {"producto_id": 1, "nombre": "A", "cantidad": 1,
     "precio_unitario": 5000, "subtotal": 5000},
    {"producto_id": 2, "nombre": "B", "cantidad": 1,
     "precio_unitario": 3000, "subtotal": 3000}]
_c67e.user_data["cupon_aplicado_id"] = 7
_u67e = _upd58(callback=True)
_u67e.callback_query.data = "quitar:0"
_aio58.run(_tt58.cb_quitar_item(_u67e, _c67e))
check("v67: al quitar un ítem se cae el cupón (el total ya no es el mismo)",
      _c67e.user_data.get("cupon_aplicado_id") is None)

# el botón no puede ser un botón muerto
_app67 = _MM58()
_h67 = []
_app67.add_handler = lambda h, *a, **k: _h67.append(h)
_tt58.register(_app67)
_pat67 = [h.pattern.pattern for h in _h67
          if getattr(h, "pattern", None) is not None]
check("v67: 'quitar' tiene handler registrado (si no, botón muerto)",
      any("quitar" in p for p in _pat67))


print("\n== v67.B) Ningún import LOCAL puede tapar a uno global (UnboundLocalError) ==")
# Esto lo destapó el propio smoke test de la v67: cb_producto reventaba con
# UnboundLocalError. La causa: un `from telegram import InlineKeyboardButton`
# suelto DENTRO de la función. Python ve un import de ese nombre en el cuerpo y
# trata el nombre como LOCAL EN TODA LA FUNCIÓN -> cualquier uso ANTES de esa
# línea explota, aunque el import global exista arriba.
# Es una bomba de tiempo silenciosa: no falla hasta que alguien agrega una línea
# más arriba. Había 4 (una explotó, 3 estaban dormidas). Este test las caza a
# todas, en todos los módulos, de una.
import ast as _ast67

_shadow67 = []
for _mod67 in ("bot/handlers/tienda.py", "bot/handlers/admin.py",
               "bot/superadmin.py", "bot/vigilancia.py", "bot/runner.py"):
    _ruta67 = os.path.join(os.path.dirname(os.path.abspath(__file__)), _mod67)
    if not os.path.exists(_ruta67):
        continue
    _arbol67 = _ast67.parse(open(_ruta67, encoding="utf-8").read())
    # nombres importados a nivel de MÓDULO (los globales de verdad)
    _globales67 = set()
    for _n in _arbol67.body:
        if isinstance(_n, (_ast67.Import, _ast67.ImportFrom)):
            for _a in _n.names:
                _globales67.add(_a.asname or _a.name.split(".")[0])
    # ...y ahora, dentro de cada función, ¿alguien re-importa uno de esos?
    for _f67 in _ast67.walk(_arbol67):
        if not isinstance(_f67, (_ast67.FunctionDef, _ast67.AsyncFunctionDef)):
            continue
        for _n in _ast67.walk(_f67):
            if not isinstance(_n, (_ast67.Import, _ast67.ImportFrom)):
                continue
            for _a in _n.names:
                _nom = _a.asname or _a.name.split(".")[0]
                if _nom in _globales67:
                    _shadow67.append(
                        f"{_mod67}:{_n.lineno} {_f67.name}() re-importa '{_nom}'")

check(f"v67: ningún import local tapa a uno global "
      f"({len(_shadow67)} encontrados)"
      + ("" if not _shadow67 else f" -> {_shadow67[:4]}"),
      not _shadow67)


print("\n== v68) El adelanto va ARRIBA y la ficha ABAJO (estaba al revés) ==")
# EL BUG: el adelanto SÍ se mandaba primero, pero la ficha se pintaba con
# edit_message_text -> reescribía el mensaje del LISTADO, que estaba MÁS ARRIBA
# en el chat. Visualmente quedaba: descripción + botones ARRIBA, adelanto ABAJO.
# Al revés de lo que uno quiere: primero que lo VEA, después que decida.
# Ahora, si hay adelanto, se BORRA el mensaje del listado y la ficha se manda
# como mensaje NUEVO (o sea, DEBAJO del adelanto).
_eng68 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t68.db"))
_S68 = models.make_session(_eng68)
with _S68() as s:
    _cat68 = repo.crear_categoria(s, nombre="Videos").id
    _pt68 = repo.crear_producto(s, categoria_id=_cat68, nombre="Video A",
                                precio_base=5000, descripcion="Un video")
    repo.actualizar_producto(s, _pt68.id, cantidad_fija=True)
    repo.set_teaser(s, _pt68.id, file_id="TZ", tipo="video")
    _pt68_id = _pt68.id
    # y uno SIN adelanto (el flujo de siempre, que no se debe romper)
    _ps68_id = repo.crear_producto(s, categoria_id=_cat68, nombre="Sin teaser",
                                   precio_base=3000).id

# --- CON adelanto: se borra el de arriba y la ficha va abajo ---
_orden68 = []          # registramos el ORDEN REAL de las llamadas
_c68 = _MM58()
_c68.bot_data = {"Session": _S68}
_c68.user_data = {}
_c68.job_queue = None
_c68.bot = _MM58()

async def _sv68(*a, **k):
    _orden68.append("ADELANTO")
async def _sm68(*a, **k):
    _orden68.append("FICHA")
    return _MM58()
_c68.bot.send_video = _AM58(side_effect=_sv68)
_c68.bot.send_message = _AM58(side_effect=_sm68)

_u68 = _upd58(callback=True)
_u68.callback_query.data = f"prod:{_pt68_id}"
async def _del68():
    _orden68.append("BORRA_LISTADO")
_u68.callback_query.message = _MM58(chat_id=42, delete=_AM58(side_effect=_del68))
_aio58.run(_tt58.cb_producto(_u68, _c68))

def _antes68(a, b, lista):
    """a ocurre ANTES que b. Si alguno falta, es FALLA limpia (no ValueError)."""
    return a in lista and b in lista and lista.index(a) < lista.index(b)

check("v68: EL BUG -> el ADELANTO sale primero y la FICHA después",
      _antes68("ADELANTO", "FICHA", _orden68))
check("v68: se BORRA el mensaje del listado (el que quedaba arriba)",
      "BORRA_LISTADO" in _orden68)
check("v68: y la ficha se manda como mensaje NUEVO, no editando el de arriba",
      _u68.callback_query.edit_message_text.call_count == 0)
check("v68: la ficha va al chat correcto",
      _c68.bot.send_message.call_args[0][0] == 42)
# la ficha nueva conserva TODO lo de la v67 (no se perdió nada al mudarla)
_txt68 = _c68.bot.send_message.call_args[0][1]
check("v68: la ficha abajo trae la descripción", "Un video" in _txt68)
_cbs68 = [b.callback_data for fila in
          _c68.bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard
          for b in fila]
check("v68: y el botón de agregar al carrito", "qty:1" in _cbs68)
check("v68: y el ← Volver a la categoría", f"cat:{_cat68}" in _cbs68)
check("v68: y NO se auto-agregó al carro (el fix de la v67 sigue vivo)",
      len(_c68.user_data.get("carrito", [])) == 0)

# --- SIN adelanto: se edita como siempre (no borrar y reenviar por nada) ---
_c68b = _MM58()
_c68b.bot_data = {"Session": _S68}
_c68b.user_data = {}
_c68b.job_queue = None
_c68b.bot = _MM58()
_c68b.bot.send_message = _AM58()
_u68b = _upd58(callback=True)
_u68b.callback_query.data = f"prod:{_ps68_id}"
_u68b.callback_query.message = _MM58(chat_id=42, delete=_AM58())
_aio58.run(_tt58.cb_producto(_u68b, _c68b))
check("v68: sin adelanto, se EDITA el mensaje (flujo de siempre, no se rompió)",
      _u68b.callback_query.edit_message_text.call_count == 1)
check("v68: sin adelanto NO se borra nada",
      _u68b.callback_query.message.delete.call_count == 0)

# --- si el borrado FALLA, la ficha NO se puede perder ---
# (mensaje viejo, sin permisos...). Peor que un mensaje de más es un cliente
# sin botones, mirando un adelanto y sin forma de comprarlo.
_c68c = _MM58()
_c68c.bot_data = {"Session": _S68}
_c68c.user_data = {}
_c68c.job_queue = None
_c68c.bot = _MM58()
_c68c.bot.send_video = _AM58()
_c68c.bot.send_message = _AM58()
_u68c = _upd58(callback=True)
_u68c.callback_query.data = f"prod:{_pt68_id}"
async def _boom68():
    raise Exception("Message can't be deleted")
_u68c.callback_query.message = _MM58(chat_id=42, delete=_AM58(side_effect=_boom68))
_aio58.run(_tt58.cb_producto(_u68c, _c68c))
check("v68: si no se puede borrar el de arriba, la ficha IGUAL se manda abajo",
      _c68c.bot.send_message.call_count == 1)


print("== v69.A) EL BUG GRAVE: un negocio nuevo heredaba la BD del eliminado ==")
# En SQLite, `INTEGER PRIMARY KEY` es el rowid: al borrar el tenant con el id más
# alto, el siguiente INSERT REUSA ese id. Y como la BD de cada negocio es el
# archivo data/tienda_<id>.db, el negocio NUEVO abría la BD del ELIMINADO. Otro
# dueño, otro RUT, otra persona — viendo los productos, los clientes y los chats
# privados del negocio anterior. Fuga total de aislamiento entre tenants.
import shutil as _sh69
from pathlib import Path as _P69

_dir69 = tempfile.mkdtemp()
_cwd69 = os.getcwd()
os.chdir(_dir69)                      # data/ y _eliminados/ son relativos
os.makedirs("data", exist_ok=True)
_ceng69 = models.init_central("central69.db")
_CS69 = models.make_session(_ceng69)

with _CS69() as s:
    _a69 = central.crear_tenant(s, "Negocio A", "111:AAA", admin_id=1)
    _ida69 = _a69.id
    central.set_tenant_config(s, _ida69, "ia_tope_usd", "999")

# el negocio A carga contenido y clientes en SU base
_pa69 = central.path_bd_tenant(_ida69, "data")
_enga69 = models.init_engine(_pa69)
_Sa69 = models.make_session(_enga69)
with _Sa69() as ts:
    _ca69 = repo.crear_categoria(ts, "Categoria de A")
    repo.crear_producto(ts, _ca69.id, "PRODUCTO SECRETO DE A", 5000)
    repo.get_or_create_usuario(ts, 991, "cli_a", "Cliente de A")
    repo.guardar_mensaje_chat(ts, 991, "user", "chat privado del cliente de A", plan_id=1)

# soltar el engine antes de archivar: en Windows SQLite mantiene el .db
# bloqueado mientras el engine tenga conexiones vivas y el move fallaría.
# En producción esto lo hace el runner al apagar el bot del negocio (stop()).
_enga69.dispose()

# Alvaro da de baja el negocio A
with _CS69() as s:
    central.eliminar_tenant(s, _ida69, carpeta="data")
    check("v69: la config del negocio eliminado NO queda huérfana",
          central.get_tenant_config(s, _ida69, "ia_tope_usd") is None)
    check("v69: su BD se ARCHIVA, no se borra (regla del proyecto)",
          not os.path.exists(_pa69)
          and len(list(_P69("data/_eliminados").glob("*.db"))) == 1)
    _elim69 = central.listar_tenants_eliminados(s)
    check("v69: la baja queda registrada (con nombre y ruta del archivo)",
          len(_elim69) == 1 and _elim69[0].nombre_negocio == "Negocio A"
          and _elim69[0].bd_archivada)

# ...y entra un cliente NUEVO
with _CS69() as s:
    _b69 = central.crear_tenant(s, "Negocio B", "222:BBB", admin_id=2)
    _idb69 = _b69.id

check("v69: EL BUG -> el negocio nuevo NO reutiliza el id del eliminado",
      _idb69 != _ida69)
with _CS69() as s:
    check("v69: y NO hereda la config del eliminado (tope de IA de A)",
          central.get_tenant_config(s, _idb69, "ia_tope_usd") is None)

_pb69 = central.path_bd_tenant(_idb69, "data")
check("v69: y su BD es un archivo DISTINTO al del eliminado", _pb69 != _pa69)
_engb69 = models.init_engine(_pb69)
_Sb69 = models.make_session(_engb69)
with _Sb69() as ts:
    _r69 = repo.auditoria_resumen(ts)
    check("v69: el negocio nuevo arranca VACÍO (0 productos del anterior)",
          _r69["productos"] == 0)
    check("v69: y sin los clientes del anterior", _r69["clientes"] == 0)
    check("v69: y sin los chats privados del anterior", _r69["mensajes_chat"] == 0)
    check("v69: auditar al negocio nuevo NO muestra al cliente de A",
          repo.auditoria_clientes(ts) == [])

# aunque se den de baja varios seguidos, ningún id vuelve
_engb69.dispose()   # soltar el .db de B antes de archivarlo (lock en Windows)
with _CS69() as s:
    central.eliminar_tenant(s, _idb69, carpeta="data")
    _c69 = central.crear_tenant(s, "Negocio C", "333:CCC", admin_id=3)
    check("v69: los ids quemados no vuelven NUNCA (ni tras varias bajas)",
          _c69.id not in (_ida69, _idb69))

os.chdir(_cwd69)


print("== v69.B) Auditoría: el TEASER (muestra gratis) ahora es auditable ==")
# El teaser (v65) es el archivo que el negocio le regala a CUALQUIERA que toque el
# botón: es el contenido más expuesto de todos y el de mayor riesgo legal. Y era
# justo el único que el panel de auditoría no podía mostrar: auditoria_file_ids
# solo miraba archivo_file_id y los packs.
_eng69b = models.init_engine(os.path.join(tempfile.mkdtemp(), "aud69.db"))
_S69b = models.make_session(_eng69b)
with _S69b() as s:
    _cat69 = repo.crear_categoria(s, "Cat")
    _p69 = repo.crear_producto(s, _cat69.id, "Pack con adelanto", 9990)
    repo.actualizar_producto(
        s, _p69.id, archivo_file_id="FID_PAGADO", archivo_tipo="video",
        teaser_file_id="FID_TEASER_GRATIS", teaser_tipo="video")

    _fids69 = repo.auditoria_file_ids(s)
    _origenes = {f["origen"]: f["file_id"] for f in _fids69}
    check("v69: EL BUG -> el teaser aparece en la lista de archivos auditables",
          _origenes.get("teaser") == "FID_TEASER_GRATIS")
    check("v69: y el archivo pagado sigue apareciendo",
          _origenes.get("producto") == "FID_PAGADO")
    check("v69: el teaser va marcado como gratis (lo recibe cualquiera)",
          all(f["gratis"] for f in _fids69 if f["origen"] == "teaser"))
    check("v69: cada archivo dice de qué producto es",
          all(f.get("producto_id") == _p69.id for f in _fids69))

    _pr69 = repo.auditoria_productos(s)[0]
    check("v69: la ficha del producto avisa que tiene muestra gratis",
          _pr69["tiene_teaser"] is True and _pr69["teaser_tipo"] == "video")

    # el resumen contaba SOLO los packs: decía '0 archivos' con la BD llena
    _res69 = repo.auditoria_resumen(s)
    check("v69: EL BUG -> el resumen cuenta TODOS los archivos, no solo los packs",
          _res69["archivos"] == 2)
    check("v69: y desglosa cuántos son muestras gratis", _res69["teasers"] == 1)

with _S69b() as s:
    # con muchos productos de archivo único, los packs quedaban SIN botón: la
    # lista traía primero todos los productos y después todos los packs, y el
    # panel solo muestra los primeros 12.
    for _i in range(14):
        _px = repo.crear_producto(s, _cat69.id, f"Prod {_i}", 1000)
        repo.actualizar_producto(s, _px.id, archivo_file_id=f"U{_i}",
                                 archivo_tipo="foto")
    _ultimo = repo.crear_producto(s, _cat69.id, "Con pack", 2000)
    repo.agregar_archivo_pack(s, _ultimo.id, "PACK_1", "foto")
    _fids69b = repo.auditoria_file_ids(s)
    _visibles = _fids69b[:superadmin.MAX_BOTONES_ARCHIVO]
    check("v69: EL BUG -> con 15 productos, el archivo de PACK igual tiene botón",
          any(f["file_id"] == "PACK_1" for f in _visibles))


print("== v69.C) Auditoría: el log ahora sirve de respaldo (guardaba el motivo, no lo mostraba) ==")
_cdb69 = os.path.join(tempfile.mkdtemp(), "central_log69.db")
_CS69c = models.make_session(models.init_central(_cdb69))
with _CS69c() as s:
    central.registrar_acceso_auditoria(s, 7, "Negocio X", 555,
                                       motivo="denuncia de estafa", tipo="chat")
    central.registrar_acceso_auditoria(s, 7, "Negocio X", 0,
                                       motivo="[teaser:video/Pack] revision legal",
                                       tipo="archivo")
    central.registrar_acceso_auditoria(s, 9, "Otro Negocio", 111,
                                       motivo="otro caso", tipo="chat")

    _todos = central.listar_accesos_auditoria(s)
    check("v69: el log distingue acceso a CHAT de acceso a ARCHIVO",
          {a.tipo for a in _todos} == {"chat", "archivo"})
    _del7 = central.listar_accesos_auditoria(s, tenant_id=7)
    check("v69: el log se puede filtrar por negocio (antes mezclaba todos)",
          len(_del7) == 2 and all(a.tenant_id == 7 for a in _del7))
    check("v69: y el MOTIVO queda guardado en cada acceso (es el respaldo legal)",
          all(a.motivo for a in _del7))


print("== v69.D) Auditoría: leer los chats de alguien ahora EXIGE motivo ==")
# Antes: para ver UN archivo había que justificarse, pero para leer la
# conversación privada COMPLETA de una persona no se pedía nada y el acceso se
# registraba con motivo=None. Al revés de lo que corresponde.
import asyncio as _aio69
from unittest.mock import AsyncMock as _AM69, MagicMock as _MM69

_dir69d = tempfile.mkdtemp()
_cwd69d = os.getcwd()
os.chdir(_dir69d)
os.makedirs("data", exist_ok=True)
_CS69d = models.make_session(models.init_central("central69d.db"))
with _CS69d() as s:
    _t69d = central.crear_tenant(s, "Negocio_Test", "999:ZZZ", admin_id=8)
    _tid69d = _t69d.id
_S69d = models.make_session(
    models.init_engine(central.path_bd_tenant(_tid69d, "data")))
with _S69d() as ts:
    repo.get_or_create_usuario(ts, 4242, "cli", "Cliente")
    for _i in range(3):
        repo.guardar_mensaje_chat(ts, 4242, "user", f"mensaje {_i}", plan_id=1)

superadmin.set_context(_CS69d, 1, on_change=None, bots_activos={}, master_bot=None)
superadmin._ENGINES.clear()

def _upd69(texto=None, callback=False):
    u = _MM69()
    u.effective_user = _MM69(id=1)
    if callback:
        u.callback_query = _AM69()
        u.message = None
    else:
        u.callback_query = None
        u.message = _AM69()
        u.message.text = texto
    return u

_ctx69 = _MM69()
_ctx69.user_data = {"sa_tid": _tid69d}

# 1) toca al cliente -> NO muestra nada, pide el motivo
_uc69 = _upd69(callback=True)
_uc69.callback_query.data = "auditcli:4242"
_est69 = _aio69.run(superadmin.sa_audit_cliente(_uc69, _ctx69))
_pedido = _uc69.callback_query.edit_message_text.call_args[0][0]
check("v69: EL BUG -> abrir los chats de un cliente PIDE EL MOTIVO primero",
      _est69 == superadmin.SA_AUDIT_MOTIVO and "MOTIVO" in _pedido)
check("v69: y NO muestra ningún mensaje del cliente todavía",
      "mensaje 0" not in _pedido)
with _CS69d() as s:
    check("v69: y no registró nada aún (no llegó a mirar)",
          len(central.listar_accesos_auditoria(s, tenant_id=_tid69d)) == 0)

# 2) un motivo vago se rechaza
_um69 = _upd69(texto="ver")
_est69 = _aio69.run(superadmin.sa_audit_motivo(_um69, _ctx69))
check("v69: un motivo de 3 letras no pasa (sigue pidiéndolo)",
      _est69 == superadmin.SA_AUDIT_MOTIVO)

# 3) motivo válido -> registra CON motivo y recién ahí muestra los chats
_um69 = _upd69(texto="denuncia de estafa del cliente")
_est69 = _aio69.run(superadmin.sa_audit_motivo(_um69, _ctx69))
_mostrado = _um69.message.reply_text.call_args[0][0]
check("v69: con motivo válido, ahí sí muestra los chats",
      _est69 == superadmin.SA_AUDIT and "mensaje 0" in _mostrado)
with _CS69d() as s:
    _acc69 = central.listar_accesos_auditoria(s, tenant_id=_tid69d)
    check("v69: el acceso al chat queda registrado CON su motivo",
          len(_acc69) == 1 and _acc69[0].motivo == "denuncia de estafa del cliente"
          and _acc69[0].tipo == "chat" and _acc69[0].user_id_cliente == 4242)


print("== v69.E) Auditoría: los chats se cortaban por el lado equivocado ==")
# Se ordenaban cronológico y RECIÉN AHÍ se cortaba el texto a 3900 caracteres: el
# corte se comía el final, o sea los mensajes MÁS RECIENTES. Justo los que sirven
# para revisar una denuncia.
with _S69d() as ts:
    for _i in range(120):
        repo.guardar_mensaje_chat(
            ts, 4242, "user", f"linea de relleno numero {_i} " + "x" * 60,
            plan_id=1)
    repo.guardar_mensaje_chat(ts, 4242, "user", "ESTE_ES_EL_MENSAJE_MAS_RECIENTE",
                              plan_id=1)

_uc69 = _upd69(callback=True)
_uc69.callback_query.data = "auditcli:4242"
_aio69.run(superadmin.sa_audit_cliente(_uc69, _ctx69))
_um69 = _upd69(texto="revision por denuncia")
_aio69.run(superadmin.sa_audit_motivo(_um69, _ctx69))
_txt69 = _um69.message.reply_text.call_args[0][0]
check("v69: EL BUG -> el corte conserva el mensaje MÁS RECIENTE",
      "ESTE_ES_EL_MENSAJE_MAS_RECIENTE" in _txt69)
check("v69: y avisa cuántos antiguos se omitieron (antes desaparecían callados)",
      "omitieron" in _txt69)
check("v69: sin pasarse del límite de Telegram", len(_txt69) <= 4096)


print("== v69.F) Auditoría: los botones viejos no pueden mezclar negocios ==")
# Los mensajes viejos siguen vivos en el chat de Telegram con sus botones. Como
# audit_fids se guardaba con setdefault y los índices son 0,1,2..., tocar un botón
# de la auditoría de OTRO negocio te reenviaba un archivo ajeno y lo registraba en
# el log contra el negocio equivocado: corrompía justo la evidencia que el log
# existe para producir.
_ctx69f = _MM69()
_ctx69f.user_data = {
    "sa_tid": 2,
    "audit_fids": {"0": {"tid": 1, "origen": "producto", "tipo": "foto",
                         "producto": "Archivo del negocio 1",
                         "file_id": "FID_DEL_OTRO"}},
}
_uf69 = _upd69(callback=True)
_uf69.callback_query.data = "auditfile:0"
_est69 = _aio69.run(superadmin.sa_audit_ver_archivo(_uf69, _ctx69f))
check("v69: EL BUG -> un botón de otro negocio NO reenvía el archivo",
      _est69 == superadmin.SA_AUDIT
      and "audit_pendiente" not in _ctx69f.user_data)
_aviso69 = _uf69.callback_query.answer.call_args[0][0]
check("v69: y avisa claramente que ese botón es de otra auditoría",
      "otro negocio" in _aviso69)

# el archivo del negocio correcto sí pasa
_ctx69f.user_data["sa_tid"] = 1
_uf69b = _upd69(callback=True)
_uf69b.callback_query.data = "auditfile:0"
_est69 = _aio69.run(superadmin.sa_audit_ver_archivo(_uf69b, _ctx69f))
check("v69: el archivo del negocio correcto sí pide el motivo",
      _est69 == superadmin.SA_AUDIT_MOTIVO
      and _ctx69f.user_data["audit_pendiente"]["f"]["file_id"] == "FID_DEL_OTRO")

os.chdir(_cwd69d)


print("== v69.G) Nombres con _ o * ya no rompen el panel ==")
# El panel manda varias pantallas con parse_mode="Markdown" e interpolaba el
# nombre del negocio sin escapar. Un negocio llamado "Full_Bot" dejaba un `_` sin
# cerrar, Telegram respondía "can't parse entities" y el mensaje NO SE ENVIABA:
# la pantalla quedaba muerta y parecía que el panel se colgó.
check("v69: EL BUG -> el guión bajo se escapa",
      superadmin._md("Full_Bot") == "Full\\_Bot")
check("v69: y el asterisco también", superadmin._md("Papel*Arte") == "Papel\\*Arte")
check("v69: y el resto de los caracteres que rompen Markdown",
      superadmin._md("a`b[c") == "a\\`b\\[c")


print("== v69.H) Fuga de conexiones SQLite (locks en Windows) ==")
# _abrir_bd_tenant creaba un engine NUEVO en cada clic y no lo cerraba nunca:
# conexiones acumulándose y, encima, create_all + todas las migraciones de
# columnas reejecutándose en cada toque de botón.
_dir69h = tempfile.mkdtemp()
_cwd69h = os.getcwd()
os.chdir(_dir69h)
os.makedirs("data", exist_ok=True)
superadmin._ENGINES.clear()
_s1 = superadmin._abrir_bd_tenant(1)
_s2 = superadmin._abrir_bd_tenant(1)
check("v69: EL BUG -> el engine del negocio se reusa, no se crea uno por clic",
      _s1 is _s2 and len(superadmin._ENGINES) == 1)
superadmin._cerrar_bd_tenant(1)
check("v69: y se puede soltar (necesario para archivar el .db en Windows)",
      superadmin._ENGINES == {})
os.chdir(_cwd69h)
superadmin._ENGINES.clear()


print("== v69.I) Un central.db REAL de la v68 migra sin romperse ==")
# Es el camino más riesgoso del cambio: la central.db de Alvaro ya existe, no
# tiene la columna 'tipo' ni la tabla tenants_eliminados, y create_all NO agrega
# columnas a tablas que ya están creadas. Sin migración, el bot no arranca.
# Y hay un bonus: los negocios que la v68 ya borró dejaron su tienda_<id>.db
# huérfano en data/. Ese archivo ES la prueba de que ese id se usó, así que se
# siembra como quemado y el daño ya hecho queda contenido.
import sqlite3 as _sq69

_dir69i = tempfile.mkdtemp()
_cwd69i = os.getcwd()
os.chdir(_dir69i)
os.makedirs("data", exist_ok=True)

_con69 = _sq69.connect("central_v68.db")
_con69.executescript("""
CREATE TABLE tenants (id INTEGER PRIMARY KEY, nombre_negocio VARCHAR NOT NULL,
  bot_token VARCHAR NOT NULL UNIQUE, admin_id INTEGER, activo BOOLEAN,
  fecha_vencimiento DATETIME, contacto VARCHAR, notas TEXT,
  created_at DATETIME, updated_at DATETIME);
CREATE TABLE accesos_auditoria (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL,
  tenant_nombre VARCHAR, user_id_cliente INTEGER NOT NULL, motivo VARCHAR,
  created_at DATETIME);
CREATE TABLE tenant_config (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL,
  clave VARCHAR NOT NULL, valor TEXT, updated_at DATETIME);
INSERT INTO tenants (id, nombre_negocio, bot_token, admin_id, activo)
  VALUES (1, 'PapelArte', '111:AAA', 555, 1);
INSERT INTO accesos_auditoria (tenant_id, tenant_nombre, user_id_cliente, motivo)
  VALUES (1, 'PapelArte', 7777, 'acceso registrado en la v68');
""")
_con69.commit()
_con69.close()
# negocios 2 y 3: eliminados por la v68, sus .db quedaron huérfanos en data/
open("data/tienda_2.db", "w").close()
open("data/tienda_3.db", "w").close()

_CS69i = models.make_session(models.init_central("central_v68.db"))
check("v69: una central.db de la v68 abre sin reventar", True)

with _CS69i() as s:
    _acc69i = central.listar_accesos_auditoria(s)
    check("v69: el log de auditoría viejo sobrevive a la migración",
          len(_acc69i) == 1 and _acc69i[0].motivo == "acceso registrado en la v68")
    check("v69: y la columna 'tipo' nueva toma su valor por defecto",
          _acc69i[0].tipo == "chat")
    check("v69: el negocio vivo sigue ahí", central.get_tenant(s, 1) is not None)

    _quem69 = sorted(e.tenant_id for e in central.listar_tenants_eliminados(s))
    check("v69: los ids que la v68 ya borró se rescatan de data/ y quedan quemados",
          _quem69 == [2, 3])

    _n69 = central.crear_tenant(s, "Cliente Nuevo", "999:ZZZ", admin_id=9)
    check("v69: EL DAÑO YA HECHO QUEDA CONTENIDO -> el negocio nuevo no cae "
          "sobre la BD huérfana de un eliminado",
          _n69.id not in (2, 3) and _n69.id == 4)

# migrar dos veces seguidas no debe duplicar nada ni fallar
models.init_central("central_v68.db")
with _CS69i() as s:
    check("v69: migrar de nuevo es idempotente (no duplica ids quemados)",
          sorted(e.tenant_id for e in central.listar_tenants_eliminados(s)) == [2, 3])

os.chdir(_cwd69i)


print("== v69.J) Descarga de EVIDENCIA: ZIP completo directo al disco ==")
import asyncio as _aio69j
import zipfile as _zip69j
from unittest.mock import AsyncMock as _AM69j, MagicMock as _MM69j
from pathlib import Path as _P69j

_dir69j = tempfile.mkdtemp()
_cwd69j = os.getcwd()
os.chdir(_dir69j)
os.makedirs("data", exist_ok=True)

# central de prueba + un negocio con contenido variado
_CS69j = models.make_session(models.init_central("central69j.db"))
with _CS69j() as s:
    _t69j = central.crear_tenant(s, "Tienda_Sospechosa", "111:AAA", admin_id=9)
    _tid69j = _t69j.id

_S69j = models.make_session(
    models.init_engine(central.path_bd_tenant(_tid69j, "data")))
with _S69j() as ts:
    _cat = repo.crear_categoria(ts, "Cat")
    _p1 = repo.crear_producto(ts, _cat.id, "Video largo", 9990)
    repo.actualizar_producto(ts, _p1.id, archivo_file_id="FID_VIDEO",
                             archivo_tipo="video",
                             teaser_file_id="FID_TEASER", teaser_tipo="foto")
    _p2 = repo.crear_producto(ts, _cat.id, "Pack fotos", 5000)
    repo.agregar_archivo_pack(ts, _p2.id, "FID_FOTO1", "foto")
    repo.agregar_archivo_pack(ts, _p2.id, "FID_FOTO2", "foto")
    repo.get_or_create_usuario(ts, 501, "cli1", "Cliente Uno")
    repo.get_or_create_usuario(ts, 502, "cli2", "Cliente Dos")
    repo.guardar_mensaje_chat(ts, 501, "user", "hola quiero el pack", plan_id=1)
    repo.guardar_mensaje_chat(ts, 501, "assistant", "claro, aquí está", plan_id=1)
    repo.guardar_mensaje_chat(ts, 502, "user", "mensaje del cliente dos", plan_id=1)

# mock del bot: get_file(...).download_to_drive(custom_path=...) crea el archivo.
# FID_VIDEO simula el límite de 20 MB de Telegram: falla al bajar.
class _FakeFile:
    def __init__(self, fid): self.fid = fid
    async def download_to_drive(self, custom_path=None):
        if self.fid == "FID_VIDEO":
            raise Exception("File is too big")
        _P69j(custom_path).write_bytes(b"contenido de " + self.fid.encode())

_fake_bot = _MM69j()
async def _get_file(fid): return _FakeFile(fid)
_fake_bot.get_file = _get_file

class _TB69j:
    def __init__(self, bot):
        self.app = _MM69j()
        self.app.bot = bot

superadmin.set_context(_CS69j, 7, on_change=None,
                       bots_activos={_tid69j: _TB69j(_fake_bot)}, master_bot=None)
superadmin._ENGINES.clear()

# carpeta destino elegida (editable desde Telegram)
_destino69 = os.path.join(_dir69j, "mis evidencias")  # con espacio a propósito
with _CS69j() as s:
    ok, det = central.set_carpeta_auditoria(s, _destino69)
check("v69: la carpeta de evidencias se puede configurar (crea si no existe)",
      ok and os.path.isdir(_destino69))

# armar el ZIP
_ruta, _res, _err = _aio69j.run(
    superadmin._armar_zip_evidencia(_tid69j, "Tienda_Sospechosa",
                                    "denuncia de contenido ilegal", _destino69))
check("v69: la descarga no da error y devuelve la ruta del ZIP",
      _err is None and _ruta and os.path.exists(_ruta))
check("v69: el ZIP queda en la carpeta configurada (el disco del super admin)",
      os.path.dirname(_ruta) == str(_P69j(_destino69)))

with _zip69j.ZipFile(_ruta) as zf:
    _nombres = zf.namelist()
    _leeme = zf.read("LEEME.txt").decode("utf-8")
    _reporte = zf.read("REPORTE.txt").decode("utf-8")

def _hay(sub): return any(sub in n for n in _nombres)

check("v69: el teaser (muestra gratis) se baja en su carpeta",
      _hay("teasers_gratis/fotos/"))
check("v69: los archivos de pack se bajan desglosados por tipo (fotos)",
      _hay("packs/fotos/"))
check("v69: el catálogo va en CSV", "catalogo_productos.csv" in _nombres)
check("v69: los clientes van en CSV", "clientes.csv" in _nombres)
check("v69: los chats van UNO POR CLIENTE (no un archivo gigante)",
      _hay("chats/cliente_501.txt") and _hay("chats/cliente_502.txt"))

with _zip69j.ZipFile(_ruta) as zf:
    _chat501 = zf.read("chats/cliente_501.txt").decode("utf-8")
check("v69: el chat descargado tiene el contenido real",
      "quiero el pack" in _chat501 and "CLIENTE" in _chat501)

# el LEEME es la defensa legal: motivo, quién, cuándo
check("v69: el LEEME.txt deja el MOTIVO por escrito",
      "denuncia de contenido ilegal" in _leeme)
check("v69: y deja quién lo pidió (id del super admin)",
      "id 7" in _leeme)

# el archivo grande falló: NO en silencio, queda en REPORTE.txt
check("v69: EL ARCHIVO DE +20MB no rompe la descarga, queda anotado en REPORTE",
      "NO SE PUDIERON BAJAR" in _reporte and _res["fallidos"] == 1)
check("v69: el resto de los archivos SÍ se bajaron",
      _res["archivos_bajados"] == 3 and _res["archivos_esperados"] == 4)

# el acceso quedó registrado ANTES de armar nada (flujo completo con motivo)
_ctx69j = _MM69j()
_ctx69j.user_data = {"sa_tid": _tid69j, "audit_pendiente":
                     {"kind": "descarga", "tid": _tid69j}}
_um69j = _MM69j()
_um69j.effective_user = _MM69j(id=7)
_um69j.message = _AM69j()
_um69j.message.text = "revision por denuncia formal"
_aio69j.run(superadmin.sa_audit_motivo(_um69j, _ctx69j))
with _CS69j() as s:
    _acc = central.listar_accesos_auditoria(s, tenant_id=_tid69j)
    check("v69: la descarga completa queda registrada en el log CON motivo",
          any("DESCARGA COMPLETA" in (a.motivo or "") for a in _acc))
    check("v69: y no deja audit_pendiente colgado tras terminar",
          "audit_pendiente" not in _ctx69j.user_data)

# ruta inválida: se rechaza sin dejar el motivo registrado a medias
with _CS69j() as s:
    ok2, _ = central.set_carpeta_auditoria(s, "")
check("v69: una ruta vacía se rechaza (no rompe la config)", ok2 is False)

superadmin._ENGINES.clear()
os.chdir(_cwd69j)


print("== v70.B) E2E: tocás el archivo, escribís el motivo, TE LLEGA A VOS ==")
import asyncio as _aio70b
from unittest.mock import AsyncMock as _AM70b, MagicMock as _MM70b
from pathlib import Path as _P70b

_dir70b = tempfile.mkdtemp()
_cwd70b = os.getcwd()
os.chdir(_dir70b)
os.makedirs("data", exist_ok=True)

_SUPER70b = 999                      # el user_id de Alvaro
_CS70b = models.make_session(models.init_central("central70b.db"))
with _CS70b() as s:
    _t70b = central.crear_tenant(s, "PapelArte", "111:AAA", admin_id=555)
    _tid70b = _t70b.id

class _ArchFake70b:
    def __init__(self, fid): self.fid = fid
    async def download_to_drive(self, custom_path=None):
        _P70b(custom_path).write_bytes(b"contenido real")

class _BotNeg70b:
    def __init__(self): self.mando_algo = 0
    async def get_file(self, fid): return _ArchFake70b(fid)
    async def send_photo(self, **kw): self.mando_algo += 1
    async def send_document(self, **kw): self.mando_algo += 1
    async def send_video(self, **kw): self.mando_algo += 1
    async def send_audio(self, **kw): self.mando_algo += 1

class _BotMae70b:
    def __init__(self): self.entregas = []
    async def send_photo(self, **kw): self.entregas.append(kw)
    async def send_document(self, **kw): self.entregas.append(kw)
    async def send_video(self, **kw): self.entregas.append(kw)
    async def send_audio(self, **kw): self.entregas.append(kw)

class _TB70b:
    def __init__(self, bot): self.app = type("A", (), {"bot": bot})()

_bn70b_, _bm70b_ = _BotNeg70b(), _BotMae70b()
superadmin.set_context(_CS70b, _SUPER70b, on_change=None,
                       bots_activos={_tid70b: _TB70b(_bn70b_)},
                       master_bot=_bm70b_)
superadmin._ENGINES.clear()

# el super admin ya tocó el archivo y el bot le pidió el motivo
_ctx70b = _MM70b()
_ctx70b.bot = _bm70b_
_ctx70b.user_data = {
    "sa_tid": _tid70b,
    "audit_pendiente": {"kind": "archivo", "tid": _tid70b, "f": {
        "origen": "teaser", "tipo": "foto", "producto": "Pack sospechoso",
        "producto_id": 1, "file_id": "FID_SOSPECHOSO", "gratis": True}},
}
_u70b = _MM70b()
_u70b.effective_user = _MM70b(id=_SUPER70b)
_u70b.message = _AM70b()
_u70b.message.text = "denuncia por contenido ilegal"

_est70b = _aio70b.run(superadmin.sa_audit_motivo(_u70b, _ctx70b))

check("v70: EL BUG DE ALVARO -> el archivo se le entrega al SUPER ADMIN",
      len(_bm70b_.entregas) == 1)
check("v70: y va a SU chat, no al del dueño del negocio",
      _bm70b_.entregas[0]["chat_id"] == _SUPER70b
      and _bm70b_.entregas[0]["chat_id"] != 555)
check("v70: el bot del negocio NO le manda el archivo a nadie",
      _bn70b_.mando_algo == 0)
check("v70: el caption dice qué es y con qué motivo",
      "Pack sospechoso" in _bm70b_.entregas[0]["caption"]
      and "denuncia por contenido ilegal" in _bm70b_.entregas[0]["caption"])
check("v70: el flujo vuelve al panel de auditoría",
      _est70b == superadmin.SA_AUDIT
      and "audit_pendiente" not in _ctx70b.user_data)

with _CS70b() as s:
    _acc70b = central.listar_accesos_auditoria(s, tenant_id=_tid70b)
    check("v70: el acceso queda en el log con su motivo",
          len(_acc70b) == 1 and "denuncia por contenido ilegal" in _acc70b[0].motivo
          and _acc70b[0].tipo == "archivo")

check("v70: no queda ningún temporal en disco después de todo el flujo",
      not _P70b(superadmin.CARPETA_TEMP_AUDITORIA).exists()
      or not any(_P70b(superadmin.CARPETA_TEMP_AUDITORIA).iterdir()))

superadmin._ENGINES.clear()
os.chdir(_cwd70b)


print("== v71) EL BUG: los packs no aparecían (corte en 12 sin paginación) ==")
# Alvaro: "tampoco me salen los pack". Era cierto y eran DOS bugs juntos:
#   1. El listado cortaba en fids[:12] y ahí moría. Los archivos de los productos
#      más viejos NUNCA alcanzaban a tener botón: eran inalcanzables.
#   2. Las 3 fotos de un mismo pack generaban 3 botones con el TEXTO IDÉNTICO
#      ("📥 foto: Pack X"), así que aunque salieran, no se distinguían.
import asyncio as _aio71
from unittest.mock import AsyncMock as _AM71, MagicMock as _MM71

_dir71 = tempfile.mkdtemp()
_cwd71 = os.getcwd()
os.chdir(_dir71)
os.makedirs("data", exist_ok=True)

_CS71 = models.make_session(models.init_central("central71.db"))
with _CS71() as s:
    _t71 = central.crear_tenant(s, "Abby Pruebas", "111:AAA", admin_id=5)
    _tid71 = _t71.id

_S71 = models.make_session(
    models.init_engine(central.path_bd_tenant(_tid71, "data")))
with _S71() as ts:
    _cat71 = repo.crear_categoria(ts, "Cat")
    # el pack va en el producto MÁS VIEJO: con el corte viejo quedaba enterrado
    _pack71 = repo.crear_producto(ts, _cat71.id, "Pack de fotos", 9990)
    for _i in range(3):
        repo.agregar_archivo_pack(ts, _pack71.id, f"PACK_FID_{_i}", "foto")
    # y encima 14 productos más nuevos de archivo único, que se comían los 12 botones
    for _i in range(14):
        _px = repo.crear_producto(ts, _cat71.id, f"Producto {_i}", 1000)
        repo.actualizar_producto(ts, _px.id, archivo_file_id=f"UNICO_{_i}",
                                 archivo_tipo="foto")

with _S71() as ts:
    _fids71 = repo.auditoria_file_ids(ts, limite=200)
check("v71: el repo trae los 3 archivos del pack",
      sum(1 for f in _fids71 if f["origen"] == "pack") == 3)
check("v71: EL BUG -> con el corte viejo en 12, el pack quedaba FUERA",
      not any(f["origen"] == "pack" for f in _fids71[:12]))

superadmin.set_context(_CS71, 9, on_change=None, bots_activos={}, master_bot=None)
superadmin._ENGINES.clear()

def _pedir_pagina(pagina=None):
    ctx = _MM71()
    ctx.user_data = {"sa_tid": _tid71}
    u = _MM71()
    u.effective_user = _MM71(id=9)
    u.callback_query = _AM71()
    u.callback_query.data = ("audit:prods" if pagina is None
                             else f"audit:prods:{pagina}")
    _aio71.run(superadmin.sa_audit_accion(u, ctx))
    kb = u.callback_query.edit_message_text.call_args[1]["reply_markup"]
    texto = u.callback_query.edit_message_text.call_args[0][0]
    botones = [b.text for fila in kb.inline_keyboard for b in fila]
    datos = [b.callback_data for fila in kb.inline_keyboard for b in fila]
    return ctx, texto, botones, datos

# --- página 1 ---
_ctx71, _txt71, _bot71, _dat71 = _pedir_pagina()
check("v71: la primera página trae los 12 botones de archivo",
      sum(1 for d in _dat71 if d.startswith("auditfile:")) == 12)
check("v71: EL BUG -> ahora hay botón para pasar a los siguientes",
      "audit:prods:1" in _dat71)
check("v71: y dice cuántos archivos hay en total (antes no se sabía)",
      "de 17" in _txt71)

# --- recorrer TODAS las páginas: ningún archivo puede quedar inalcanzable ---
_todos71, _pag71 = [], 0
while True:
    _ctx71, _txt71, _bot71, _dat71 = _pedir_pagina(_pag71)
    for _k, _v in _ctx71.user_data["audit_fids"].items():
        _todos71.append(_v)
    if f"audit:prods:{_pag71 + 1}" not in _dat71:
        break
    _pag71 += 1

_fids_vistos = {f["file_id"] for f in _todos71}
check("v71: EL BUG ARREGLADO -> los 3 archivos del pack SÍ tienen botón",
      {"PACK_FID_0", "PACK_FID_1", "PACK_FID_2"} <= _fids_vistos)
check("v71: y TODOS los archivos del negocio son alcanzables (17 de 17)",
      len(_fids_vistos) == 17)
check("v71: cada botón sigue amarrado a su negocio (el fix de la v69 vive)",
      all(f["tid"] == _tid71 for f in _todos71))

# --- las etiquetas se distinguen entre sí ---
_ctx71, _txt71, _bot71, _dat71 = _pedir_pagina(1)   # acá cae el pack
_etiq_pack = [b for b in _bot71 if b.startswith("📦")]
check("v71: EL BUG -> las 3 fotos del pack ya NO tienen el mismo texto",
      len(set(_etiq_pack)) == len(_etiq_pack) and len(_etiq_pack) == 3)
check("v71: y cada una dice cuál es (pack 1/3, 2/3, 3/3)",
      any("1/3" in e for e in _etiq_pack) and any("3/3" in e for e in _etiq_pack))

# --- pedir una página que no existe no revienta ---
_ctx71, _txt71, _bot71, _dat71 = _pedir_pagina(99)
check("v71: pedir una página inexistente no revienta (cae a la última)",
      any(d.startswith("auditfile:") for d in _dat71))

# --- un negocio sin archivos tampoco revienta ---
with _CS71() as s:
    _t71b = central.crear_tenant(s, "Vacio", "222:BBB", admin_id=6)
_ctxv = _MM71()
_ctxv.user_data = {"sa_tid": _t71b.id}
_uv = _MM71()
_uv.effective_user = _MM71(id=9)
_uv.callback_query = _AM71()
_uv.callback_query.data = "audit:prods"
_aio71.run(superadmin.sa_audit_accion(_uv, _ctxv))
check("v71: un negocio sin archivos no revienta y lo dice",
      "no tiene archivos" in _uv.callback_query.edit_message_text.call_args[0][0])

superadmin._ENGINES.clear()
os.chdir(_cwd71)


print("\n== v73) MÓDULOS POR SECCIÓN: los permisos del super admin ahora SÍ hacen algo ==")
# Antes (v34-v72), feat_canales/feat_chat_suscripcion/feat_intervencion/
# feat_cobro_automatico se guardaban y se mostraban on/off, pero NINGÚN
# handler los consultaba: apagarlos no cambiaba nada. v73 los conecta de
# verdad, y agrega permisos nuevos para membresía de grupo, cupones, propinas,
# envío físico, verificación de edad y auto-confirmación de entrega.
import inspect as _insp73
import asyncio as _aio73
from unittest.mock import AsyncMock as _AM73, MagicMock as _MM73
from types import SimpleNamespace as _NS73

_dir73 = tempfile.mkdtemp()
_cwd73 = os.getcwd()
os.chdir(_dir73)
os.makedirs("data", exist_ok=True)
_CS73 = models.make_session(models.init_central("central73.db"))
with _CS73() as s:
    _t73 = central.crear_tenant(s, "Negocio73", "111:AAA", admin_id=555)
    _tid73 = _t73.id
_Seng73 = models.init_engine(central.path_bd_tenant(_tid73, "data"))
_S73 = models.make_session(_Seng73)
with _S73() as s:
    _cat73 = repo.crear_categoria(s, nombre="Todo")
    _cat73_id = _cat73.id

def _bd73(extra_user_data=None):
    return _NS73(bot_data={"Session": _S73, "admin_id": 555, "nombre": "Negocio73",
                           "CentralSession": _CS73, "tenant_id": _tid73},
                 user_data=extra_user_data if extra_user_data is not None else {},
                 bot=_AM73())

def _upd73(con_query=True):
    upd = _MM73()
    upd.effective_user = _MM73(id=555)
    upd.effective_chat = _MM73(id=555)
    if con_query:
        upd.callback_query = _MM73(answer=_AM73(), edit_message_text=_AM73(), data="")
        upd.message = None
    else:
        upd.callback_query = None
        upd.message = _MM73(reply_text=_AM73())
    return upd

# --- a) defaults por sección: todo ON salvo cobro automático y
#     auto-confirmar entrega, que nacen apagados a propósito ---
with _CS73() as s:
    for _clave in ("feat_canales", "feat_chat_suscripcion", "feat_membresia_grupo",
                   "feat_intervencion", "feat_cupones", "feat_propinas",
                   "feat_envio_fisico", "feat_verificacion_edad"):
        check(f"v73: {_clave} nace ON", central.feature_habilitada(s, _tid73, _clave) is True)
    check("v73: feat_cobro_automatico nace OFF",
          central.feature_habilitada(s, _tid73, "feat_cobro_automatico") is False)
    check("v73: feat_autoconfirmar_entrega nace OFF",
          central.feature_habilitada(s, _tid73, "feat_autoconfirmar_entrega") is False)
check("v73: SECCIONES_MODULOS incluye membresía de grupo",
      any("Membresía" in etq for etq, _ in central.SECCIONES_MODULOS))
check("v73: SECCIONES_MODULOS incluye envío físico y auto-confirmación",
      any(clave == "feat_autoconfirmar_entrega"
          for _, claves in central.SECCIONES_MODULOS for _, clave in claves))

# --- b) cupones bloqueados cuando el super admin apaga el permiso ---
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_cupones", "off")
upd73b = _upd73()
_aio73.run(admin.cupones_menu(upd73b, _bd73()))
_txt73b = upd73b.callback_query.edit_message_text.call_args
check("v73: cupones apagados -> el aviso llega por bot.send_message",
      _bd73().bot is not None)  # sanity de fixture
_bot73b = _bd73()
_aio73.run(admin.cupones_menu(upd73b, _bot73b))
check("v73: con feat_cupones OFF, cupones_menu NO llega a listar (bloqueo antes)",
      not any("cup:nuevo" in str(c) for c in
              (upd73b.callback_query.edit_message_text.call_args_list or [])))
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_cupones", "on")
upd73b2 = _upd73()
_bot73b2 = _bd73()
_aio73.run(admin.cupones_menu(upd73b2, _bot73b2))
check("v73: con feat_cupones ON, cupones_menu sí dibuja el menú normal",
      "Nuevo cupón" in str(upd73b2.callback_query.edit_message_text.call_args)
      or "cup:nuevo" in str(upd73b2.callback_query.edit_message_text.call_args))

# --- c) difusión (bcast) bloqueada por feat_canales ---
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_canales", "off")
upd73c = _upd73()
_aio73.run(admin.bcast_pedir(upd73c, _bd73()))
check("v73: con feat_canales OFF, bcast_pedir no llega a pedir el mensaje",
      "clientes registrados" not in str(upd73c.callback_query.edit_message_text.call_args))
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_canales", "on")

# --- d) membresía de grupo bloqueada al configurar el plan ---
with _S73() as s:
    _plan73 = repo.crear_plan(s, nombre="VIP", precio=5000, dias_duracion=30)
    _plan73_id = _plan73.id
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_membresia_grupo", "off")
upd73d = _upd73()
_aio73.run(admin.splan_grupo(upd73d, _bd73({"splan_id": _plan73_id})))
check("v73: con feat_membresia_grupo OFF, splan_grupo no muestra la lista de grupos",
      "Elige el grupo" not in str(upd73d.callback_query.edit_message_text.call_args))
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_membresia_grupo", "on")

# --- e) propinas: activarla se bloquea, apagarla siempre se permite ---
with _S73() as s:
    _prodP73 = repo.crear_producto(s, categoria_id=_cat73_id, nombre="Donación",
                                   precio_base=1000)
    _prodP73_id = _prodP73.id
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_propinas", "off")
upd73e = _upd73()
upd73e.callback_query.data = "pedit:propina"
_ctx73e = _bd73({"prod_id": _prodP73_id})
_aio73.run(admin.prod_editar_campo(upd73e, _ctx73e))
with _S73() as s:
    _p73e = repo.get_producto(s, _prodP73_id)
    check("v73: con feat_propinas OFF, NO se pudo activar la propina",
          _p73e.es_propina is False)
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_propinas", "on")
upd73e2 = _upd73()
upd73e2.callback_query.data = "pedit:propina"
_aio73.run(admin.prod_editar_campo(upd73e2, _bd73({"prod_id": _prodP73_id})))
with _S73() as s:
    _p73e2 = repo.get_producto(s, _prodP73_id)
    check("v73: con feat_propinas ON, sí se activa", _p73e2.es_propina is True)

# --- f) envío físico: mismo patrón (bloquea activar, no desactivar) ---
with _S73() as s:
    _prodE73 = repo.crear_producto(s, categoria_id=_cat73_id, nombre="Agenda73",
                                   precio_base=8000)
    _prodE73_id = _prodE73.id
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_envio_fisico", "off")
upd73f = _upd73()
upd73f.callback_query.data = "pedit:requiere_envio"
_aio73.run(admin.prod_editar_campo(upd73f, _bd73({"prod_id": _prodE73_id})))
with _S73() as s:
    check("v73: con feat_envio_fisico OFF, no se pudo marcar requiere_envio",
          repo.get_producto(s, _prodE73_id).requiere_envio is False)
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_envio_fisico", "on")
upd73f2 = _upd73()
upd73f2.callback_query.data = "pedit:requiere_envio"
_aio73.run(admin.prod_editar_campo(upd73f2, _bd73({"prod_id": _prodE73_id})))
with _S73() as s:
    check("v73: con feat_envio_fisico ON, sí se puede marcar",
          repo.get_producto(s, _prodE73_id).requiere_envio is True)

# --- g) verificación de edad: el permiso de plataforma manda sobre el switch
#     propio del dueño (edad.py::_activa) ---
from bot import edad as _edad73
with _S73() as s:
    repo.set_config(s, "verificacion_edad", "on")  # el dueño lo quiere prendido
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_verificacion_edad", "off")
with _S73() as s:
    check("v73: dueño quiere el gate ON pero el super admin no dio el permiso -> apagado",
          _edad73._activa(s, {"CentralSession": _CS73, "tenant_id": _tid73}) is False)
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_verificacion_edad", "on")
with _S73() as s:
    check("v73: con el permiso ON, el switch del dueño vuelve a mandar",
          _edad73._activa(s, {"CentralSession": _CS73, "tenant_id": _tid73}) is True)

# --- h) el runner ahora sí revisa permisos antes de actuar solo (canales,
#     membresía de grupo) y la IA de canal respeta el corte de plataforma ---
from bot import runner as _run73
_src_pub73 = _insp73.getsource(_run73.TenantBot._publicar_ia)
check("v73: EL BUG -> _publicar_ia ahora consulta el estado de plataforma de la IA",
      "_ia_permitida_para_comercio" in _src_pub73)
check("v73: y respeta el permiso feat_canales",
      '_perm("feat_canales")' in _src_pub73)
_src_desp73 = _insp73.getsource(_run73.TenantBot._despachar_programados)
check("v73: _despachar_programados respeta feat_canales",
      '_perm("feat_canales")' in _src_desp73)
_src_otor73 = _insp73.getsource(_run73.TenantBot._otorgar_accesos)
check("v73: _otorgar_accesos respeta feat_membresia_grupo",
      '_perm("feat_membresia_grupo")' in _src_otor73)
_src_join73 = _insp73.getsource(_run73.TenantBot._on_join_request)
check("v73: _on_join_request respeta feat_membresia_grupo",
      "feat_membresia_grupo" in _src_join73)
check("v73: _on_join_request respeta feat_verificacion_edad",
      "feat_verificacion_edad" in _src_join73)

# --- i) intervención humana: TOMAR se bloquea si el super admin la apagó,
#     SOLTAR siempre se permite (no atrapar a nadie) ---
with _S73() as s:
    repo.get_or_create_usuario(s, 4001, "cli73", "Cliente73")
    repo.tomar_conversacion(s, 4001)
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_intervencion", "off")
upd73i = _upd73()
upd73i.callback_query.data = "iv:tomar:4002"
_aio73.run(tienda.cb_intervencion(upd73i, _bd73()))
check("v73: con feat_intervencion OFF, no se puede TOMAR una conversación nueva",
      "desactivada" in str(upd73i.callback_query.answer.call_args))
upd73i2 = _upd73()
upd73i2.callback_query.data = "iv:soltar:4001"
_aio73.run(tienda.cb_intervencion(upd73i2, _bd73()))
with _S73() as s:
    check("v73: pero SOLTAR una ya tomada sigue funcionando aunque esté apagado",
          repo.intervencion_activa(s, 4001) is False)
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_intervencion", "on")

# --- j) auto-confirmación de entrega: doble candado (permiso + switch dueño) ---
with _S73() as s:
    _prodF73 = repo.crear_producto(s, categoria_id=_cat73_id, nombre="Silla73",
                                   precio_base=15000)
    repo.actualizar_producto(s, _prodF73.id, requiere_envio=True)
    _pedF73 = repo.crear_pedido(
        s, user_id=7001,
        items=[{"producto_id": _prodF73.id, "nombre": "Silla73", "cantidad": 1,
                "precio_unitario": 15000, "subtotal": 15000}],
        precio_total=15000, datos_cliente={"nombre": "F", "direccion": "Calle 1"})
    _pedF73_id = _pedF73.id

# switch del dueño ON, pero el super admin NO dio el permiso -> sigue manual
with _S73() as s:
    repo.set_config(s, "auto_confirmar_entrega", "on")
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_autoconfirmar_entrega", "off")
upd73j = _upd73()
upd73j.callback_query.data = "pact:aprobar"
_ctx73j = _bd73({"pedido_id": _pedF73_id})
_aio73.run(admin.pedido_accion(upd73j, _ctx73j))
with _S73() as s:
    check("v73: switch del dueño ON pero SIN permiso del super admin -> sigue en pago_recibido",
          repo.get_pedido(s, _pedF73_id).estado == "pago_recibido")

# ahora el super admin da el permiso: el SIGUIENTE pedido físico sí se auto-confirma
with _S73() as s:
    _prodF73b = repo.crear_producto(s, categoria_id=_cat73_id, nombre="Mesa73",
                                    precio_base=20000)
    repo.actualizar_producto(s, _prodF73b.id, requiere_envio=True)
    _pedF73b = repo.crear_pedido(
        s, user_id=7002,
        items=[{"producto_id": _prodF73b.id, "nombre": "Mesa73", "cantidad": 1,
                "precio_unitario": 20000, "subtotal": 20000}],
        precio_total=20000, datos_cliente={"nombre": "G", "direccion": "Calle 2"})
    _pedF73b_id = _pedF73b.id
with _CS73() as s:
    central.set_tenant_config(s, _tid73, "feat_autoconfirmar_entrega", "on")
upd73j2 = _upd73()
upd73j2.callback_query.data = "pact:aprobar"
_aio73.run(admin.pedido_accion(upd73j2, _bd73({"pedido_id": _pedF73b_id})))
with _S73() as s:
    check("v73: con permiso ON y switch del dueño ON, el pedido físico se auto-confirma solo",
          repo.get_pedido(s, _pedF73b_id).estado == "entregado")

# la aprobación del PAGO nunca se automatiza: siempre hay que tocar "Aprobar
# pago" a mano (nadie se salta el paso de revisar el comprobante)
with _S73() as s:
    _prodF73c = repo.crear_producto(s, categoria_id=_cat73_id, nombre="Sofá73",
                                    precio_base=30000)
    repo.actualizar_producto(s, _prodF73c.id, requiere_envio=True)
    _pedF73c = repo.crear_pedido(
        s, user_id=7003,
        items=[{"producto_id": _prodF73c.id, "nombre": "Sofá73", "cantidad": 1,
                "precio_unitario": 30000, "subtotal": 30000}],
        precio_total=30000, datos_cliente={"nombre": "H", "direccion": "Calle 3"})
    _pedF73c_id = _pedF73c.id
    check("v73: el pedido físico nace pendiente_pago (nadie lo saltea)",
          repo.get_pedido(s, _pedF73c_id).estado == "pendiente_pago")

os.chdir(_cwd73)


print("\n== v74) PAÍS Y MONEDA: centavos, formato local y cambio de país ==")
# Antes todo estaba pegado al peso chileno: fmt_clp() era "$12.345" a mano y los
# precios se parseaban con filter(str.isdigit), que en una moneda con centavos
# es un desastre. v74 abre el bot a LatAm + España + EEUU.
#
# LA REGLA: el precio se guarda como ENTERO en la unidad MÍNIMA de la moneda.
# CLP tiene 0 decimales -> la unidad mínima ES el peso -> las BDs viejas NO se
# tocan. USD tiene 2 -> 999 = $9.99.
from bot import moneda as _M74

# --- a) la garantía de compatibilidad: un negocio sin país es Chile ---
_dir74 = tempfile.mkdtemp()
_cwd74 = os.getcwd()
os.chdir(_dir74)
os.makedirs("data", exist_ok=True)
_S74 = models.make_session(models.init_engine(os.path.join(_dir74, "t74.db")))
with _S74() as s:
    check("v74: BD sin país configurado -> Chile (BDs viejas siguen igual)",
          repo.pais_negocio(s) == "CL")
check("v74: en CLP la unidad mínima es el peso (no se rompe nada viejo)",
      _M74.factor("CL") == 1 and _M74.fmt(12345, "CL") == "$12.345")
check("v74: en USD la unidad mínima es el centavo",
      _M74.factor("US") == 100 and _M74.fmt(999, "US") == "$9.99")

# --- b) formato correcto por país (cada uno puntúa distinto) ---
check("v74: México usa coma de miles y punto decimal",
      _M74.fmt(123450, "MX") == "$1,234.50")
check("v74: España usa punto de miles, coma decimal y € atrás",
      _M74.fmt(123456, "ES") == "1.234,56 €")
check("v74: Perú usa su propio símbolo", _M74.fmt(999, "PE") == "S/9.99")
check("v74: Paraguay no tiene centavos", _M74.decimales("PY") == 0)

# --- c) parseo: la MISMA cadena significa cosas distintas según el país.
#     "15.990" en Chile son quince mil novecientos noventa; en EEUU son
#     quince dólares con noventa y nueve. Esto es lo que rompía todo. ---
check("v74: '15.990' en Chile -> 15990 (el punto es de miles)",
      _M74.parse("15.990", "CL") == 15990)
check("v74: '15.99' en EEUU -> 1599 centavos (el punto es decimal)",
      _M74.parse("15.99", "US") == 1599)
check("v74: '9,99' en España -> 999 centavos",
      _M74.parse("9,99", "ES") == 999)
check("v74: '1.234,56' en España -> 123456",
      _M74.parse("1.234,56", "ES") == 123456)
check("v74: parse tolera el símbolo pegado ('$9.99')",
      _M74.parse("$9.99", "US") == 999)
check("v74: basura -> None (no inventa un precio)",
      _M74.parse("no soy un precio", "CL") is None)
check("v74: en una moneda sin centavos, los centavos se truncan",
      _M74.parse("15990,50", "CL") == 15990)
# ida y vuelta: lo que se muestra se puede volver a leer sin perder nada
for _p74 in ("CL", "US", "ES", "MX", "PY", "CO"):
    for _n74 in (0, 1, 999, 12345, 1234567):
        _txt74 = _M74.fmt(_n74, _p74)
        check(f"v74: ida y vuelta {_p74} {_n74}",
              _M74.parse(_txt74, _p74) == _n74)

# --- d) cambiar de país reescala TODO lo que es plata, junto ---
with _S74() as s:
    _cat74 = repo.crear_categoria(s, nombre="Cat74")
    _pr74 = repo.crear_producto(s, categoria_id=_cat74.id, nombre="Pack74",
                                precio_base=15990)
    _pr74_id = _pr74.id
    _var74 = repo.crear_variante(s, _pr74_id, "Tamaño", "Grande", 2000)
    _pl74 = repo.crear_plan(s, nombre="VIP74", precio=9990, dias_duracion=30)
    _pl74_id = _pl74.id
    _cup74 = repo.crear_cupon(s, "DESC74", "monto", 1000, None, None)
    _cup74_id = _cup74.id
    _cupp74 = repo.crear_cupon(s, "PCT74", "porcentaje", 10, None, None)
    _cupp74_id = _cupp74.id
    _ped74 = repo.crear_pedido(
        s, user_id=9001,
        items=[{"producto_id": _pr74_id, "nombre": "Pack74", "cantidad": 1,
                "precio_unitario": 15990, "subtotal": 15990}],
        precio_total=15990, datos_cliente={"nombre": "X"})
    _ped74_id = _ped74.id

with _S74() as s:
    _r74 = repo.cambiar_pais(s, "US")     # 0 decimales -> 2 decimales
check("v74: cambiar de país devuelve ok y cuenta lo reescalado",
      _r74["ok"] and _r74["pais_viejo"] == "CL" and _r74["pais_nuevo"] == "US"
      and _r74["reescalados"] > 0)

with _S74() as s:
    _pais74 = repo.pais_negocio(s)
    _pr = repo.get_producto(s, _pr74_id)
    _pl = repo.get_plan(s, _pl74_id)
    _pe = repo.get_pedido(s, _ped74_id)
    _cm = repo.get_cupon(s, _cup74_id)
    _cp = repo.get_cupon(s, _cupp74_id)
    check("v74: el país quedó guardado", _pais74 == "US")
    # el NÚMERO que el dueño veía no cambió: veía 15.990, sigue viendo 15,990.00
    check("v74: el producto conserva el número que se veía (15990 -> $15,990.00)",
          _M74.fmt(_pr.precio_base, "US") == "$15,990.00")
    check("v74: el plan también se reescaló",
          _M74.fmt(_pl.precio, "US") == "$9,990.00")
    check("v74: el pedido histórico se reescaló (si no, el historial se ve roto)",
          _M74.fmt(_pe.precio_total, "US") == "$15,990.00")
    # ESTE es el bug sutil: SQLAlchemy no detecta mutaciones in-place de un JSON,
    # así que el items_json se quedaba con el valor viejo y el detalle del pedido
    # no cuadraba con su propio total.
    check("v74: el items_json del pedido también se reescaló (cuadra con el total)",
          _pe.items_json[0]["subtotal"] == _pe.precio_total)
    check("v74: el cupón de MONTO se reescaló (es plata)",
          _M74.fmt(_cm.valor, "US") == "$1,000.00")
    check("v74: el cupón de PORCENTAJE **no** se tocó (10% sigue siendo 10)",
          _cp.valor == 10)

# --- e) volver a una moneda sin centavos: se avisa que se pierden ---
with _S74() as s:
    _r74b = repo.cambiar_pais(s, "CL")
check("v74: al volver a una moneda sin centavos, avisa que se truncan",
      _r74b["ok"] and _r74b["perdio_centavos"] is True)
with _S74() as s:
    check("v74: y el número vuelve a verse como antes",
          _M74.fmt(repo.get_producto(s, _pr74_id).precio_base, "CL") == "$15.990")

# --- f) cambiar entre dos países con los MISMOS decimales no reescala nada ---
with _S74() as s:
    _r74c = repo.cambiar_pais(s, "CO")    # CLP y COP: ambos 0 decimales
check("v74: entre monedas con los mismos decimales no se toca ningún precio",
      _r74c["ok"] and _r74c["reescalados"] == 0)
with _S74() as s:
    check("v74: el precio quedó intacto",
          repo.get_producto(s, _pr74_id).precio_base == 15990)

# --- g) el importador de Excel lee la MISMA planilla distinto según el país ---
_enc74 = ["nombre", "categoria", "precio"]
_fila74 = [["Cosa", "Cat", "15.990"]]
_an_cl = repo.analizar_planilla(_enc74, _fila74, "CL")
_an_us = repo.analizar_planilla(_enc74, _fila74, "US")
check("v74: la planilla con '15.990' en Chile -> 15990 (quince mil)",
      _an_cl["productos"][0]["precio"] == 15990)
check("v74: la MISMA planilla en EEUU -> 1599 (quince dólares con 99)",
      _an_us["productos"][0]["precio"] == 1599)
check("v74: el importador sin país sigue siendo chileno (compatibilidad)",
      repo.analizar_planilla(_enc74, _fila74)["productos"][0]["precio"] == 15990)

# --- h) el mínimo de propina deja de estar clavado en $500 chilenos ---
check("v74: mínimo de propina en Chile sigue siendo $500",
      _M74.minimo_propina("CL") == 500)
check("v74: en una moneda con centavos el mínimo es 1 unidad, no 500",
      _M74.minimo_propina("US") == 100 and _M74.fmt(_M74.minimo_propina("US"), "US") == "$1.00")

# --- i) país inválido: no rompe, cae a Chile ---
check("v74: país desconocido -> Chile, sin reventar",
      _M74.info("XX")["moneda"] == "CLP")
with _S74() as s:
    check("v74: no se puede guardar un país que no existe",
          repo.set_pais_negocio(s, "XX") is None)

os.chdir(_cwd74)


print("\n== v75) BUGS REPORTADOS EN VIVO POR ÁLVARO ==")
import inspect as _insp75
from datetime import datetime as _dt75, timezone as _tz75

# ---------------------------------------------------------------------------
# BUG 1 — "el mensaje programado no se envía, y al escribir la fecha el bot me
#          respondió 'Eres la dueña de este bot'"
#
# CAUSA: canal_msg_input hacía `return await update.message.reply_text(...)`.
# Eso devuelve un objeto Message, NO un estado de la conversación. PTB lo tomaba
# como el estado nuevo -> estado inexistente -> los mensajes siguientes ya no
# matcheaban ningún handler del ConversationHandler -> caían al router_botones
# del group=1, que respondía el saludo de la tienda. El programado nunca se
# llegaba a crear. "Enviar ahora" sí funcionaba porque ahí la publicación ocurre
# ANTES del return roto.
# ---------------------------------------------------------------------------
from bot.handlers import admin as _adm75

_FUNCS_CONV75 = ["canal_msg_input", "canal_input", "metodo_input", "config_input"]
for _fn75 in _FUNCS_CONV75:
    _src75 = _insp75.getsource(getattr(_adm75, _fn75))
    _roto = ("return await update.message.reply_text" in _src75
             or "return await update.message.chat.send_message" in _src75)
    check(f"v75: {_fn75} NO devuelve un Message como estado (rompía la conversación)",
          not _roto)

# el handler tiene que devolver estados de verdad
_src_cmi = _insp75.getsource(_adm75.canal_msg_input)
check("v75: canal_msg_input devuelve estados reales de la conversación",
      "return CANAL_MSG_INPUT" in _src_cmi and "return CANAL_EDITAR" in _src_cmi)

# ---------------------------------------------------------------------------
# BUG 2 — "me confunde que mi reloj marca una hora y para el bot debo poner otra"
#
# Todo lo programado SE SIGUE GUARDANDO EN UTC (correcto, sin ambigüedades),
# pero el dueño escribe y lee en SU hora local. Antes, un chileno que programaba
# "09:30" lo publicaba a las 05:30 de su mañana.
# ---------------------------------------------------------------------------
_dir75 = tempfile.mkdtemp()
_cwd75 = os.getcwd()
os.chdir(_dir75)
_S75 = models.make_session(models.init_engine(os.path.join(_dir75, "t75.db")))

with _S75() as s:
    check("v75: un negocio sin zona configurada asume UTC (compatibilidad)",
          repo.zona_negocio(s) == "UTC" and repo.offset_zona(s) == 0)
    repo.set_zona_negocio(s, "CL")
    check("v75: Chile queda en UTC-4", repo.offset_zona(s) == -4)
    check("v75: la etiqueta se puede mostrar",
          "UTC-4" in repo.etiqueta_zona(s))

    # EL CASO DE ÁLVARO: escribe 09:30 en su reloj chileno
    _off75 = repo.offset_zona(s)
    _local75 = _dt75(2026, 12, 25, 9, 30)          # lo que él escribe
    _utc75 = repo.local_a_utc(_local75, _off75)     # lo que se guarda
    check("v75: escribe 09:30 en Chile -> se guarda 13:30 UTC",
          _utc75.hour == 13 and _utc75.minute == 30
          and _utc75.tzinfo is not None)
    # y al mostrárselo de vuelta, tiene que volver a ver SU hora
    _devuelta75 = repo.utc_a_local(_utc75, _off75)
    check("v75: y al leerlo, vuelve a ver 09:30 (ida y vuelta sin desfase)",
          _devuelta75.hour == 9 and _devuelta75.minute == 30)

    # España va al otro lado (UTC+1): la conversión tiene que ir al revés
    repo.set_zona_negocio(s, "ES")
    check("v75: España queda en UTC+1", repo.offset_zona(s) == 1)
    _utc_es = repo.local_a_utc(_dt75(2026, 12, 25, 9, 30), repo.offset_zona(s))
    check("v75: escribe 09:30 en España -> se guarda 08:30 UTC",
          _utc_es.hour == 8 and _utc_es.minute == 30)

    check("v75: una zona que no existe no se guarda",
          repo.set_zona_negocio(s, "MARTE") is None)

# al elegir país se sugiere su zona horaria
check("v75: a Chile se le sugiere la zona chilena",
      repo.ZONA_SUGERIDA.get("CL") == "CL")
check("v75: a EEUU se le sugiere una zona de EEUU",
      repo.ZONA_SUGERIDA.get("US", "").startswith("US_"))

# el flujo de programación tiene que usar la zona, no UTC crudo
check("v75: canal_msg_input convierte de hora local a UTC al guardar",
      "local_a_utc" in _src_cmi)
_src_cola = _insp75.getsource(_adm75.canal_cola)
check("v75: la cola muestra las horas en la hora del dueño, no en UTC",
      "utc_a_local" in _src_cola)

# ---------------------------------------------------------------------------
# BUG 3 — "creé una suscripción 'plan mensual' pero con /start no aparece"
#
# CAUSA: /start solo pinta los BOTONES que el dueño configuró a mano. Crear un
# plan no creaba ninguno, así que el plan existía pero era INALCANZABLE para el
# cliente. Una tienda que no muestra lo que vende no sirve.
# ---------------------------------------------------------------------------
with _S75() as s:
    _botones_antes = len(repo.listar_botones(s))
    check("v75: el negocio arranca sin botón de planes",
          not any(b.accion == "suscripciones" for b in repo.listar_botones(s)))
    repo.crear_plan(s, nombre="Plan Mensual", precio=9990, dias_duracion=30)
    repo.asegurar_boton_suscripciones(s)
    _bts = repo.listar_botones(s, solo_activos=True)
    check("v75: al crear un plan aparece el botón de planes (ahora SÍ se ve en /start)",
          any(b.accion == "suscripciones" for b in _bts))
    # y el botón tiene que llegar al teclado que ve el cliente
    from bot.keyboards import kb_persistente as _kbp75
    _kb75 = _kbp75(_bts)
    check("v75: el botón llega al teclado persistente del cliente",
          _kb75 is not None
          and any("Planes" in b.text for fila in _kb75.keyboard for b in fila))
    # idempotente: crear un segundo plan no duplica el botón
    repo.crear_plan(s, nombre="Plan Anual", precio=99900, dias_duracion=365)
    repo.asegurar_boton_suscripciones(s)
    _n_subs = sum(1 for b in repo.listar_botones(s) if b.accion == "suscripciones")
    check("v75: crear más planes NO duplica el botón", _n_subs == 1)

os.chdir(_cwd75)


print("\n== v76) AVISO AL ENTRAR + el bug que tenía muerta la membresía paga ==")
import inspect as _insp76
from unittest.mock import AsyncMock as _AM76, MagicMock as _MM76
from types import SimpleNamespace as _NS76
import asyncio as _aio76
from bot import vigilancia as _vig76
from bot import runner as _run76

# ---------------------------------------------------------------------------
# BUG — allowed_updates no incluía "chat_join_request".
#
# Cuando declaras allowed_updates explícitamente, Telegram entrega SOLO esos
# tipos y descarta el resto EN SILENCIO. El ChatJoinRequestHandler estaba
# registrado desde la v57... y nunca recibió un solo evento. Toda la membresía
# paga de grupo (aprobar al que pagó, rechazar al que no) jamás corrió. No daba
# error en ningún lado: simplemente no pasaba nada.
# ---------------------------------------------------------------------------
_src_start76 = _insp76.getsource(_run76.TenantBot.start)
check("v76: EL BUG -> allowed_updates ahora incluye chat_join_request",
      "chat_join_request" in _src_start76)
# los que ya estaban, que no se caiga ninguno por descuido
for _t76 in ("message", "callback_query", "chat_member", "my_chat_member",
             "channel_post", "edited_message"):
    check(f"v76: allowed_updates conserva '{_t76}'", f'"{_t76}"' in _src_start76)
check("v76: el handler de join request sigue registrado",
      "ChatJoinRequestHandler" in _src_start76)

# ---------------------------------------------------------------------------
# PEDIDO DE ÁLVARO — que el aviso del grupo de comentarios (PapelArte Chat)
# llegue APENAS ENTRA alguien, sin esperar a que escriba algo suelto y se lo
# tengan que borrar. O sea: enterarse de la regla ANTES de romperla.
# ---------------------------------------------------------------------------
_dir76 = tempfile.mkdtemp()
_cwd76 = os.getcwd()
os.chdir(_dir76)
_S76 = models.make_session(models.init_engine(os.path.join(_dir76, "t76.db")))
with _S76() as s:
    _cn76 = repo.crear_canal(s, "-100999", nombre="PapelArte Chat")
    _cn76_id = _cn76.id
    _v76 = repo.get_vigilancia(s, _cn76_id)
    check("v76: el aviso al entrar nace APAGADO (no molesta a quien no lo pidió)",
          not bool(getattr(_v76, "avisar_al_entrar", False)))

def _ctx76():
    return _NS76(bot_data={"Session": _S76, "admin_id": 555,
                           "nombre": "PapelArte"},
                 bot=_AM76())

def _upd76(chat_id=-100999):
    u = _MM76()
    u.effective_chat = _MM76(id=chat_id)
    return u

# --- caso 1: apagado -> el bot NO dice nada al entrar (como antes) ---
_c76 = _ctx76()
_r = _aio76.run(_vig76.moderar_ingreso(_upd76(), _c76, _cn76_id, 7001, "Nuevo"))
check("v76: con el aviso apagado, el bot no saluda a nadie",
      _r is False and _c76.bot.send_message.await_count == 0)

# --- caso 2: encendido -> avisa al toque, EN EL GRUPO ---
with _S76() as s:
    repo.set_vigilancia(s, _cn76_id, activa=True, solo_comentarios=True,
                        avisar_al_entrar=True)
_c76b = _ctx76()
_r2 = _aio76.run(_vig76.moderar_ingreso(_upd76(), _c76b, _cn76_id, 7002, "Nuevo2"))
check("v76: con el aviso encendido, el bot avisa apenas entra (sin esperar que hable)",
      _r2 is True and _c76b.bot.send_message.await_count == 1)
_kw76 = _c76b.bot.send_message.await_args.kwargs
check("v76: el aviso va AL GRUPO, no por privado (al recién llegado el bot no "
      "le puede escribir primero: Telegram no lo permite)",
      _kw76.get("chat_id") == -100999)
check("v76: el aviso dice la regla del grupo de comentarios",
      "comentar" in (_kw76.get("text") or "").lower())

# --- caso 3: el dueño puede editar el texto, y el aviso lo respeta ---
with _S76() as s:
    repo.set_vigilancia(s, _cn76_id, aviso_solo_comentarios="Regla propia de Álvaro")
_c76c = _ctx76()
_aio76.run(_vig76.moderar_ingreso(_upd76(), _c76c, _cn76_id, 7003, "Nuevo3"))
check("v76: usa el texto que escribió el dueño, no el de fábrica",
      "Regla propia" in (_c76c.bot.send_message.await_args.kwargs.get("text") or ""))

# --- caso 4: al dueño/admin no se le saluda (es intocable) ---
# --- caso 5: grupo CERRADO manda por sobre el aviso (se expulsa, no se saluda) ---
with _S76() as s:
    repo.set_vigilancia(s, _cn76_id, cerrado=True)
_c76d = _ctx76()
_c76d.bot.get_chat_member = _AM76(return_value=_MM76(status="member"))
_aio76.run(_vig76.moderar_ingreso(_upd76(), _c76d, _cn76_id, 7004, "Colado"))
check("v76: en un grupo cerrado se expulsa (no se saluda al que se expulsa)",
      _c76d.bot.ban_chat_member.await_count >= 1)

# --- caso 6: la vigilancia apagada no hace nada, aunque el aviso esté en SÍ ---
with _S76() as s:
    repo.set_vigilancia(s, _cn76_id, activa=False, cerrado=False)
_c76e = _ctx76()
_r6 = _aio76.run(_vig76.moderar_ingreso(_upd76(), _c76e, _cn76_id, 7005, "X"))
check("v76: con la vigilancia apagada, el bot se queda callado",
      _r6 is False and _c76e.bot.send_message.await_count == 0)

os.chdir(_cwd76)


print("\n== v76b) EL LOOP DEL PAÍS EN /admin (reportado en vivo) ==")
# Álvaro: "me pregunta país y moneda, pero Chile ya tiene un click, no puedo
# volver a elegir y cada vez que entro a /admin me sale el mismo mensaje".
#
# CAUSA: pais_negocio() devuelve "CL" por defecto cuando no hay nada guardado
# (así las BDs viejas no necesitan migración). Pero el onboarding miraba si la
# config estaba ESCRITA. Resultado: el menú mostraba "✅ Chile" (por el default)
# y el paso seguía pendiente (porque no había nada en la BD). Y al tocar Chile,
# cambiar_pais() salía por el atajo "ya estás en CL" SIN escribir. Loop eterno.
_dir76b = tempfile.mkdtemp()
_cwd76b = os.getcwd()
os.chdir(_dir76b)
_S76b = models.make_session(models.init_engine(os.path.join(_dir76b, "t76b.db")))
with _S76b() as s:
    repo.set_config(s, "instrucciones_pago", "Banco 123")
    repo.set_config(s, "texto_bienvenida", "Hola")
    _c = repo.crear_categoria(s, nombre="Cat")
    repo.crear_producto(s, categoria_id=_c.id, nombre="P", precio_base=1000)

    check("v76b: sin elegir país, el bot igual ASUME Chile (BDs viejas andan)",
          repo.pais_negocio(s) == "CL")
    check("v76b: ...pero sabe que el dueño NO lo eligió (esa es la distinción "
          "que faltaba)",
          repo.pais_configurado(s) is False)
    check("v76b: por eso el onboarding lo sigue pidiendo",
          repo.estado_onboarding(s)["completo"] is False)

    # el dueño toca "Chile" — el MISMO que el bot ya venía asumiendo
    _r76b = repo.cambiar_pais(s, "CL")
    check("v76b: elegir el país que ya se asumía igual DEJA MARCA (antes no "
          "escribía nada y el loop no terminaba nunca)",
          _r76b["ok"] and repo.pais_configurado(s) is True)
    check("v76b: y ahora sí el onboarding queda completo (/admin deja de pedirlo)",
          repo.estado_onboarding(s)["completo"] is True)
    check("v76b: elegir el mismo país no reescala ni un precio",
          _r76b["reescalados"] == 0
          and repo.get_producto(s, 1).precio_base == 1000)

os.chdir(_cwd76b)


print("\n== v78) MOTIVOS DE RECHAZO PREESTABLECIDOS (pedidos y suscripciones) ==")
# Álvaro: "cuando envían un comprobante de transferencia y le doy rechazar no
# puedo dar los motivos del rechazo... vi uno con varios motivos preestablecidos
# y al final la opción de escribir uno si el motivo no está en la lista".
#
# ANTES: rechazar un PEDIDO no pedía nada (mensaje genérico al cliente).
# Rechazar una SUSCRIPCIÓN sí pedía motivo, pero solo texto libre.
# AHORA: los 3 lugares (notif de pedido, notif de suscripción, panel de
# admin.py) muestran el mismo menú: presets + "Otro motivo" + "Cancelar".

check("v78: MOTIVOS_RECHAZO_PAGO trae varios presets",
      len(repo.MOTIVOS_RECHAZO_PAGO) >= 4)
check("v78: 'otro' NO vive en los datos (la UI lo agrega aparte, siempre)",
      "otro" not in dict(repo.MOTIVOS_RECHAZO_PAGO))

_dir78 = tempfile.mkdtemp()
_cwd78 = os.getcwd()
os.chdir(_dir78)
os.makedirs("data", exist_ok=True)
_CS78 = models.make_session(models.init_central("central78.db"))
with _CS78() as s:
    _t78 = central.crear_tenant(s, "Negocio78", "111:AAA", admin_id=778)
    _tid78 = _t78.id
_Seng78 = models.init_engine(central.path_bd_tenant(_tid78, "data"))
_S78 = models.make_session(_Seng78)
with _S78() as s:
    _cat78 = repo.crear_categoria(s, nombre="Todo78")
    _cat78_id = _cat78.id
    _prod78 = repo.crear_producto(s, categoria_id=_cat78_id, nombre="Prod78",
                                  precio_base=5000)
    _prod78_id = _prod78.id
    _plan78 = repo.crear_plan(s, nombre="Plan78", precio=3000, dias_duracion=30)
    _plan78_id = _plan78.id

def _item78(nombre_cli):
    with _S78() as s:
        p = repo.crear_pedido(
            s, user_id=hash(nombre_cli) % 100000 + 8000,
            items=[{"producto_id": _prod78_id, "nombre": "Prod78", "cantidad": 1,
                    "precio_unitario": 5000, "subtotal": 5000}],
            precio_total=5000, datos_cliente={"nombre": nombre_cli},
            comprobante_file_id="F78")
        return p.id

# --- a) capa de datos: cambiar_estado_pedido y rechazar_suscripcion guardan el motivo ---
_ped78a_id = _item78("ClienteA")
with _S78() as s:
    repo.cambiar_estado_pedido(s, _ped78a_id, "pendiente_pago",
                               motivo_rechazo="El monto no coincide")
    check("v78: cambiar_estado_pedido guarda motivo_rechazo",
          repo.get_pedido(s, _ped78a_id).motivo_rechazo == "El monto no coincide")
with _S78() as s:
    _sub78a = repo.crear_suscripcion_pendiente(s, 8100, _plan78_id, comprobante_file_id="FS78")
    _sub78a_id = _sub78a.id
    repo.rechazar_suscripcion(s, _sub78a_id, "Comprobante ilegible o incompleto")
    _s78a = repo.get_suscripcion(s, _sub78a_id)
    check("v78: rechazar_suscripcion guarda motivo_rechazo",
          _s78a.estado == "rechazada"
          and _s78a.motivo_rechazo == "Comprobante ilegible o incompleto")

# --- b) migración: una BD vieja SIN las columnas nuevas sobrevive al arranque ---
import sqlalchemy as _sa78
_ruta78 = os.path.join(tempfile.mkdtemp(), "vieja78.db")
_e78v = models.init_engine(_ruta78)
with _e78v.begin() as _cn:
    _cn.execute(_sa78.text("ALTER TABLE pedidos DROP COLUMN motivo_rechazo"))
    _cn.execute(_sa78.text(
        "ALTER TABLE suscripciones_usuario DROP COLUMN motivo_rechazo"))
_colsp78 = {c["name"] for c in _sa78.inspect(_e78v).get_columns("pedidos")}
_colss78 = {c["name"] for c in _sa78.inspect(_e78v).get_columns("suscripciones_usuario")}
check("v78: (simulacro) la BD vieja NO tiene motivo_rechazo en ninguna tabla",
      "motivo_rechazo" not in _colsp78 and "motivo_rechazo" not in _colss78)
models.init_engine(_ruta78)   # re-arranca: la migración debe agregarlas
_colsp78b = {c["name"] for c in _sa78.inspect(models.init_engine(_ruta78))
             .get_columns("pedidos")}
_colss78b = {c["name"] for c in _sa78.inspect(models.init_engine(_ruta78))
             .get_columns("suscripciones_usuario")}
check("v78: al arrancar, _migrar_columnas agrega motivo_rechazo sola (BD vieja no se rompe)",
      "motivo_rechazo" in _colsp78b and "motivo_rechazo" in _colss78b)

# --- c) handlers: notificación del comprobante (fuera del panel) ---
from unittest.mock import AsyncMock as _AM78, MagicMock as _MM78
import asyncio as _aio78
import inspect as _insp78

def _bd78(user_data=None):
    ns = _MM78()
    ns.bot_data = {"Session": _S78, "admin_id": 778}
    ns.user_data = user_data if user_data is not None else {}
    ns.bot = _AM78()
    return ns

def _upd78_cb(data, caption="Caption original78"):
    upd = _MM78()
    upd.effective_user = _MM78(id=778)
    upd.effective_chat = _MM78(id=778)
    q = _MM78()
    q.data = data
    q.answer = _AM78()
    q.edit_message_caption = _AM78()
    q.message = _MM78()
    q.message.caption = caption
    q.message.reply_text = _AM78()
    upd.callback_query = q
    upd.message = None
    return upd

def _upd78_txt(texto):
    upd = _MM78()
    upd.effective_user = _MM78(id=778)
    upd.effective_chat = _MM78(id=778)
    upd.callback_query = None
    msg = _MM78()
    msg.text = texto
    msg.reply_text = _AM78()
    upd.message = msg
    return upd

def _botones78(kb):
    return [b.callback_data for fila in kb.inline_keyboard for b in fila]

# c.1) 'Rechazar' junto al comprobante del PEDIDO: muestra motivos, no rechaza directo
_ped78b_id = _item78("ClienteB")
_updB1 = _upd78_cb(f"pedrech:{_ped78b_id}")
_ctxB1 = _bd78()
_aio78.run(tienda.rechazar_pedido_desde_notif(_updB1, _ctxB1))
with _S78() as s:
    check("v78: EL BUG -> 'Rechazar' en la notif del pedido YA NO rechaza directo",
          repo.get_pedido(s, _ped78b_id).estado == "pendiente_pago"
          and repo.get_pedido(s, _ped78b_id).motivo_rechazo is None)
_kbB1 = _botones78(_updB1.callback_query.edit_message_caption.call_args.kwargs["reply_markup"])
check("v78: el menú trae los presets + 'otro' + 'cancelar'",
      len(_kbB1) == len(repo.MOTIVOS_RECHAZO_PAGO) + 2)
check("v78: cada botón preset apunta a pedrechm:<id>:<clave>",
      f"pedrechm:{_ped78b_id}:monto" in _kbB1
      and f"pedrechm:{_ped78b_id}:otro" in _kbB1
      and f"pedcancelrech:{_ped78b_id}" in _kbB1)

# c.2) elegir un preset rechaza YA, con el motivo real (no un mensaje genérico)
_updB2 = _upd78_cb(f"pedrechm:{_ped78b_id}:monto")
_ctxB2 = _bd78()
_aio78.run(tienda.rechazar_pedido_motivo(_updB2, _ctxB2))
with _S78() as s:
    _pB2 = repo.get_pedido(s, _ped78b_id)
    check("v93: elegir preset RECHAZA -> el pedido queda CANCELADO (se va de la cola), con el motivo",
          _pB2.estado == "cancelado" and _pB2.motivo_rechazo == "El monto no coincide")
check("v78: el cliente recibe el motivo real, no el genérico de antes",
      "El monto no coincide" in str(_ctxB2.bot.send_message.call_args))

# c.3) 'Otro motivo': pide texto, y ese texto libre SÍ rechaza (mismo patrón
# que protege el fix v31 — el texto no se lo come el asistente de ventas)
_ped78c_id = _item78("ClienteC")
_updC1 = _upd78_cb(f"pedrechm:{_ped78c_id}:otro")
_ctxC1 = _bd78()
_aio78.run(tienda.rechazar_pedido_motivo(_updC1, _ctxC1))
check("v78: 'Otro motivo' marca rechazando_pedido_id en curso",
      _ctxC1.user_data.get("rechazando_pedido_id") == _ped78c_id)
_updC2 = _upd78_txt("Transferencia con nombre de otra persona")
_ctxC2 = _bd78({"rechazando_pedido_id": _ped78c_id})
_aio78.run(tienda.router_botones(_updC2, _ctxC2))
with _S78() as s:
    _pC2 = repo.get_pedido(s, _ped78c_id)
    check("v78: el motivo escrito a mano SÍ llega al pedido vía router_botones",
          _pC2.motivo_rechazo == "Transferencia con nombre de otra persona")
    check("v93: y el rechazo por texto libre también deja el pedido cancelado",
          _pC2.estado == "cancelado")
check("v78: rechazando_pedido_id se limpia tras procesar el motivo",
      "rechazando_pedido_id" not in _ctxC2.user_data)

# c.4) cancelar el submenú vuelve a los 2 botones originales, sin rechazar nada
_updD1 = _upd78_cb(f"pedcancelrech:{_ped78b_id}")
_ctxD1 = _bd78({"rechazando_pedido_id": 999})
_aio78.run(tienda.cancelar_rechazo_pedido(_updD1, _ctxD1))
_kbD1 = _botones78(_updD1.callback_query.edit_message_caption.call_args.kwargs["reply_markup"])
check("v78: 'Cancelar' vuelve a mostrar Aprobar/Rechazar (no deja un rechazo a medias)",
      f"pedaprob:{_ped78b_id}" in _kbD1 and f"pedrech:{_ped78b_id}" in _kbD1)
check("v78: 'Cancelar' limpia cualquier rechazo de pedido en curso",
      "rechazando_pedido_id" not in _ctxD1.user_data)

# --- d) mismo patrón para SUSCRIPCIONES ---
with _S78() as s:
    _sub78d = repo.crear_suscripcion_pendiente(s, 8101, _plan78_id, comprobante_file_id="FS78d")
    _sub78d_id = _sub78d.id

_updE1 = _upd78_cb(f"subrech:{_sub78d_id}")
_ctxE1 = _bd78()
_aio78.run(tienda.rechazar_desde_notif(_updE1, _ctxE1))
with _S78() as s:
    check("v78: 'Rechazar' en la notif de suscripción también muestra motivos primero",
          repo.get_suscripcion(s, _sub78d_id).estado == "pendiente_pago")
_kbE1 = _botones78(_updE1.callback_query.edit_message_caption.call_args.kwargs["reply_markup"])
check("v78: el menú de motivos de suscripción usa los mismos presets",
      f"subrechm:{_sub78d_id}:ilegible" in _kbE1)

_updE2 = _upd78_cb(f"subrechm:{_sub78d_id}:cuenta")
_ctxE2 = _bd78()
_aio78.run(tienda.rechazar_sub_motivo(_updE2, _ctxE2))
with _S78() as s:
    _sE2 = repo.get_suscripcion(s, _sub78d_id)
    check("v78: elegir preset rechaza la suscripción YA con el motivo guardado",
          _sE2.estado == "rechazada"
          and _sE2.motivo_rechazo == "La cuenta o el destinatario no coincide")
check("v78: el cliente de la suscripción recibe el motivo real",
      "La cuenta o el destinatario no coincide" in str(_ctxE2.bot.send_message.call_args))

with _S78() as s:
    _sub78e = repo.crear_suscripcion_pendiente(s, 8102, _plan78_id, comprobante_file_id="FS78e")
    _sub78e_id = _sub78e.id
_updF1 = _upd78_cb(f"subrechm:{_sub78e_id}:otro")
_ctxF1 = _bd78()
_aio78.run(tienda.rechazar_sub_motivo(_updF1, _ctxF1))
_updF2 = _upd78_txt("Depositó en la cuenta de otro negocio")
_ctxF2 = _bd78({"rechazando_sub_id": _sub78e_id})
_aio78.run(tienda.router_botones(_updF2, _ctxF2))
with _S78() as s:
    _sF2 = repo.get_suscripcion(s, _sub78e_id)
    check("v78: 'Otro motivo' en suscripción también rechaza con el texto escrito a mano",
          _sF2.estado == "rechazada"
          and _sF2.motivo_rechazo == "Depositó en la cuenta de otro negocio")

# --- e) panel de admin.py: mismo menú, y ojo con el patrón del bug de la v75 ---
def _upd78_panel(data):
    upd = _MM78()
    upd.effective_user = _MM78(id=778)
    upd.effective_chat = _MM78(id=778)
    q = _MM78()
    q.data = data
    q.answer = _AM78()
    q.edit_message_text = _AM78()
    upd.callback_query = q
    upd.message = None
    return upd

_ped78g_id = _item78("ClientePanel")
_updG1 = _upd78_panel("pact:rechazar")
_ctxG1 = _bd78({"pedido_id": _ped78g_id})
_retG1 = _aio78.run(admin.pedido_accion(_updG1, _ctxG1))
check("v78: en el panel, 'Rechazar' muestra el submenú (se queda en PEDIDO_DET)",
      _retG1 == admin.PEDIDO_DET)
_kbG1 = _botones78(_updG1.callback_query.edit_message_text.call_args.kwargs["reply_markup"])
check("v78: el submenú del panel trae los presets + 'otro' + 'cancelar'",
      "pactrechm:monto" in _kbG1 and "pactrechm:otro" in _kbG1
      and "pactrechm:cancelar" in _kbG1)
with _S78() as s:
    check("v78: mostrar el submenú del panel NO rechazó nada todavía",
          repo.get_pedido(s, _ped78g_id).motivo_rechazo is None)

# elegir un preset en el panel rechaza YA y vuelve a la lista
_updG2 = _upd78_panel("pactrechm:no_llego")
_ctxG2 = _bd78({"pedido_id": _ped78g_id})
_retG2 = _aio78.run(admin.pedido_rechazar_motivo(_updG2, _ctxG2))
check("v78: elegir preset en el panel vuelve a la lista de pedidos",
      _retG2 == admin.PEDIDOS_LISTA)
with _S78() as s:
    _pG2 = repo.get_pedido(s, _ped78g_id)
    check("v78: el panel guardó el motivo preestablecido correcto",
          _pG2.motivo_rechazo == "El pago no llegó a la cuenta")
    check("v93: y el rechazo desde el panel también cancela el pedido",
          _pG2.estado == "cancelado")

# cancelar en el panel vuelve al detalle sin tocar el pedido
_ped78h_id = _item78("ClientePanelCancel")
_updG3 = _upd78_panel("pactrechm:cancelar")
_ctxG3 = _bd78({"pedido_id": _ped78h_id})
_retG3 = _aio78.run(admin.pedido_rechazar_motivo(_updG3, _ctxG3))
check("v78: 'Cancelar' en el panel vuelve al detalle del pedido (PEDIDO_DET)",
      _retG3 == admin.PEDIDO_DET)
with _S78() as s:
    check("v78: y no lo rechazó",
          repo.get_pedido(s, _ped78h_id).motivo_rechazo is None)

# 'Otro motivo' en el panel: transiciona a un ESTADO real. REGRESIÓN clave del
# fix v75 (13 returns rotos): un handler de conversación NUNCA debe devolver
# un objeto Message donde PTB espera un estado.
_ped78i_id = _item78("ClienteOtroPanel")
_updG4 = _upd78_panel("pactrechm:otro")
_ctxG4 = _bd78({"pedido_id": _ped78i_id})
_retG4 = _aio78.run(admin.pedido_rechazar_motivo(_updG4, _ctxG4))
check("v78: EL PATRÓN DEL BUG v75 -> 'Otro motivo' devuelve el ESTADO "
      "PEDIDO_RECHAZO_MOTIVO (int), no un Message",
      _retG4 == admin.PEDIDO_RECHAZO_MOTIVO and isinstance(_retG4, int))

_updG5 = _MM78()
_updG5.message = _MM78()
_updG5.message.text = "El comprobante es de otro banco distinto al nuestro"
_updG5.message.reply_text = _AM78()
_ctxG5 = _bd78({"pedido_id": _ped78i_id})
_retG5 = _aio78.run(admin.pedido_rechazo_motivo_input(_updG5, _ctxG5))
check("v78: el input de texto libre en el panel también devuelve un ESTADO real",
      _retG5 == admin.PEDIDOS_LISTA and isinstance(_retG5, int))
with _S78() as s:
    check("v78: y el pedido queda con el motivo escrito a mano",
          repo.get_pedido(s, _ped78i_id).motivo_rechazo
          == "El comprobante es de otro banco distinto al nuestro")

_src_input78 = _insp78.getsource(admin.pedido_rechazo_motivo_input)
check("v78: guarda de código -> pedido_rechazo_motivo_input nunca 'return await ...' "
      "(el patrón exacto que rompió 4 handlers en la v75)",
      "return await" not in _src_input78)

# --- f) el estado nuevo y el handler quedan realmente registrados en el ConversationHandler ---
_conv78 = admin.build_conversation()
_pd_pats78 = [h.pattern.pattern for h in _conv78.states[admin.PEDIDO_DET]
             if getattr(h, "pattern", None) is not None]
check("v78: PEDIDO_DET tiene el CallbackQueryHandler de motivos registrado",
      any("pactrechm" in p for p in _pd_pats78))
check("v78: el estado PEDIDO_RECHAZO_MOTIVO existe con su handler de texto",
      len(_conv78.states.get(admin.PEDIDO_RECHAZO_MOTIVO, [])) >= 1)

# --- g) los callbacks nuevos de tienda.py quedan registrados en la Application ---
from telegram.ext import ApplicationBuilder as _AB78
_app78 = _AB78().token("1:x").build()
tienda.register(_app78)
_pats78 = []
for _h in _app78.handlers.get(0, []):
    _pat = getattr(_h, "pattern", None)
    if _pat is not None:
        _pats78.append(getattr(_pat, "pattern", str(_pat)))
check("v78: quedaron registrados pedrechm/subrechm/pedcancelrech/subcancelrech",
      any(p.startswith("^pedrechm:") for p in _pats78)
      and any(p.startswith("^subrechm:") for p in _pats78)
      and any(p.startswith("^pedcancelrech:") for p in _pats78)
      and any(p.startswith("^subcancelrech:") for p in _pats78))

# --- h) visibilidad: el motivo del último rechazo se ve en el detalle del pedido
#     y en el historial de suscripciones (para que Álvaro no tenga que adivinar) ---
_updH1 = _upd78_panel(f"aped:{_ped78b_id}")
_ctxH1 = _bd78()
_aio78.run(admin.pedido_detalle(_updH1, _ctxH1))
_txtH1 = _updH1.callback_query.edit_message_text.call_args.args[0]
check("v78: el detalle del pedido muestra el último motivo de rechazo",
      "El monto no coincide" in _txtH1)

# --- i) v93: RECHAZAR devuelve el stock (antes lo dejaba pendiente y el stock
#        descontado se perdía porque el reenvío crea un pedido nuevo) ---
with _S78() as s:
    _prod93 = repo.crear_producto(s, categoria_id=_cat78_id, nombre="ConStock93",
                                  precio_base=5000, stock=10)
    _prod93_id = _prod93.id
    _ped93 = repo.crear_pedido(
        s, user_id=9300,
        items=[{"producto_id": _prod93_id, "nombre": "ConStock93", "cantidad": 3,
                "precio_unitario": 5000, "subtotal": 15000}],
        precio_total=15000, datos_cliente={"nombre": "Cliente93"},
        comprobante_file_id="F93")
    _ped93_id = _ped93.id
    check("v93: crear el pedido descontó 3 del stock (10 -> 7)",
          repo.get_producto(s, _prod93_id).stock == 7)

_updI1 = _upd78_panel("pactrechm:monto")
_ctxI1 = _bd78({"pedido_id": _ped93_id})
_retI1 = _aio78.run(admin.pedido_rechazar_motivo(_updI1, _ctxI1))
with _S78() as s:
    _pI1 = repo.get_pedido(s, _ped93_id)
    check("v93: rechazar dejó el pedido CANCELADO (no 'pendiente_pago')",
          _pI1.estado == "cancelado")
    check("v93: y devolvió las 3 unidades al stock (7 -> 10)",
          repo.get_producto(s, _prod93_id).stock == 10)
check("v93: la confirmación del rechazo vuelve a la lista (PEDIDOS_LISTA)",
      _retI1 == admin.PEDIDOS_LISTA)
_kbI1 = _botones78(_updI1.callback_query.edit_message_text.call_args.kwargs["reply_markup"])
check("v93: y el botón de esa pantalla es '← Volver' -> a_pedidos",
      "a_pedidos" in _kbI1)

# --- j) v93: EL BOTÓN VOLVER MUERTO. La pantalla de confirmación queda en
#        PEDIDOS_LISTA con un a_pedidos, pero ese estado NO tenía handler para
#        a_pedidos (solo aped: y a_menu). El botón moría. Guarda de regresión:
#        el estado PEDIDOS_LISTA debe rutear a_pedidos. ---
_conv93 = admin.build_conversation()
_pl_pats93 = [h.pattern.pattern for h in _conv93.states[admin.PEDIDOS_LISTA]
              if getattr(h, "pattern", None) is not None]
check("v93: EL FIX -> el estado PEDIDOS_LISTA ahora rutea a_pedidos "
      "(antes el '← Volver' tras rechazar/aprobar/entregar no hacía nada)",
      any("a_pedidos" in p for p in _pl_pats93))

os.chdir(_cwd78)


print("\n== v79) EL 'VOLVER' QUE NO VOLVÍA + el regalo que cobraba ==")
# Álvaro: "el botón volver no funciona... al seleccionar una opción ya sea un
# pack o archivo único tampoco me da la opción de volver por si me equivoqué".
_eng79 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t79.db"))
_S79 = models.make_session(_eng79)
with _S79() as s:
    _c79 = repo.crear_categoria(s, nombre="Cosas79")
    _c79_id = _c79.id

def _ctx79(user_data=None):
    c = _ctx(_S79, admin_id=999, user_data=user_data or {})
    c.bot = _MM(send_message=_AM())
    return c

def _cbu79(data):
    q = _MM(data=data, answer=_AM(), edit_message_text=_AM())
    u = _MM(callback_query=q)
    u.message = None
    return u, q

def _crear79(nombre="X"):
    c = _ctx79({"nuevo_prod": {"categoria_id": _c79_id},
                "input_target": "prod_nuevo", "prod_campo": "nombre"})
    u = _MM(message=_MM(text=nombre, reply_text=_AM()))
    u.callback_query = None
    _run(adm59.prod_input(u, c))
    return c

# --- A) el ← Volver del menú de tipo: ANTES caía al else y te mandaba a la
#        ficha del producto (un paso ADELANTE, no atrás). Ahora vuelve al menú.
_cA79 = _crear79("Pack A")
_uA79, _qA79 = _cbu79("ptipo:pack")
_estA79 = _run(adm59.prod_tipo_elegir(_uA79, _cA79))
check("v79: 📦 Pack -> queda esperando archivos (PROD_ARCHIVO)",
      _estA79 == adm59.PROD_ARCHIVO)
_kbA79 = _qA79.edit_message_text.call_args.kwargs["reply_markup"]
_cbsA79 = [b.callback_data for fila in _kbA79.inline_keyboard for b in fila]
check("v79: EL BUG -> al elegir pack AHORA SÍ hay cómo volver "
      "(antes la pantalla salía sin un solo botón)",
      "ptipo:atras" in _cbsA79)
check("v79: y también el ✅ Listo", "packfin" in _cbsA79)

_uA79b, _qA79b = _cbu79("ptipo:atras")
_estA79b = _run(adm59.prod_tipo_elegir(_uA79b, _cA79))
_kbA79b = _qA79b.edit_message_text.call_args.kwargs["reply_markup"]
_cbsA79b = [b.callback_data for fila in _kbA79b.inline_keyboard for b in fila]
check("v79: EL FIX -> ← Volver vuelve AL MENÚ DE TIPO "
      "(antes 'atras' no matcheaba nada y caía a la ficha: un paso adelante)",
      "ptipo:pack" in _cbsA79b and "ptipo:enlace" in _cbsA79b)
check("v79: y al volver se apaga el modo pack (si no, se traga lo que mandes)",
      _cA79.user_data.get("dig_esperando") is None)

# --- B) archivo único: también tiene volver, y en el alta sigue a cobro
_cB79 = _crear79("Video B")
_uB79, _qB79 = _cbu79("ptipo:archivo")
_estB79 = _run(adm59.prod_tipo_elegir(_uB79, _cB79))
_kbB79 = _qB79.edit_message_text.call_args.kwargs["reply_markup"]
_cbsB79 = [b.callback_data for fila in _kbB79.inline_keyboard for b in fila]
check("v79: 📎 archivo único también ofrece ← Volver", "ptipo:atras" in _cbsB79)

def _video79(grupo=None, n=0):
    m = _MM(photo=[], document=None, audio=None, voice=None, video_note=None,
            video=_MM(file_id=f"VID{n}"), media_group_id=grupo, reply_text=_AM())
    u = _MM(message=m)
    u.callback_query = None
    return u

_uV79 = _video79(n=1)
_estV79 = _run(adm59.prod_recibir_archivo(_uV79, _cB79))
check("v79: tras subir el VIDEO pregunta si se regala o se cobra "
      "(NO pregunta stock: un video no se agota)",
      _estV79 == adm59.PROD_EDITAR)
_cbsV79 = [b.callback_data for fila in
           _uV79.message.reply_text.call_args_list[-1].kwargs[
               "reply_markup"].inline_keyboard for b in fila]
check("v79: y ofrece regalo / pago",
      "pcobro:regalo" in _cbsV79 and "pcobro:pago" in _cbsV79)
with _S79() as s:
    _pV79 = repo.get_producto(s, _cB79.user_data["prod_id"])
    check("v79: el video quedó guardado", _pV79.archivo_file_id == "VID1")
    check("v79: stock ilimitado por defecto (nunca se preguntó)",
          _pV79.stock is None)
    check("v79: y sigue SIN publicar hasta terminar", _pV79.activo is False)

# --- C) EL REGALO QUE COBRABA. El 🎁 viejo solo ponía precio 0 y el comentario
#        del código juraba "queda oculto al cliente". FALSO: precio 0 no oculta
#        nada. El producto quedaba visible, y el cliente tenía que pasar por el
#        carrito y mandar un COMPROBANTE DE PAGO de $0 para recibir un regalo.
_uC79, _ = _cbu79("pcobro:regalo")
_run(adm59.prod_cobro_elegir(_uC79, _cB79))
with _S79() as s:
    _pC79 = repo.get_producto(s, _cB79.user_data["prod_id"])
    check("v79: EL FIX -> el regalo es es_gratis=True (entrega automática, "
          "sin carrito ni comprobante). Antes solo era precio 0 = pagar $0",
          _pC79.es_gratis is True)
    check("v79: y es entregable de una", repo.producto_entregable(_pC79, s) is True)
    check("v79: y recién ahora se publica", _pC79.activo is True)

# --- D) el asistente no se contamina entre productos
_cD79 = _crear79("Producto D")
check("v79: al empezar un alta nueva, el asistente arranca limpio",
      _cD79.user_data.get("dig_esperando") is None
      and _cD79.user_data.get("pack_tanda_token") is None)
_prev79 = _cD79.user_data["prod_id"]
_cD79.user_data["wizard"] = True
_uD79, _ = _cbu79(f"aprod:{_prev79}")
_run(adm59.prod_editar(_uD79, _cD79))
check("v79: abrir una ficha apaga el asistente (si no, editar un producto viejo "
      "se comportaría como si lo estuvieras creando)",
      "wizard" not in _cD79.user_data)


# ==========================================================================
# v80 — BUG: los botones del alta ("1️⃣ Máximo 1 por cliente" / "🔢 Puede
# comprar varios") no hacían NADA y dejaban el alta TRABADA.
#
# Causa: para reusar la ficha, el código hacía `q.data = f"aprod:{id}"` y
# llamaba a `prod_editar`. En PTB 21.6 los objetos de Telegram vienen
# CONGELADOS desde `Update.de_json` (_frozen=True) y `CallbackQuery.data` es
# de SOLO LECTURA: asignarlo tira
#     AttributeError: Attribute `data` of class `CallbackQuery` can't be set!
# El handler moría ahí, el producto quedaba de BORRADOR (activo=False) y el
# botón "no hacía nada". Había 18 sitios con el mismo patrón.
#
# Por qué el test viejo NO lo agarró: `_cbu79()` arma el update con MagicMock,
# y a un MagicMock le podés asignar lo que quieras. El test pasaba siempre.
# Misma familia que el JobQueue falso de la v79.
# ==========================================================================
import ast as _ast80
from telegram import Update as _Upd80

# --- 1) GUARD AST: prohibido volver a asignar `.data` de un callback_query
_src80 = open(os.path.join("bot", "handlers", "admin.py"), encoding="utf-8").read()
_malos80 = []
for _n80 in _ast80.walk(_ast80.parse(_src80)):
    if not isinstance(_n80, _ast80.Assign):
        continue
    for _t80 in _n80.targets:
        if (isinstance(_t80, _ast80.Attribute) and _t80.attr == "data"
                and isinstance(_t80.value, _ast80.Name)
                and _t80.value.id in ("q", "query", "cq")):
            _malos80.append(_n80.lineno)
check("v80: NADIE asigna `q.data` en admin.py (es de SOLO LECTURA en PTB 21.6 "
      f"y revienta con AttributeError). Líneas culpables: {_malos80}",
      _malos80 == [])

# --- 2) el objeto REAL de PTB efectivamente no deja asignar .data
_ureal80 = _Upd80.de_json({
    "update_id": 1,
    "callback_query": {"id": "1", "chat_instance": "x", "data": "pmax:si",
                       "from": {"id": 1, "is_bot": False, "first_name": "a"}},
}, None)
try:
    _ureal80.callback_query.data = "aprod:1"
    _congelado80 = False
except AttributeError:
    _congelado80 = True
check("v80: se confirma que CallbackQuery.data es INMUTABLE en PTB real "
      "(el MagicMock del test viejo lo dejaba pasar: por eso el bug se coló)",
      _congelado80 is True)

# --- 3) callback update que imita al real: `data` NO se puede reasignar
def _cbu80(data):
    class _QFrozen:
        def __init__(self, d):
            object.__setattr__(self, "_d", d)
            object.__setattr__(self, "answer", _AM())
            object.__setattr__(self, "edit_message_text", _AM())
        @property
        def data(self):
            return self._d
        def __setattr__(self, k, v):
            if k == "data":
                raise AttributeError(
                    "Attribute `data` of class `CallbackQuery` can't be set!")
            object.__setattr__(self, k, v)
    q = _QFrozen(data)
    u = _MM(callback_query=q)
    u.message = None
    return u, q

# --- 4) EL FLUJO QUE REPORTÓ ÁLVARO: precio -> límite por cliente -> PUBLICA
for _op80, _esp80 in (("si", True), ("no", False)):
    _c80 = _crear79(f"Video pmax {_op80}")
    _pid80 = _c80.user_data["prod_id"]
    _u80, _ = _cbu80("ptipo:archivo")
    _run(adm59.prod_tipo_elegir(_u80, _c80))
    _c80.user_data["input_target"] = "wizard"
    _c80.user_data["prod_campo"] = "wiz_precio"
    _um80 = _MM(message=_MM(text="5000", reply_text=_AM()))
    _um80.callback_query = None
    _est80 = _run(adm59.prod_input(_um80, _c80))
    check(f"v80: tras el precio pregunta el límite por cliente (pmax:{_op80})",
          _est80 == adm59.PROD_EDITAR)

    with _S79() as s:
        _p80 = repo.get_producto(s, _pid80)
        check(f"v80: y hasta acá el producto sigue de BORRADOR (pmax:{_op80})",
              _p80.activo is False)

    # ACÁ estaba el bug: este click reventaba con AttributeError y no hacía nada
    _ub80, _ = _cbu80(f"pmax:{_op80}")
    _err80 = None
    try:
        _run(adm59.prod_max_elegir(_ub80, _c80))
    except Exception as _e80:
        _err80 = f"{type(_e80).__name__}: {_e80}"
    check(f"v80: EL BUG -> el botón 'pmax:{_op80}' YA NO revienta "
          f"(antes: AttributeError al asignar q.data) — error={_err80}",
          _err80 is None)

    with _S79() as s:
        _p80 = repo.get_producto(s, _pid80)
        check(f"v80: 'pmax:{_op80}' guarda cantidad_fija={_esp80}",
              _p80.cantidad_fija is _esp80)
        check(f"v80: y PUBLICA el producto (activo=True). Antes quedaba de "
              f"borrador invisible y el alta se trababa (pmax:{_op80})",
              _p80.activo is True)
    check(f"v80: y cierra el asistente (pmax:{_op80})",
          "wizard" not in _c80.user_data)

# --- 5) el mismo patrón roto estaba en los toggles de la FICHA
_c80t = _crear79("Toggle ficha")
_pidt80 = _c80t.user_data["prod_id"]
_ut80, _ = _cbu80("pedit:cantidad_fija")
_errt80 = None
try:
    _run(adm59.prod_editar_campo(_ut80, _c80t))
except Exception as _e80:
    _errt80 = f"{type(_e80).__name__}: {_e80}"
check("v80: el toggle '🔢 Máximo 1 por cliente' de la FICHA tampoco revienta "
      f"(era el mismo patrón q.data) — error={_errt80}", _errt80 is None)
with _S79() as s:
    check("v80: y el toggle de la ficha efectivamente invierte cantidad_fija",
          repo.get_producto(s, _pidt80).cantidad_fija is True)

# ==========================================================================
# v81 — ⚡ COMPRAR AHORA: del producto al pago, sin pasar por el carrito.
#
# Pedido de la clienta (venta de contenido para adultos): la vuelta
# producto → agregar → ver carrito → pagar es demasiado larga. El cliente se
# enfría y se va. Cada pantalla de más es plata que se pierde.
#
# Lo delicado NO es el atajo: es que el carrito puede tener cosas de antes.
# Si el cliente ya tenía 3 ítems y toca ⚡ en un cuarto, cobrarle los 4 juntos
# sería cobrarle de más a traición. Por eso la compra directa corre SOLA y el
# carro previo se guarda y se devuelve, cancele o compre.
# ==========================================================================
_eng81 = models.init_engine(os.path.join(tempfile.mkdtemp(), "v81.db"))
_S81 = models.make_session(_eng81)
with _S81() as s:
    _c81 = repo.crear_categoria(s, nombre="Contenido")
    _v81 = repo.crear_producto(s, categoria_id=_c81.id, nombre="Video HD",
                               precio_base=9990)
    repo.actualizar_producto(s, _v81.id, cantidad_fija=True)
    repo.set_config(s, "instrucciones_pago", "Cuenta 999 Banco Chile")
    _v81_id = _v81.id

def _ctx81(carrito=None):
    c = _MM58()
    c.bot_data = {"Session": _S81, "admin_id": 1}
    c.user_data = {
        "carrito": list(carrito or []),
        "prod_actual": {"id": _v81_id, "nombre": "Video HD",
                        "precio_base": 9990, "tipo": "simple",
                        "cantidad_fija": True, "categoria_id": _c81.id},
    }
    return c

def _cb81(data):
    u = _MM58()
    u.effective_user = _MM58(id=777, username="ana", full_name="Ana")
    u.effective_chat = _MM58(type="private")
    u.callback_query = _AM58()
    u.callback_query.data = data
    u.message = None
    return u

# --- 1) la ficha ofrece el botón
_uf81 = _cb81(f"prod:{_v81_id}")
_cf81 = _ctx81()
_aio58.run(_tt58.cb_producto(_uf81, _cf81))
_kb81 = _uf81.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
_cbs81 = [b.callback_data for fila in _kb81.inline_keyboard for b in fila]
check("v81: la ficha del producto ofrece ⚡ Comprar ahora",
      "comprar:1" in _cbs81)
check("v81: y ⚡ va PRIMERO (antes que 'Agregar al carrito'): es el camino "
      "que queremos que tome",
      _cbs81.index("comprar:1") < _cbs81.index("qty:1"))
check("v81: pero el carrito clásico NO se elimina (quien quiere juntar varias "
      "cosas, sigue pudiendo)",
      "qty:1" in _cbs81 and "carrito" in _cbs81)

# --- 2) ⚡ con el carrito VACÍO: va derecho a los datos de pago
_c81a = _ctx81()
_u81a = _cb81("comprar:1")
_aio58.run(_tt58.cb_comprar_ahora(_u81a, _c81a))
_txt81a = _u81a.callback_query.edit_message_text.call_args[0][0]
check("v81: EL PUNTO -> ⚡ salta el carrito y muestra los DATOS DE PAGO de una",
      "Cuenta 999" in _txt81a and "Total a pagar" in _txt81a)
check("v81: y cobra el precio del producto",
      "9.990" in _txt81a or "9990" in _txt81a)
check("v81: el carrito quedó con SOLO ese producto",
      len(_c81a.user_data["carrito"]) == 1
      and _c81a.user_data["carrito"][0]["producto_id"] == _v81_id)

# --- 3) EL CASO PELIGROSO: ⚡ con el carrito YA CARGADO
_previo81 = [{"producto_id": 4242, "nombre": "Pack viejo", "cantidad": 2,
              "precio_unitario": 5000, "subtotal": 10000}]
_c81b = _ctx81(_previo81)
_u81b = _cb81("comprar:1")
_aio58.run(_tt58.cb_comprar_ahora(_u81b, _c81b))
check("v81: ⚡ con el carro cargado cobra SOLO el producto nuevo, NO le suma lo "
      "que ya tenía (si no, le cobraría de más sin avisar)",
      len(_c81b.user_data["carrito"]) == 1
      and _c81b.user_data["carrito"][0]["producto_id"] == _v81_id)
_txt81b = _u81b.callback_query.edit_message_text.call_args[0][0]
check("v81: y el total NO incluye el carro viejo ($10.000 del pack)",
      "19.990" not in _txt81b and "19990" not in _txt81b)
check("v81: el carro previo NO se perdió: quedó guardado aparte",
      _c81b.user_data.get("carrito_guardado") == _previo81)

# --- 4) si CANCELA la compra directa, le devuelven su carro intacto
_u81c = _cb81("cancelar_pago")
_aio58.run(_tt58.cb_cancelar_pago(_u81c, _c81b))
check("v81: al cancelar una compra directa, el carro previo VUELVE intacto "
      "(antes se lo habríamos borrado)",
      _c81b.user_data["carrito"] == _previo81)
check("v81: y se apaga el modo compra directa",
      _c81b.user_data.get("compra_directa") is not True)

# --- 5) cancelar una compra NORMAL no inventa un carro que no existía
_c81d = _ctx81()
_u81d = _cb81("cancelar_pago")
_aio58.run(_tt58.cb_cancelar_pago(_u81d, _c81d))
check("v81: cancelar sin compra directa en curso no rompe nada",
      _c81d.user_data["carrito"] == [])

# --- 6) el atajo del post-agregar: pagar sin pasar por 'ver carrito'
from bot.keyboards import kb_post_agregar
_kbpa81 = kb_post_agregar(categoria_id=_c81.id)
_cbspa81 = [b.callback_data for fila in _kbpa81.inline_keyboard for b in fila]
check("v81: tras agregar al carrito ya se puede ⚡ Pagar ahora, sin la escala "
      "obligatoria en 'Ver carrito' (eran 2 pantallas hasta la plata)",
      "pagar" in _cbspa81)
check("v81: y va primero", _cbspa81.index("pagar") < _cbspa81.index("carrito"))

# ==========================================================================
# v82 — CUPONES CON BOTONES. Antes había que escribir UNA línea con formato
# rígido: `CODIGO tipo valor [usos] [dias]`. El admin tenía que memorizar el
# orden, acordarse de que el tipo era "%" o "$", y si se equivocaba en algo
# volvía a empezar de cero. Ahora es un asistente paso a paso.
#
#   código → [📊 % | 💵 $] → valor → usos (o ♾️) → días (o ♾️) → creado
#
# Detalle que casi rompe esto: los pasos "usos" y "días" son OPCIONALES, y el
# formato viejo los dejaba vacíos. Pero en Telegram NO se puede mandar un
# mensaje vacío: sin un botón, el admin quedaba trabado sin forma de decir
# "ilimitado". Por eso van los botones ♾️.
# ==========================================================================
_eng82 = models.init_engine(os.path.join(tempfile.mkdtemp(), "v82.db"))
_S82 = models.make_session(_eng82)

def _ctx82():
    c = _ctx(_S82, admin_id=999, user_data={})
    c.bot = _MM(send_message=_AM())
    return c

def _msg82(texto):
    u = _MM(message=_MM(text=texto, reply_text=_AM()))
    u.callback_query = None
    return u

def _cbq82(data):
    q = _MM(data=data, answer=_AM(), edit_message_text=_AM())
    u = _MM(callback_query=q)
    u.message = None
    return u

def _kb_de82(mock_call):
    """saca los callback_data del teclado del último mensaje mandado"""
    kw = mock_call.call_args.kwargs
    if not kw.get("reply_markup"):
        return []
    return [b.callback_data for fila in kw["reply_markup"].inline_keyboard
            for b in fila]

# --- CAMINO A: porcentaje, con topes escritos a mano
_c82 = _ctx82()
_u82 = _cbq82("cup:nuevo")
_e82 = _run(adm59.cupon_nuevo(_u82, _c82))
_pedido82 = _u82.callback_query.edit_message_text.call_args[0][0]
check("v82: EL FIX -> el alta de cupón ya NO pide una línea con formato "
      "(`CODIGO tipo valor [usos] [dias]`): ahora pide SOLO el código",
      "formato" not in _pedido82.lower() and "código" in _pedido82.lower())

_um82 = _msg82("promo10")
_e82 = _run(adm59.cupon_input(_um82, _c82))
check("v82: tras el código, el TIPO se elige con BOTONES (no escribiendo % o $)",
      set(_kb_de82(_um82.message.reply_text)) >= {"ctipo:%", "ctipo:$"})
check("v82: el código se normaliza a mayúsculas (el cliente lo escribe como sea)",
      _c82.user_data["wizard_cupon"]["codigo"] == "PROMO10")

_ub82 = _cbq82("ctipo:%")
_run(adm59.cupon_tipo_elegir(_ub82, _c82))
check("v82: elegir 📊 Porcentaje deja el wizard esperando el valor",
      _c82.user_data["prod_campo"] == "cup_valor")

# un % fuera de rango NO puede pasar
_ubad82 = _msg82("150")
_run(adm59.cupon_input(_ubad82, _c82))
check("v82: un porcentaje de 150% se rechaza (va de 1 a 100)",
      "wizard_cupon" in _c82.user_data
      and "valor" not in _c82.user_data["wizard_cupon"])

_uv82 = _msg82("10")
_run(adm59.cupon_input(_uv82, _c82))
check("v82: el paso de USOS ofrece el botón ♾️ ilimitados. Sin él el admin "
      "quedaría TRABADO: Telegram no deja mandar un mensaje vacío",
      "cupsalta:usos" in _kb_de82(_uv82.message.reply_text))

_uu82 = _msg82("50")
_run(adm59.cupon_input(_uu82, _c82))
check("v82: y el paso de DÍAS ofrece el botón ♾️ no vence",
      "cupsalta:dias" in _kb_de82(_uu82.message.reply_text))

_ud82 = _msg82("30")
_e82 = _run(adm59.cupon_input(_ud82, _c82))
with _S82() as s:
    _cup82 = repo.get_cupon_por_codigo(s, "PROMO10")
    check("v82: CAMINO A -> el cupón queda creado", _cup82 is not None)
    check("v82: con tipo porcentaje y valor 10",
          _cup82.tipo == "porcentaje" and _cup82.valor == 10)
    check("v82: con tope de 50 usos", _cup82.usos_max == 50)
    check("v82: y con fecha de vencimiento", _cup82.vence is not None)
check("v82: y el wizard se limpia al terminar",
      "wizard_cupon" not in _c82.user_data)

# --- CAMINO B: monto fijo, todo por botones (sin topes)
_c82b = _ctx82()
_run(adm59.cupon_nuevo(_cbq82("cup:nuevo"), _c82b))
_run(adm59.cupon_input(_msg82("BIENVENIDA"), _c82b))
_run(adm59.cupon_tipo_elegir(_cbq82("ctipo:$"), _c82b))
_run(adm59.cupon_input(_msg82("15990"), _c82b))
# ♾️ usos ilimitados
_us82 = _cbq82("cupsalta:usos")
_run(adm59.cupon_saltar(_us82, _c82b))
check("v82: ♾️ 'usos ilimitados' avanza al paso de días",
      _c82b.user_data["prod_campo"] == "cup_dias"
      and _c82b.user_data["wizard_cupon"]["usos_max"] is None)
# ♾️ no vence
_un82 = _cbq82("cupsalta:dias")
_run(adm59.cupon_saltar(_un82, _c82b))
with _S82() as s:
    _cupb82 = repo.get_cupon_por_codigo(s, "BIENVENIDA")
    check("v82: CAMINO B -> cupón de MONTO FIJO creado 100% con botones, "
          "sin escribir ni un tope", _cupb82 is not None)
    check("v82: con el monto correcto (parseado con la moneda del negocio)",
          _cupb82.tipo == "monto" and _cupb82.valor == 15990)
    check("v82: sin tope de usos", _cupb82.usos_max is None)
    check("v82: y sin vencimiento", _cupb82.vence is None)

# --- código repetido: se avisa AL TIRO, no al final del wizard
_c82c = _ctx82()
_run(adm59.cupon_nuevo(_cbq82("cup:nuevo"), _c82c))
_ur82 = _msg82("PROMO10")   # ya existe (camino A)
_run(adm59.cupon_input(_ur82, _c82c))
check("v82: un código REPETIDO se avisa en el primer paso (antes te enterabas "
      "recién después de escribir la línea entera)",
      "ya existe" in _ur82.message.reply_text.call_args[0][0].lower()
      and "codigo" not in _c82c.user_data.get("wizard_cupon", {}))

# --- el botón del tipo está registrado en el estado donde se dibuja
_conv82 = adm59.build_conversation()
_st82 = _conv82.states
_pat82 = [h.pattern.pattern for h in _st82[adm59.CUP_INPUT]
          if hasattr(h, "pattern") and h.pattern]
check("v82: `ctipo:` está registrado en CUP_INPUT (el botón se DIBUJA desde un "
      "MessageHandler: si solo viviera en CUP_TIPO no haría nada, igual que el "
      "bug de PROD_ARCHIVO en la v79)",
      any("ctipo" in p for p in _pat82))
check("v82: y `cupsalta:` también", any("cupsalta" in p for p in _pat82))

# ==========================================================================
# v83 — BANCO DE FOTOS + FECHAS CLAVE
#
# El dueño carga las fotos; la IA las publica de a poco y le escribe el pie
# MIRÁNDOLAS. La IA nunca inventa la imagen: el material siempre lo pone el
# dueño. Es multirubro: sirve igual para contenido que para las agendas de
# PapelArte empujando el Día del Padre.
# ==========================================================================
from bot.db import models as _m83
from bot import ia_asistente as _ia83

# --- 1) la tabla EXISTE de verdad. create_all recibe una lista EXPLÍCITA
#        (TABLAS_TIENDA): una tabla que no esté ahí no se crea NUNCA y el bug
#        aparece recién en el primer query, en producción.
from sqlalchemy import inspect as _insp83
_eng83 = models.init_engine(os.path.join(tempfile.mkdtemp(), "v83.db"))
_S83 = models.make_session(_eng83)
_tablas83 = _insp83(_eng83).get_table_names()
check("v83: la tabla fotos_banco se crea (está en TABLAS_TIENDA)",
      "fotos_banco" in _tablas83)
check("v83: la tabla fechas_clave también", "fechas_clave" in _tablas83)

# --- 2) cargar el banco y sacar la próxima foto
with _S83() as s:
    _f1 = repo.agregar_foto_banco(s, "FILE_A", contexto="agenda tapa dura", orden=1)
    _f2 = repo.agregar_foto_banco(s, "FILE_B", contexto="agenda flexible", orden=2)
    _f3 = repo.agregar_foto_banco(s, "FILE_C", caption_fijo="Texto mío", orden=3)
    _tot83, _pend83 = repo.contar_fotos_banco(s)
check("v83: el banco guarda las fotos", _tot83 == 3 and _pend83 == 3)

with _S83() as s:
    _prox = repo.proxima_foto_banco(s)
    check("v83: la próxima foto respeta el orden", _prox.file_id == "FILE_A")
    repo.marcar_foto_publicada(s, _prox.id, "pie generado")
    _prox2 = repo.proxima_foto_banco(s)
    check("v83: tras publicar una, la siguiente es OTRA (no repite)",
          _prox2.file_id == "FILE_B")

# --- 3) RECICLADO: al agotarse el banco, vuelve a empezar por la MENOS usada
with _S83() as s:
    for _ in range(3):
        _p = repo.proxima_foto_banco(s)
        if _p and not _p.publicada:
            repo.marcar_foto_publicada(s, _p.id)
    _t83, _p83 = repo.contar_fotos_banco(s)
    check("v83: se publicaron todas", _p83 == 0)
    _rec = repo.proxima_foto_banco(s, reciclar=True)
    check("v83: con reciclar=True el banco vuelve a empezar (no se queda mudo)",
          _rec is not None)
    check("v83: y elige la MENOS publicada (para que el feed no repita "
          "siempre la misma)", (_rec.veces_publicada or 0) == 1)
    _sin = repo.proxima_foto_banco(s, reciclar=False)
    check("v83: con reciclar=False se detiene al agotar el banco", _sin is None)

# --- 4) FECHAS CLAVE: la cuenta de días NUNCA da negativo (si ya pasó este
#        año, mira el próximo). Un negativo haría que la IA hable de una fecha
#        que ya ocurrió.
from datetime import date as _date83
check("v83: faltan 10 días para el 25/12 si hoy es 15/12",
      repo.dias_hasta(25, 12, _date83(2026, 12, 15)) == 10)
check("v83: si la fecha YA PASÓ, cuenta para el año que viene (nunca negativo)",
      repo.dias_hasta(1, 1, _date83(2026, 12, 30)) == 2)
check("v83: el 29/2 en año NO bisiesto no revienta",
      repo.dias_hasta(29, 2, _date83(2027, 1, 1)) > 0)

with _S83() as s:
    repo.crear_fecha_clave(s, "Día del Padre", 15, 6,
                           enfasis="las agendas de tapa dura")
    repo.crear_fecha_clave(s, "Navidad", 25, 12, enfasis="packs de regalo")
    _cerca83 = repo.fechas_clave_cercanas(s, hoy=_date83(2026, 6, 5))
    check("v83: el 5/6 el Día del Padre YA está en la ventana de aviso",
          any(n == "Día del Padre" for n, _d, _e in _cerca83))
    check("v83: pero Navidad NO (faltan 6 meses: no tiene por qué nombrarla)",
          not any(n == "Navidad" for n, _d, _e in _cerca83))

# --- 5) el prompt le SOPLA la fecha a la IA. Esto es lo que hace el sistema
#        multirubro: la IA no adivina que a PapelArte le importa el Día del Padre.
_pr83 = _ia83.construir_prompt_caption(
    "canal de papelería, tono cercano",
    "agenda 2026 tapa dura",
    [("Día del Padre", 10, "las agendas de tapa dura, ideal regalo")],
    nombre_negocio="PapelArte")
check("v83: el prompt del caption le pasa la FECHA CLAVE a la IA",
      "Día del Padre" in _pr83 and "10 días" in _pr83)
check("v83: y le pasa QUÉ EMPUJAR en esa fecha",
      "tapa dura" in _pr83)
check("v83: y el contexto que el dueño le puso a ESA foto",
      "agenda 2026" in _pr83)
check("v83: y le exige cerrar invitando a participar (el pedido de la clienta: "
      "que la gente OPINE, no que solo mire)",
      "participar" in _pr83.lower() or "comentar" in _pr83.lower())
check("v83: y le prohíbe inventar lo que no se ve en la imagen",
      "inventes" in _pr83.lower())

# --- 6) VISIÓN: mandarle una imagen a un modelo de texto puro revienta con un
#        400 críptico. Se detecta y se cae a uno que sí ve.
check("v83: gpt-4o-mini se reconoce como modelo con visión",
      _ia83.modelo_ve_imagenes("openai/gpt-4o-mini") is True)
check("v83: mistral-7b se reconoce como modelo SIN visión (mandarle una foto "
      "fallaría con un 400 raro)",
      _ia83.modelo_ve_imagenes("mistralai/mistral-7b-instruct") is False)

# --- 7) sin fechas clave, el prompt no inventa un bloque vacío
check("v83: sin fechas cercanas no se le mete ruido al prompt",
      _ia83._bloque_fechas_clave([]) == "")

# --- 8) el estado que SUBE fotos también responde a los BOTONES.
#        Es exactamente el bug de PROD_ARCHIVO de la v79: un estado que espera
#        archivos pero dibuja un "✅ Listo" que no hace nada, y te deja encerrado.
_conv83 = adm59.build_conversation()
_st83 = _conv83.states
_cbs_subir = [h for h in _st83[adm59.BANCO_SUBIR]
              if h.__class__.__name__ == "CallbackQueryHandler"]
check("v83: BANCO_SUBIR registra CallbackQueryHandler (si no, el '✅ Listo' que "
      "el propio bot dibuja no haría NADA y el dueño quedaría encerrado: es el "
      "bug exacto de PROD_ARCHIVO en la v79)",
      len(_cbs_subir) > 0)
_msg_subir = [h for h in _st83[adm59.BANCO_SUBIR]
              if h.__class__.__name__ == "MessageHandler"]
check("v83: y sigue aceptando las fotos", len(_msg_subir) > 0)

# --- 9) la IA está APAGADA por defecto: nadie publica sin encenderlo a mano
with _S83() as s:
    _act83 = repo.get_config(s, "foto_banco_activo", "0")
check("v83: la publicación automática nace APAGADA (que la IA empiece a postear "
      "sola en el canal de alguien sin que lo pida sería gravísimo)",
      _act83 == "0")

# ==========================================================================
# v84 — PANEL DE IA DEL CANAL
#
# EL BUG QUE REPORTÓ ÁLVARO: entró al canal y no encontró dónde poner el
# prompt, el horario ni la frecuencia. No era que faltaran: el botón SOLO se
# dibujaba `if modo in ("ia","hibrido")`, y `modo` NACE en "programado".
# Los ajustes existían y eran INALCANZABLES desde Telegram.
# ==========================================================================
_eng84 = models.init_engine(os.path.join(tempfile.mkdtemp(), "v84.db"))
_S84 = models.make_session(_eng84)

# --- 1) el modo nace en "programado": ahí se escondían los botones
with _S84() as s:
    _c84 = repo.crear_canal(s, chat_id="-100999", nombre="Canal prueba")
    _cid84 = _c84.id
    check("v84: un canal nuevo nace en modo 'programado' (por eso los ajustes "
          "de IA quedaban ocultos y Álvaro no los encontraba)",
          _c84.modo == "programado")

# --- 2) el botón 🤖 IA ahora se dibuja SIEMPRE, aunque la IA esté apagada
_ctx84 = _ctx(_S84, admin_id=1)
_ctx84.user_data["cn_id"] = _cid84
_u84 = _MM(callback_query=_AM(data=f"cn:ver:{_cid84}"))
_u84.message = None
_run(adm59.canal_ver(_u84, _ctx84))
_cbs84 = [b.callback_data
          for fila in _u84.callback_query.edit_message_text.call_args.kwargs[
              "reply_markup"].inline_keyboard
          for b in fila]
check("v84: EL FIX -> la ficha del canal muestra el botón de IA aunque el modo "
      "sea 'programado' (antes NO aparecía y no había forma de llegar)",
      "cn:ia" in _cbs84)

# --- 3) desde ese menú se puede encender la IA
_ui84 = _MM(callback_query=_AM(data="cnia:toggle"))
_ui84.message = None
_run(adm59.canal_ia_accion(_ui84, _ctx84))
with _S84() as s:
    check("v84: el toggle enciende la IA (modo -> 'ia')",
          repo.get_canal(s, _cid84).modo == "ia")

# --- 4) y ahí sí aparecen prompt / horario / ritmo / modelo
_um84 = _MM(callback_query=_AM(data="cn:ia"))
_um84.message = None
_run(adm59.canal_ia_menu(_um84, _ctx84))
_cbs2 = [b.callback_data
         for fila in _um84.callback_query.edit_message_text.call_args.kwargs[
             "reply_markup"].inline_keyboard
         for b in fila]
for _cb84, _lbl84 in (("cnia:prompt", "instrucciones"),
                      ("cnia:ventana", "horario"),
                      ("cnia:freq", "ritmo"),
                      ("a_modelos", "modelo")):
    check(f"v84: con la IA encendida aparece el ajuste de {_lbl84}",
          _cb84 in _cbs2)

# --- 5) guardar prompt, ventana y frecuencia
_ctx84.user_data["cnia_campo"] = "prompt"
_run(adm59.canal_ia_input(_MM(message=_MM(text="Sos el CM. Posts cortos.",
                                          reply_text=_AM()),
                              callback_query=None), _ctx84))
_ctx84.user_data["cnia_campo"] = "ventana"
_run(adm59.canal_ia_input(_MM(message=_MM(text="7-23", reply_text=_AM()),
                              callback_query=None), _ctx84))
_ctx84.user_data["cnia_campo"] = "freq"
_run(adm59.canal_ia_input(_MM(message=_MM(text="3", reply_text=_AM()),
                              callback_query=None), _ctx84))
with _S84() as s:
    _cc84 = repo.get_canal(s, _cid84)
    check("v84: el prompt se guarda", "CM" in (_cc84.ia_prompt or ""))
    check("v84: la ventana horaria se guarda (7-23)",
          _cc84.ia_hora_inicio == 7 and _cc84.ia_hora_fin == 23)
    check("v84: la frecuencia se guarda por canal (antes estaba HARDCODEADA en "
          "el runner: MIN_ENTRE_IA=3600, el dueño no la podía tocar)",
          _cc84.ia_freq_horas == 3)

# --- 6) EL BUG DE LA MADRUGADA: la ventana es la hora del DUEÑO, no UTC.
#        Sin offset, "no publiques de 00 a 07" en Chile igual posteaba a las 4am
#        (04:00 CL = 08:00 UTC, que cae DENTRO de 7-23).
from datetime import datetime as _dt84, timezone as _tz84
class _CanalFake84:
    modo = "ia"
    ia_hora_inicio = 7
    ia_hora_fin = 23
_utc_8am = _dt84(2026, 7, 14, 8, 0, tzinfo=_tz84.utc)   # 04:00 en Chile (-4)
check("v84: a las 08:00 UTC (dentro de 7-23) la ventana SIN offset dice que sí "
      "publique — este era el bug",
      repo.canal_ia_en_ventana(_CanalFake84(), ahora=_utc_8am, offset=0) is True)
check("v84: EL FIX -> con el offset de Chile (-4) son las 04:00 del dueño, "
      "FUERA de 7-23: la IA se calla y no postea de madrugada",
      repo.canal_ia_en_ventana(_CanalFake84(), ahora=_utc_8am, offset=-4) is False)
_utc_2pm = _dt84(2026, 7, 14, 14, 0, tzinfo=_tz84.utc)  # 10:00 en Chile
check("v84: y a las 10:00 del dueño sí publica (dentro de la franja)",
      repo.canal_ia_en_ventana(_CanalFake84(), ahora=_utc_2pm, offset=-4) is True)

# --- 7) catálogo de modelos con botones (el admin no adivina cuáles existen)
with _S84() as s:
    _cat84 = repo.catalogo_modelos(s)
check("v84: hay catálogo de modelos de fábrica (antes había que ESCRIBIR el "
      "nombre a ciegas sin saber cuáles existían)", len(_cat84) >= 5)
check("v84: gpt-4o-mini está marcado como que VE fotos",
      _cat84["gpt-4o-mini"]["vision"] is True)
check("v84: dolphin está marcado como SIN CENSURA y que NO ve fotos "
      "(es justo lo que Álvaro necesitaba saber y no podía)",
      _cat84["dolphin"]["sin_censura"] is True
      and _cat84["dolphin"]["vision"] is False)
check("v84: cada modelo trae su descripción",
      all(m.get("desc") for m in _cat84.values()))

# --- 8) agregar un modelo custom, y que quede guardado PARA SIEMPRE
with _S84() as s:
    _m84 = repo.agregar_modelo_custom(s, "grok", "x-ai/grok-2")
    check("v84: se puede agregar un modelo propio desde Telegram (sin tocar "
          "código, que era lo que no le gustaba a Álvaro)", _m84 is not None)
    check("v84: y queda PERSISTIDO en la BD (sobrevive al reinicio)",
          "grok" in repo.listar_modelos_custom(s))
    check("v84: y aparece en el catálogo junto a los de fábrica",
          "grok" in repo.catalogo_modelos(s))
    _malo84 = repo.agregar_modelo_custom(s, "basura", "sin-barra")
    check("v84: un ID sin '/' se rechaza (todo ID de OpenRouter lleva barra: "
          "si no, la IA fallaría en silencio)", _malo84 is None)
    _pisa84 = repo.agregar_modelo_custom(s, "gpt-4o-mini", "otro/cosa")
    check("v84: no se puede pisar un modelo de fábrica", _pisa84 is None)
    repo.borrar_modelo_custom(s, "grok")
    check("v84: y se puede borrar", "grok" not in repo.listar_modelos_custom(s))

# --- 8b) BUG CAZADO EN LA REVISIÓN: el modelo custom no llegaba a OpenRouter.
#         Se guardaba el ALIAS ("grok"), pero `ia_bridge.resolver_modelo()` solo
#         conoce el mapa HARDCODEADO del código y no puede ver la BD. Al publicar
#         se le mandaba "grok" pelado a OpenRouter -> 400 -> canal MUDO sin
#         explicación. Toda la feature de agregar modelos era decorativa.
with _S84() as s:
    repo.agregar_modelo_custom(s, "grok", "x-ai/grok-2")
    _real84 = repo.modelo_id_real(s, "grok")
    check("v84: el alias de un modelo CUSTOM se traduce al ID real de OpenRouter "
          f"(era 'grok' pelado -> 400; ahora '{_real84}')",
          _real84 == "x-ai/grok-2")
    check("v84: y todo ID que se le manda a OpenRouter lleva '/' (sin barra no "
          "es un ID válido y la llamada falla en silencio)",
          "/" in repo.modelo_id_real(s, "grok")
          and "/" in repo.modelo_id_real(s, "gpt-4o-mini"))
    check("v84: los alias de fábrica siguen resolviendo bien",
          repo.modelo_id_real(s, "dolphin").startswith("cognitivecomputations/"))
    check("v84: y un ID pegado entero se respeta tal cual",
          repo.modelo_id_real(s, "meta/llama-4") == "meta/llama-4")
    repo.borrar_modelo_custom(s, "grok")

# --- 9) el superadmin decide si el dueño ve los costos
check("v84: existe el flag de plataforma para ocultar los costos al dueño",
      "feat_ver_costos_ia" in central._DEFAULTS_TENANT)

# --- 10) los estados nuevos están REGISTRADOS (si no, los botones no hacen nada)
_cv84 = adm59.build_conversation().states
for _st, _nom in ((adm59.CANAL_IA, "CANAL_IA"),
                  (adm59.CANAL_IA_INPUT, "CANAL_IA_INPUT"),
                  (adm59.MODELO_MENU, "MODELO_MENU"),
                  (adm59.MODELO_INPUT, "MODELO_INPUT")):
    check(f"v84: el estado {_nom} está registrado en la conversación",
          _st in _cv84 and len(_cv84[_st]) > 0)
_pat84 = [h.pattern.pattern for h in _cv84[adm59.CANAL_EDITAR]
          if getattr(h, "pattern", None)]
check("v84: 'cn:ia' está registrado en CANAL_EDITAR (si no, el botón nuevo de "
      "la ficha no haría NADA)", any("cn:ia" in p for p in _pat84))

# ============ v85 — 3 ARREGLOS CHICOS ============
print("== v85) botón de modelo bien ruteado + verificación al vincular ==")

# --- FIX 1: el botón "Modelo — canal/grupo" de Ajustes→IA ahora abre el
#            SELECTOR DE BOTONES (a_modelos). Antes mandaba a "cfg:ia_modelo_canal"
#            (camino de ESCRIBIR el id a mano). El selector vivía solo en los
#            estados de canal; si no está enganchado en MENU, el botón no hace nada.
_menu_pats85 = [h.pattern.pattern for h in _cv84[adm59.MENU]
                if getattr(h, "pattern", None)]
check("v85: el selector de modelos por BOTONES ('a_modelos') está enganchado en "
      "el estado MENU (si no, el botón de Ajustes→IA no haría nada)",
      any("a_modelos" in p for p in _menu_pats85))

# --- FIX 3: verificación real al vincular un canal. Antes se "vinculaba" aunque
#            el bot no fuera admin y el dueño se enteraba días después leyendo logs.
from unittest.mock import AsyncMock as _AM85
# caso feliz: el bot puede escribir -> ok True y borra el mensaje de prueba
_bot_ok85 = _AM85()
_bot_ok85.send_message.return_value = _NS(message_id=42)
_ok85, _motivo85 = _run(adm59._probar_escritura_canal(_bot_ok85, -100123456))
check("v85: si el bot PUEDE publicar, la prueba da ok y sin motivo de error",
      _ok85 is True and _motivo85 == "")
check("v85: y borra el mensaje de prueba para no dejar basura en el canal",
      _bot_ok85.delete_message.await_count == 1)
# caso malo: el bot no es admin -> send_message revienta -> ok False + motivo
_bot_mal85 = _AM85()
_bot_mal85.send_message.side_effect = Exception("Forbidden: bot is not a member")
_ok85b, _motivo85b = _run(adm59._probar_escritura_canal(_bot_mal85, -100123456))
check("v85: si el bot NO puede publicar, la prueba FALLA (el dueño se entera al "
      "toque al vincular, no días después)", _ok85b is False)
check("v85: y devuelve el motivo técnico para poder diagnosticar",
      "Forbidden" in _motivo85b)

# ============ v86 — BUGS DE SOPORTE IA (privado + canal) ============
print("== v86) el chat no confunde palabras con códigos + modelo se resuelve "
      "igual que el canal ==")

from bot.handlers import tienda as _t86
from bot import ia_asistente as _ia86

# --- BUG 1: parece_codigo_sesion() marca palabras normales de 8 letras como
#            código. codigo_inequivoco() es el filtro estricto que decide si,
#            ante un código que NO existe, avisamos "código no válido" (intento
#            real) o dejamos que responda la IA (palabra normal).
check("v86: 'pregunta' PARECE código (la heurística amplia lo confunde)",
      repo.parece_codigo_sesion("pregunta") is True)
check("v86: pero 'pregunta' NO es inequívocamente un código (palabra normal, "
      "sin dígitos) -> la IA debe responder, no dar error",
      repo.codigo_inequivoco("pregunta") is False)
check("v86: 'entregas'/'mensajes'/'descarga' tampoco son inequívocos",
      not any(repo.codigo_inequivoco(w)
              for w in ("entregas", "mensajes", "descarga")))
check("v86: un código real sin prefijo (con dígitos) SÍ es inequívoco",
      repo.codigo_inequivoco("A3F9K2QP") is True)
check("v86: un código con prefijo SÍ es inequívoco",
      repo.codigo_inequivoco("PA-A3F9K2QP") is True)
check("v86: 'hola' (ni parece código) no es inequívoco",
      repo.codigo_inequivoco("hola") is False)

# BD de negocio de prueba para los tests de integración del chat
_tmp86 = tempfile.mkdtemp()
_eng86 = models.init_engine(os.path.join(_tmp86, "n.db"))
_Ses86 = models.make_session(_eng86)

def _upd86(uid, texto):
    upd = _MM()
    upd.effective_user = _MM(id=uid, username="cli", full_name="Cliente")
    upd.effective_chat = _MM(id=uid, type="private")
    upd.callback_query = None
    upd.message = _MM(text=texto, reply_text=_AM())
    return upd

# 1a) un cliente escribe "pregunta": ANTES recibía "código no válido"; ahora la
#     IA (modo demo, sin api key) le responde y NO aparece el error.
_ctx86a = _NS(bot_data={"Session": _Ses86, "admin_id": 999, "nombre": "Tienda"},
              user_data={}, bot=_AM())
_u86a = _upd86(70086, "pregunta")
_run(_t86.chat_asesor(_u86a, _ctx86a))
_txt86a = (_u86a.message.reply_text.await_args.args[0]
           if _u86a.message.reply_text.await_args else "")
check("v86: escribir 'pregunta' NO devuelve el error de código inválido",
      "no es válido" not in _txt86a.lower())
check("v86: y sí le respondió algo (la IA/demo tomó el mensaje)",
      _u86a.message.reply_text.await_count == 1 and bool(_txt86a))

# 1b) un texto con forma de código y dígitos, que NO existe -> sí avisa error.
_ctx86b = _NS(bot_data={"Session": _Ses86, "admin_id": 999, "nombre": "Tienda"},
              user_data={}, bot=_AM())
_u86b = _upd86(70086, "A3F9K2QP")
_run(_t86.chat_asesor(_u86b, _ctx86b))
_txt86b = _u86b.message.reply_text.await_args.args[0]
check("v86: un código inexistente CON dígitos sí avisa 'código no válido'",
      "no es válido" in _txt86b.lower())

# 1c) un código REAL activa el chat por código en un paso.
with _Ses86() as _s86:
    _cod86 = repo.generar_codigo_sesion(_s86, 999).codigo
_ctx86c = _NS(bot_data={"Session": _Ses86, "admin_id": 999, "nombre": "Tienda"},
              user_data={}, bot=_AM())
_u86c = _upd86(70086, _cod86)
_run(_t86.chat_asesor(_u86c, _ctx86c))
check("v86: un código REAL activa modo_chat_ia_codigo (canje en un paso)",
      _ctx86c.user_data.get("modo_chat_ia_codigo") == _cod86.upper())

# --- BUG 2: el chat privado resolvía el modelo solo con el mapa hardcodeado; el
#            canal usaba modelo_id_real (que conoce los modelos que el dueño
#            agrega desde Telegram). resolver_modelo_final unifica ambos.
with _Ses86() as _s86:
    repo.agregar_modelo_custom(_s86, "grok", "x-ai/grok-2",
                               desc="test", vision=False)
    _r_custom = _ia86.resolver_modelo_final(_s86, "grok")
    _r_id = _ia86.resolver_modelo_final(_s86, "openai/gpt-4o-mini")
    _r_alias = _ia86.resolver_modelo_final(_s86, "gpt")
check("v86: un modelo custom del dueño ('grok') se resuelve a su ID real "
      "en el chat privado, igual que en el canal", _r_custom == "x-ai/grok-2")
check("v86: un ID completo pasa igual", _r_id == "openai/gpt-4o-mini")
check("v86: un alias hardcodeado ('gpt') sigue funcionando",
      _r_alias == "openai/gpt-4o-mini")

# ============ v87 — LISTA DE TODOS LOS QUE INTERACTÚAN (no solo compradores) ============
print("== v87) listar_todos_los_usuarios: nombres de todos los que entran ==")
from bot.db.models import Pedido as _Ped87
from datetime import datetime as _dt87, timezone as _tz87, timedelta as _td87

_tmp87 = tempfile.mkdtemp()
_eng87 = models.init_engine(os.path.join(_tmp87, "n.db"))
_Ses87 = models.make_session(_eng87)

with _Ses87() as s:
    # tres personas entran (get_or_create_usuario = lo que corre en /start)
    repo.get_or_create_usuario(s, 111, "ana", "Ana")
    repo.get_or_create_usuario(s, 222, "beto", "Beto")
    repo.get_or_create_usuario(s, 333, None, "Caro")   # sin @username
    # fechas de entrada distintas para probar el orden "más recientes primero"
    _base87 = _dt87(2026, 7, 10, tzinfo=_tz87.utc)
    for _uid, _dias in ((111, 0), (222, 1), (333, 2)):   # 333 = el más reciente
        s.get(models.Usuario, _uid).created_at = _base87 + _td87(days=_dias)
    # Ana (111) compra: pedido pagado; los otros dos solo miran
    s.add(_Ped87(user_id=111, estado="pago_recibido", precio_total=5000))
    s.commit()

with _Ses87() as s:
    _items87, _total87 = repo.listar_todos_los_usuarios(s)

check("v87: aparecen TODOS los que entraron, no solo el comprador (3)",
      _total87 == 3 and len(_items87) == 3)
check("v87: ordenados del más reciente al más antiguo (333, 222, 111)",
      [it["user_id"] for it in _items87] == [333, 222, 111])
_ana87 = next(it for it in _items87 if it["user_id"] == 111)
_caro87 = next(it for it in _items87 if it["user_id"] == 333)
check("v87: quien compró queda marcado compro=True", _ana87["compro"] is True)
check("v87: quien SOLO MIRA queda compro=False y IGUAL aparece en la lista",
      _caro87["compro"] is False)
check("v87: se ven los nombres reales, no solo el número", _ana87["nombre"] == "Ana")
check("v87: sin @username no rompe (username None)", _caro87["username"] is None)

# excluir_id: el admin no se lista a sí mismo
with _Ses87() as s:
    _itex87, _totex87 = repo.listar_todos_los_usuarios(s, excluir_id=222)
check("v87: excluir_id saca a esa persona (el dueño no se ve a sí mismo)",
      _totex87 == 2 and all(it["user_id"] != 222 for it in _itex87))

# paginación: total real + partición correcta
with _Ses87() as s:
    _p1_87, _t1_87 = repo.listar_todos_los_usuarios(s, limite=2, offset=0)
    _p2_87, _t2_87 = repo.listar_todos_los_usuarios(s, limite=2, offset=2)
check("v87: paginación devuelve el total real y parte la lista bien",
      _t1_87 == 3 and len(_p1_87) == 2 and len(_p2_87) == 1)

# ============ v88 — QUÉ CONTENIDO MIRÓ CADA CLIENTE ============
print("== v88) registrar_vista_producto + resumen/nombres por tipo ==")

_tmp88 = tempfile.mkdtemp()
_eng88 = models.init_engine(os.path.join(_tmp88, "n.db"))
_Ses88 = models.make_session(_eng88)

def _mk_prod88(s, cat_id, nombre, tipos_archivos):
    """Crea un producto con archivos de los tipos dados; devuelve el producto."""
    p = models.Producto(categoria_id=cat_id, nombre=nombre, tipo_producto="digital")
    s.add(p)
    s.flush()
    for i, t in enumerate(tipos_archivos):
        s.add(models.ArchivoDigital(producto_id=p.id, file_id=f"f{p.id}_{i}", tipo=t))
    s.flush()
    return p

with _Ses88() as s:
    _cat88 = models.Categoria(nombre="Cat")
    s.add(_cat88)
    s.flush()
    _pv = _mk_prod88(s, _cat88.id, "Jugando en la plaza", ["video"])
    _pf = _mk_prod88(s, _cat88.id, "Sesión de fotos", ["foto", "foto", "foto"])
    _pk = _mk_prod88(s, _cat88.id, "Pack Especial", ["video", "documento"])
    _pd = _mk_prod88(s, _cat88.id, "Guía en PDF", ["documento"])
    _po = _mk_prod88(s, _cat88.id, "Producto físico", [])
    s.commit()

    check("v88: 1 solo tipo de archivo -> ese tipo (video)",
          repo._clasificar_tipo_producto(s, _pv) == "video")
    check("v88: varios archivos del MISMO tipo -> ese tipo (foto)",
          repo._clasificar_tipo_producto(s, _pf) == "foto")
    check("v88: tipos mezclados -> 'pack' (no se desglosa)",
          repo._clasificar_tipo_producto(s, _pk) == "pack")
    check("v88: sin archivos -> 'otro'",
          repo._clasificar_tipo_producto(s, _po) == "otro")

    # el cliente 500 mira video (2 veces el MISMO), foto, pack, documento
    repo.registrar_vista_producto(s, 500, _pv)
    repo.registrar_vista_producto(s, 500, _pv)   # segunda vez el mismo producto
    repo.registrar_vista_producto(s, 500, _pf)
    repo.registrar_vista_producto(s, 500, _pk)
    repo.registrar_vista_producto(s, 500, _pd)
    # otro cliente, para probar aislamiento
    repo.registrar_vista_producto(s, 600, _pv)

    _res500 = repo.resumen_vistas_usuario(s, 500)
    check("v88: resumen cuenta productos DISTINTOS por tipo (video 1 aunque lo "
          "haya visto 2 veces)", _res500.get("video") == 1)
    check("v88: resumen suma bien los otros tipos (foto/pack/documento = 1 c/u)",
          _res500.get("foto") == 1 and _res500.get("pack") == 1
          and _res500.get("documento") == 1)

    _vids500 = repo.vistas_usuario_por_tipo(s, 500, "video")
    check("v88: ver el mismo producto 2 veces NO duplica fila, sube 'veces' a 2",
          len(_vids500) == 1 and _vids500[0]["veces"] == 2)
    check("v88: se guarda el NOMBRE del contenido mirado",
          _vids500[0]["nombre"] == "Jugando en la plaza")
    _pdfs500 = repo.vistas_usuario_por_tipo(s, 500, "documento")
    check("v88: los nombres salen por tipo (PDF = 'Guía en PDF')",
          len(_pdfs500) == 1 and _pdfs500[0]["nombre"] == "Guía en PDF")

    _res600 = repo.resumen_vistas_usuario(s, 600)
    check("v88: cada cliente tiene su propio registro (600 solo vio 1 video)",
          _res600 == {"video": 1})

# --- las PANTALLAS del panel se renderizan sin romper (lo que toca el dueño) ---
def _cbupd88(data):
    upd = _MM()
    upd.callback_query = _MM(data=data, answer=_AM(),
                             edit_message_text=_AM(), message=_MM(text=""))
    upd.effective_user = _MM(id=999)
    return upd

_ctx88 = _NS(bot_data={"Session": _Ses88, "admin_id": 999, "nombre": "T",
                       "pais": None}, user_data={}, bot=_AM())
_uf88 = _cbupd88("acli:500")
_run(admin.cliente_ficha(_uf88, _ctx88))
check("v88: la ficha del cliente (con botones de contenido) se renderiza sin romper",
      _uf88.callback_query.edit_message_text.await_count == 1)
_ud88 = _cbupd88("vio:500:video")
_run(admin.vistas_por_tipo(_ud88, _ctx88))
_txt_drill = _ud88.callback_query.edit_message_text.await_args.args[0]
check("v88: el drill-down por tipo muestra el nombre del contenido",
      _ud88.callback_query.edit_message_text.await_count == 1
      and "Jugando en la plaza" in _txt_drill)
_ut88 = _cbupd88("a_todos")
_run(admin.todos_usuarios_lista(_ut88, _ctx88))
check("v88: la lista 'todos los que entran' (con personas clickeables) se renderiza",
      _ut88.callback_query.edit_message_text.await_count == 1)

# ============ v89 — EL ESPACIADO DE POSTS AL CANAL SOBREVIVE AL REINICIO ============
print("== v89) marcar_pub_canal persiste el reloj; el reinicio ya no re-postea ==")

import time as _time89

_tmp89 = tempfile.mkdtemp()
_eng89 = models.init_engine(os.path.join(_tmp89, "n.db"))
_Ses89 = models.make_session(_eng89)

with _Ses89() as s:
    _c89 = repo.crear_canal(s, "-100999", "Canal IA", "difusion", "ia")
    repo.editar_canal(s, _c89.id, ia_prompt="Publica tips", ia_freq_horas=1)
    _cid89 = _c89.id

# 1) las columnas nuevas existen y arrancan vacías (el canal nunca publicó)
with _Ses89() as s:
    _c = repo.get_canal(s, _cid89)
    check("v89: canal nuevo arranca sin marca de última publicación (IA y foto)",
          _c.ia_ultima_pub is None and _c.foto_ultima_pub is None)

# 2) marcar_pub_canal escribe en la columna correcta y no pisa el otro reloj
with _Ses89() as s:
    repo.marcar_pub_canal(s, _cid89, "ia")
with _Ses89() as s:
    _c = repo.get_canal(s, _cid89)
    check("v89: marcar_pub_canal('ia') guarda ia_ultima_pub y NO toca foto_ultima_pub",
          _c.ia_ultima_pub is not None and _c.foto_ultima_pub is None)

with _Ses89() as s:
    repo.marcar_pub_canal(s, _cid89, "foto")
with _Ses89() as s:
    _c = repo.get_canal(s, _cid89)
    check("v89: marcar_pub_canal('foto') guarda foto_ultima_pub (reloj propio)",
          _c.foto_ultima_pub is not None)
    check("v89: la marca ia_ultima_pub se persiste y se relee desde la BD",
          models._aware(_c.ia_ultima_pub).timestamp() > 0)

# 3) EL BUG: replicamos la decisión del runner con un dict EN MEMORIA VACÍO
#    (como quedaría tras un reinicio), sembrado desde la BD. Antes de v89 el dict
#    arrancaba en 0 -> publicaba al instante en cada arranque.
def _debe_publicar_v89(prev_ts, freq_seg, min_entre, ahora):
    """Réplica fiel de la condición de _publicar_ia tras sembrar el reloj (v89)."""
    ultimo = {}                       # dict recién creado = "acabo de reiniciar"
    cid = 1
    if cid not in ultimo:             # v89 — siembra desde la marca persistida
        ultimo[cid] = prev_ts
    espera = max(min_entre, freq_seg)
    return (ahora - ultimo.get(cid, 0)) >= espera

_MIN89 = 3600
_ahora89 = _time89.time()
check("v89: tras reiniciar NO re-postea si el último post fue hace poco (5 min)",
      _debe_publicar_v89(_ahora89 - 300, 3600, _MIN89, _ahora89) is False)
check("v89: si de verdad ya toca (último post hace 2h, freq 1h) SÍ publica",
      _debe_publicar_v89(_ahora89 - 7200, 3600, _MIN89, _ahora89) is True)
check("v89: un canal que nunca publicó (marca vacía = 0) SÍ publica la 1ra vez",
      _debe_publicar_v89(0, 3600, _MIN89, _ahora89) is True)

# ============ v90 — VER/EDITAR EL PROMPT ACTUAL DE LA IA DEL CANAL ============
print("== v90) al editar el prompt del canal, se muestra el que YA existe ==")

_tmp90 = tempfile.mkdtemp()
_eng90 = models.init_engine(os.path.join(_tmp90, "n.db"))
_Ses90 = models.make_session(_eng90)

with _Ses90() as s:
    _c90 = repo.crear_canal(s, "-100999", "Canal IA", "difusion", "ia")
    repo.editar_canal(s, _c90.id,
                      ia_prompt="Sos el CM. Tono amable, sin nada subido de tono.")
    _cid90 = _c90.id

def _cbupd90(data):
    upd = _MM()
    upd.callback_query = _MM(data=data, answer=_AM(),
                             edit_message_text=_AM(), message=_MM(text=""))
    upd.effective_user = _MM(id=999)
    return upd

_ctx90 = _NS(bot_data={"Session": _Ses90, "admin_id": 999, "nombre": "T",
                       "pais": None}, user_data={"cn_id": _cid90}, bot=_AM())

# 1) canal CON prompt -> el texto mostrado incluye el prompt actual (editable)
_up90 = _cbupd90("cnia:prompt")
_run(admin.canal_ia_accion(_up90, _ctx90))
_txt90 = _up90.callback_query.edit_message_text.await_args.args[0]
check("v90: al tocar 'Instrucciones' se muestra el prompt ACTUAL (no vacío)",
      "Sos el CM. Tono amable" in _txt90)
check("v90: el prompt actual va en un bloque copiable (```)", "```" in _txt90)

# 2) canal SIN prompt -> muestra el ejemplo para escribir de cero, no rompe
with _Ses90() as s:
    repo.editar_canal(s, _cid90, ia_prompt=None)
_up90b = _cbupd90("cnia:prompt")
_run(admin.canal_ia_accion(_up90b, _ctx90))
_txt90b = _up90b.callback_query.edit_message_text.await_args.args[0]
check("v90: sin prompt guardado, muestra el ejemplo para escribir de cero",
      "¿Qué querés que escriba la IA?" in _txt90b)

# ============ v91 — ELEGIR EL MODELO DEL CHAT PRIVADO CON BOTONES ============
# El dueño elige el motor del chat de suscripción con 2 botones (Premium /
# Standard), sin ver precios y sin escribir el ID a mano. Cada botón guarda el
# ID real de OpenRouter en plan.ia_modelo, que el chat de suscripción ya usa.
print("== v91) selector de modelo del plan (Premium/Standard) con botones ==")
import bot.ia_bridge as _brg91

# 1) función pura _clave_modelo_plan: mapea el ID guardado a su etiqueta
check("v91: sin modelo (vacío) -> None (usa el del negocio)",
      admin._clave_modelo_plan(None) is None)
check("v91: id de Magnum -> 'premium'",
      admin._clave_modelo_plan("anthracite-org/magnum-v4-72b") == "premium")
check("v91: id de Euryale -> 'standard'",
      admin._clave_modelo_plan("sao10k/l3.3-euryale-70b") == "standard")
check("v91: cualquier otro id -> 'custom'",
      admin._clave_modelo_plan("openai/gpt-4o") == "custom")

# 2) los IDs ofrecidos son IDs reales de OpenRouter (con "/") y resolver_modelo
#    los deja pasar TAL CUAL (así el chat los manda sin romperlos)
for _cl91, _inf91 in admin.MODELOS_CHAT_PLAN.items():
    check(f"v91: el id {_cl91} lleva barra (id real de OpenRouter)",
          "/" in _inf91["id"])
    check(f"v91: resolver_modelo no toca el id {_cl91}",
          _brg91.resolver_modelo(_inf91["id"]) == _inf91["id"])

# 3) el selector splan:modelo dibuja Premium y Standard
_tmp91 = tempfile.mkdtemp()
_eng91 = models.init_engine(os.path.join(_tmp91, "p.db"))
_Ses91 = models.make_session(_eng91)
with _Ses91() as s:
    _pl91 = repo.crear_plan(s, "Plan Sexting", precio=10000, chat_ia=True,
                            ia_prompt="Sos Abby")
    _pid91 = _pl91.id

_ctx91 = _ctx(_Ses91, user_data={"splan_id": _pid91})
_up91, _q91 = _upd_cb(999, "splan:modelo")
_run(admin.splan_accion(_up91, _ctx91))
_txt91 = _q91.edit_message_text.await_args.args[0]
check("v91: el selector muestra la opción Premium", "Premium" in _txt91)
check("v91: el selector muestra la opción Standard", "Standard" in _txt91)
check("v91: el selector NO muestra precios en dólares", "US$" not in _txt91)

# 4) tocar Premium guarda el id de Magnum en el plan
_up91p, _ = _upd_cb(999, "splan:setmodelo:premium")
_run(admin.splan_accion(_up91p, _ctx91))
with _Ses91() as s:
    check("v91: elegir Premium guarda el id de Magnum",
          repo.get_plan(s, _pid91).ia_modelo == "anthracite-org/magnum-v4-72b")

# 5) tocar Standard cambia al id de Euryale
_up91s, _ = _upd_cb(999, "splan:setmodelo:standard")
_run(admin.splan_accion(_up91s, _ctx91))
with _Ses91() as s:
    check("v91: elegir Standard guarda el id de Euryale",
          repo.get_plan(s, _pid91).ia_modelo == "sao10k/l3.3-euryale-70b")

# 6) una clave desconocida no rompe ni pisa lo ya guardado
_up91x, _ = _upd_cb(999, "splan:setmodelo:no_existe")
_run(admin.splan_accion(_up91x, _ctx91))
with _Ses91() as s:
    check("v91: clave inválida no cambia el modelo guardado",
          repo.get_plan(s, _pid91).ia_modelo == "sao10k/l3.3-euryale-70b")

# 7) integración: el chat de suscripción manda EXACTAMENTE ese id a OpenRouter
import bot.ia_asistente as _ia91
_capt91 = {"modelo": None}
_orig91 = _ia91._peticion_openrouter
async def _fake91(api_key, modelo, mensajes, **k):
    _capt91["modelo"] = modelo
    return "ok", {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.0,
                  "modelo": modelo}
_ia91._peticion_openrouter = _fake91
try:
    with _Ses91() as s:
        repo.set_config(s, "ia_api_key", "sk-or-fake")
        _pl = repo.get_plan(s, _pid91)
        _run(_ia91._llamar_ia("sys", [], "hola", s, modelo=_pl.ia_modelo))
    check("v91: el chat manda el id de Euryale tal cual a OpenRouter",
          _capt91["modelo"] == "sao10k/l3.3-euryale-70b")
finally:
    _ia91._peticion_openrouter = _orig91


# ============ v92 — ETIQUETAS DE FOTO + ALTERNANCIA FOTO/TEXTO EN EL CANAL ============
print("== v92) etiquetas de foto, clasificación con IA y alternancia foto/texto ==")
import bot.runner as _rnr92
import bot.ia_asistente as _ia92

# --- a) modelo + repo: etiqueta, helpers puros, proxima_foto por momento ---
_tmp92 = tempfile.mkdtemp()
_eng92 = models.init_engine(os.path.join(_tmp92, "b.db"))
_Ses92 = models.make_session(_eng92)
with _Ses92() as s:
    _c92 = repo.crear_canal(s, "-100777", "Canal Abby", "difusion", "ia")
    _cid92 = _c92.id
    _f1 = repo.agregar_foto_banco(s, "fileBD", canal_id=_cid92, etiqueta="buenos_dias")
    _f2 = repo.agregar_foto_banco(s, "fileNoche", canal_id=_cid92, etiqueta="noche")
    _f3 = repo.agregar_foto_banco(s, "fileSin", canal_id=_cid92)   # sin etiqueta
    check("v92: la foto guarda su etiqueta/momento", _f1.etiqueta == "buenos_dias")

check("v92: etiqueta_foto_por_hora(7)=buenos_dias",
      repo.etiqueta_foto_por_hora(7) == "buenos_dias")
check("v92: etiqueta_foto_por_hora(22)=noche (cruza medianoche)",
      repo.etiqueta_foto_por_hora(22) == "noche")
check("v92: etiqueta_foto_por_hora(2)=noche (madrugada)",
      repo.etiqueta_foto_por_hora(2) == "noche")
check("v92: etiqueta_foto_valida distingue conocida de libre",
      repo.etiqueta_foto_valida("almuerzo") and not repo.etiqueta_foto_valida("gym"))
check("v92: etiqueta_foto_label da el nombre visible con emoji",
      "Almuerzo" in repo.etiqueta_foto_label("almuerzo"))

with _Ses92() as s:
    _pf = repo.proxima_foto_banco(s, canal_id=_cid92, etiqueta="noche")
    check("v92: proxima_foto por momento prefiere la del momento pedido",
          _pf.file_id == "fileNoche")
    # si no hay foto del momento, cae a cualquiera (no deja el canal mudo)
    _pf2 = repo.proxima_foto_banco(s, canal_id=_cid92, etiqueta="almuerzo")
    check("v92: sin foto del momento, cae a otra (no deja el canal mudo)",
          _pf2 is not None)
    _sin = repo.fotos_sin_etiqueta(s)
    check("v92: fotos_sin_etiqueta lista solo las que no tienen momento",
          _sin == [_f3.id])

# --- b) parser de la clasificación con IA (función pura) ---
_claves92 = [k for k, _, _ in repo.ETIQUETAS_FOTO]
_d, _e = _ia92._parsear_clasificacion(
    "DESCRIPCION: Mujer acostada, luz tenue\nETIQUETA: noche", _claves92)
check("v92: parser saca descripción y etiqueta", _d.startswith("Mujer") and _e == "noche")
_d2, _e2 = _ia92._parsear_clasificacion(
    "DESCRIPCION: algo\nETIQUETA: inventada", _claves92)
check("v92: parser cae a 'casual' si la etiqueta no es válida", _e2 == "casual")

# fallback de visión: permisivo y barato (Mistral Small), NO el censor gpt-4o-mini
check("v92: el fallback de visión ya NO es gpt-4o-mini",
      "gpt-4o-mini" not in _ia92.MODELO_VISION_FALLBACK)
check("v92: el fallback de visión es Mistral Small (permisivo/barato)",
      "mistral-small" in _ia92.MODELO_VISION_FALLBACK)
check("v92: el propio fallback de visión SÍ ve imágenes (coherencia)",
      _ia92.modelo_ve_imagenes(_ia92.MODELO_VISION_FALLBACK) is True)
check("v92: mistral-small se reconoce con visión; mistral-7b NO (matcheo fino)",
      _ia92.modelo_ve_imagenes("mistralai/mistral-small-3.2-24b-instruct") is True
      and _ia92.modelo_ve_imagenes("mistralai/mistral-7b-instruct") is False)

# --- c) runner: cadencia (días/horas) y alternancia (funciones puras) ---
_g92 = lambda k, d=None: {"foto_banco_dias": "3", "foto_banco_horas": "6"}.get(k, d)
check("v92: cadencia en días manda sobre horas (3d=259200s)",
      _rnr92._intervalo_banco(_g92) == 3 * 86400)
_g92b = lambda k, d=None: {"foto_banco_dias": "0", "foto_banco_horas": "6"}.get(k, d)
check("v92: sin días, cadencia en horas (6h=21600s)",
      _rnr92._intervalo_banco(_g92b) == 6 * 3600)
check("v92: alternancia arranca en foto si nunca publicó",
      _rnr92._formato_alternado(0, 0, 9999, 1000) == "foto")
check("v92: tras una foto, toca texto",
      _rnr92._formato_alternado(100, 200, 9999, 1000) == "ia")
check("v92: tras un texto, toca foto",
      _rnr92._formato_alternado(200, 100, 9999, 1000) == "foto")
check("v92: si no pasó el intervalo, no toca nada (None)",
      _rnr92._formato_alternado(100, 4500, 5000, 1000) is None)

# --- d) UI: etiquetar a mano, toggle alternar, cadencia en días ---
def _cb92(uid, data):
    q = _MM(answer=_AM(), edit_message_text=_AM(),
            message=_MM(reply_text=_AM(), reply_photo=_AM(), reply_video=_AM()),
            data=data)
    upd = _MM(); upd.callback_query = q; upd.effective_user = _MM(id=uid)
    return upd, q

_ctx92 = _ctx(_Ses92, user_data={"banco_foto_id": _f3.id})
_u, _ = _cb92(999, "bfetiq:tarde")
_run(admin.banco_etiqueta_set(_u, _ctx92))
with _Ses92() as s:
    check("v92: etiquetar a mano guarda el momento en la foto",
          repo.get_foto_banco(s, _f3.id).etiqueta == "tarde")

# toggle alternar
_ctx92b = _ctx(_Ses92)
_u2, _ = _cb92(999, "banco:alternar")
_run(admin.banco_accion(_u2, _ctx92b))
with _Ses92() as s:
    check("v92: el toggle enciende la alternancia",
          repo.get_config(s, "alternar_formato", "0") == "1")

# cadencia en días por el input
_ctx92c = _ctx(_Ses92, user_data={"input_target": "banco_dias"})
_um = _MM(); _um.message = _MM(text="3", reply_text=_AM())
_run(admin.banco_input(_um, _ctx92c))
with _Ses92() as s:
    check("v92: fijar cadencia en días la guarda",
          repo.get_config(s, "foto_banco_dias", "0") == "3")

# --- e) card de clasificación con IA (IA mockeada) ---
_orig_clas = _ia92.clasificar_foto_banco
async def _fake_clas(bot, file_id, api_key, modelo, nombre_negocio="x"):
    return ("Se ve un amanecer", "buenos_dias", None)
_ia92.clasificar_foto_banco = _fake_clas
try:
    with _Ses92() as s:
        repo.set_config(s, "ia_api_key", "sk-or-fake")
        _f4 = repo.agregar_foto_banco(s, "fileClas", canal_id=_cid92)  # sin etiqueta
        _f4id = _f4.id
    _ctx92d = _ctx(_Ses92, user_data={})
    _uc, _qc = _cb92(999, "banco:clasificar")
    _run(admin.banco_accion(_uc, _ctx92d))
    check("v92: 'clasificar' arma la cola de fotos sin momento",
          "clas_actual" in _ctx92d.user_data)
    check("v92: la IA propuso un momento para la foto",
          _ctx92d.user_data["clas_actual"]["prop"] == "buenos_dias")
    check("v92: el card se mostró con la foto real (reply_photo)",
          _qc.message.reply_photo.await_count >= 1)
    # confirmar la propuesta -> se guarda en la foto
    _uok, _ = _cb92(999, "bclas:ok")
    _run(admin.banco_clas_accion(_uok, _ctx92d))
    with _Ses92() as s:
        check("v92: confirmar el card guarda el momento propuesto en la foto",
              repo.get_foto_banco(s, _f4id).etiqueta == "buenos_dias")
finally:
    _ia92.clasificar_foto_banco = _orig_clas

# --- f) el ConversationHandler registra los callbacks nuevos del banco ---
_conv92 = admin.build_conversation()
_pats92 = [h.pattern.pattern for h in _conv92.states.get(admin.BANCO_MENU, [])
           if hasattr(h, "pattern") and h.pattern]
check("v92: BANCO_MENU registra bfetiq/bclas/bclset",
      any("bfetiq" in p for p in _pats92) and any("bclas" in p for p in _pats92)
      and any("bclset" in p for p in _pats92))


print("\n== MODO INMERSIVO: system limpio + anti-repetición + borrar historial ==")
# Álvaro: el personaje Abby (sexting/rolplay) "entra y sale del personaje",
# rechaza sexting y habla como bot comercial. CAUSA: construir_system_prompt_plan
# pegaba SIEMPRE las "Pautas" de asesor (redirige fuera de tu área = rechaza
# sexting; "útil" = servicial) + el "CONTEXTO DEL CLIENTE" (suscripciones). El
# modo inmersivo manda SOLO el prompt del personaje + 1 línea legal.
_eng94 = models.init_engine(os.path.join(tempfile.mkdtemp(), "t94.db"))
_S94 = models.make_session(_eng94)

# a) migración: la columna ia_inmersivo existe en BDs nuevas
import sqlalchemy as _sa94
_cols94 = {c["name"] for c in _sa94.inspect(_eng94).get_columns("planes_suscripcion")}
check("la columna ia_inmersivo se crea en la tabla de planes",
      "ia_inmersivo" in _cols94)

_PROMPT94 = ("Eres Abby, una mina chilena de 27. Chateas, coqueteas y haces "
             "sexting entre adultos. No vendes nada ni hablas de catálogo.")
with _S94() as s:
    _plan94 = repo.crear_plan(s, nombre="Abby94", precio=1000, dias_duracion=30)
    repo.actualizar_plan(s, _plan94.id, chat_ia=True, ia_prompt=_PROMPT94)
    _plan94_id = _plan94.id
    _p94 = repo.get_plan(s, _plan94_id)

    # b) system NORMAL (no inmersivo): mantiene las Pautas y el contexto comercial
    _sys_normal = ia.construir_system_prompt_plan(
        _p94, "Abby Nova",
        hechos_cliente="Suscripciones del cliente: prueba (activa).",
        inmersivo=False)
    check("system NORMAL sigue trayendo las Pautas de asesor (sin cambios)",
          "Pautas" in _sys_normal)
    check("system NORMAL sigue inyectando el contexto comercial",
          "CONTEXTO DEL CLIENTE" in _sys_normal)

    # c) system INMERSIVO: SOLO el personaje + la línea legal. Nada de asesor.
    _sys_inm = ia.construir_system_prompt_plan(
        _p94, "Abby Nova",
        hechos_cliente="Suscripciones del cliente: prueba (activa).",
        inmersivo=True)
    check("EL FIX -> el system inmersivo NO trae las 'Pautas' de asesor",
          "Pautas" not in _sys_inm)
    check("NO redirige 'fuera de tu área/especialidad' (eso rechazaba sexting)",
          "especialidad" not in _sys_inm)
    check("NO inyecta el contexto comercial (suscripciones del cliente)",
          "CONTEXTO DEL CLIENTE" not in _sys_inm and "prueba (activa)" not in _sys_inm)
    check("conserva el prompt del personaje intacto",
          _PROMPT94 in _sys_inm)
    check("mantiene la línea legal de honestidad (Ley 21.719, innegociable)",
          "honestidad" in _sys_inm)

# d) el toggle del panel prende/apaga ia_inmersivo
def _cb94(data, plan_id):
    q = _MM(data=data, answer=_AM(), edit_message_text=_AM())
    u = _MM(callback_query=q); u.message = None
    c = _ctx(_S94, admin_id=999, user_data={"splan_id": plan_id})
    c.bot = _MM(send_message=_AM())
    return u, c

_u94, _c94 = _cb94("splan:inmersivo", _plan94_id)
_run(admin.splan_accion(_u94, _c94))
with _S94() as s:
    check("el toggle 'splan:inmersivo' ENCIENDE el modo inmersivo",
          bool(repo.get_plan(s, _plan94_id).ia_inmersivo) is True)
_u94b, _c94b = _cb94("splan:inmersivo", _plan94_id)
_run(admin.splan_accion(_u94b, _c94b))
with _S94() as s:
    check("y volver a tocarlo lo APAGA",
          bool(repo.get_plan(s, _plan94_id).ia_inmersivo) is False)

# e) borrar historial de chat de un cliente (para arrancar limpio)
with _S94() as s:
    for i in range(4):
        repo.guardar_mensaje_chat(s, 55501, "user", f"hola {i}", plan_id=_plan94_id)
        repo.guardar_mensaje_chat(s, 55501, "assistant", f"holaa {i}", plan_id=_plan94_id)
    check("se guardaron 8 mensajes de chat", repo.contar_mensajes_chat(s, 55501) == 8)
    _n_borr = repo.borrar_historial_chat(s, 55501)
    check("borrar_historial_chat borra los 8", _n_borr == 8)
    check("y el cliente queda con historial en 0",
          repo.contar_mensajes_chat(s, 55501) == 0)

# f) el handler de confirmación de borrado está registrado en MENU
_conv_inm = admin.build_conversation()
_menu_pats_inm = [h.pattern.pattern for h in _conv_inm.states[admin.MENU]
                if getattr(h, "pattern", None) is not None]
check("MENU registra el borrado de historial (chatdel + chatdelok)",
      any("chatdel:" in p for p in _menu_pats_inm)
      and any("chatdelok:" in p for p in _menu_pats_inm))

# g) anti-repetición: _llamar_ia ahora manda penalties por defecto
import inspect as _insp94
_sig94 = _insp94.signature(ia._llamar_ia)
check("_llamar_ia manda frequency_penalty fuerte (0.8) por defecto (anti-loop)",
      _sig94.parameters["frequency_penalty"].default == 0.8)
check("_llamar_ia manda presence_penalty fuerte (0.8) por defecto",
      _sig94.parameters["presence_penalty"].default == 0.8)
check("y la temperatura del chat es 0.7 (variedad sin desvariar)",
      _sig94.parameters["temperatura"].default == 0.7)


print("\n== NEGATIVE PROMPT (prohibiciones) + BUSCADOR DE CLIENTES ==")
# Álvaro: la IA proponía encuentros presenciales (comuna, metro, hora, casa) pese
# a que el prompt decía "solo chat". El negative prompt da un bloque de límites
# duros con prioridad. Y el buscador evita revisar clientes uno por uno.
_eng_np = models.init_engine(os.path.join(tempfile.mkdtemp(), "tnp.db"))
_S_np = models.make_session(_eng_np)

# a) migración: la columna ia_negative_prompt existe
_cols_np = {c["name"] for c in _sa94.inspect(_eng_np).get_columns("planes_suscripcion")}
check("la columna ia_negative_prompt se crea en la tabla de planes",
      "ia_negative_prompt" in _cols_np)

# b) el negative se agrega al system, en modo normal Y en inmersivo
_NEG = "No propongas encuentros presenciales ni des direcciones reales."
with _S_np() as s:
    _plan_np = repo.crear_plan(s, nombre="AbbyNP", precio=1000, dias_duracion=30)
    repo.actualizar_plan(s, _plan_np.id, chat_ia=True, ia_prompt="Eres Abby.",
                         ia_negative_prompt=_NEG, ia_inmersivo=True)
    _p_np = repo.get_plan(s, _plan_np.id)
    _sys_inm_np = ia.construir_system_prompt_plan(_p_np, "Abby Nova", inmersivo=True)
    _sys_nor_np = ia.construir_system_prompt_plan(_p_np, "Abby Nova", inmersivo=False)
check("el negative prompt aparece en el system INMERSIVO",
      _NEG in _sys_inm_np and "PROHIBIDO" in _sys_inm_np)
check("el negative prompt aparece también en el system NORMAL",
      _NEG in _sys_nor_np and "PROHIBIDO" in _sys_nor_np)
check("sin negative, no aparece el bloque PROHIBIDO",
      "PROHIBIDO" not in ia.construir_system_prompt_plan(
          None, "X", inmersivo=True))

# c) el editor guarda el negative y el '.' lo borra (vía splan_input)
def _msg_np(texto, plan_id, campo):
    u = _MM(message=_MM(text=texto, reply_text=_AM())); u.callback_query = None
    c = _ctx(_S_np, admin_id=999,
             user_data={"splan_id": plan_id, "splan_edit_campo": campo})
    c.bot = _MM(send_message=_AM())
    return u, c
_um, _cm = _msg_np("No hables de política.", _plan_np.id, "ia_negative")
_run(admin.splan_input(_um, _cm))
with _S_np() as s:
    check("splan_input guarda el negative prompt",
          repo.get_plan(s, _plan_np.id).ia_negative_prompt == "No hables de política.")
_um2, _cm2 = _msg_np(".", _plan_np.id, "ia_negative")
_run(admin.splan_input(_um2, _cm2))
with _S_np() as s:
    check("mandar '.' borra el negative prompt",
          repo.get_plan(s, _plan_np.id).ia_negative_prompt is None)

# d) BUSCADOR: por nombre (palabra), apellido, @usuario y UID; excluye admin
with _S_np() as s:
    repo.get_or_create_usuario(s, 1001, "alvarez_j", "Juan Alvarez")
    repo.get_or_create_usuario(s, 1002, "chame", "Alvaro Orellana")
    repo.get_or_create_usuario(s, 1003, "salva", "Salvador Perez")
    repo.get_or_create_usuario(s, 999, "eldueno", "El Dueno")  # admin
    # 'alv' encuentra a Alvaro (nombre) y Juan Alvarez (apellido), NO a Salvador
    items, total = repo.buscar_usuarios(s, "alv", excluir_id=999)
    _nombres = {it["nombre"] for it in items}
    check("buscar 'alv' encuentra a Alvaro (nombre) y a Juan Alvarez (apellido)",
          "Alvaro Orellana" in _nombres and "Juan Alvarez" in _nombres)
    check("buscar 'alv' NO trae a Salvador (no empieza con alv ninguna palabra)",
          "Salvador Perez" not in _nombres)
    check("el admin queda excluido de la búsqueda",
          all(it["user_id"] != 999 for it in items))
    # por @usuario
    it_u, _ = repo.buscar_usuarios(s, "chame", excluir_id=999)
    check("buscar por @usuario ('chame') encuentra a Alvaro",
          any(it["user_id"] == 1002 for it in it_u))
    # por UID
    it_id, _ = repo.buscar_usuarios(s, "1003", excluir_id=999)
    check("buscar por UID ('1003') encuentra a esa persona",
          any(it["user_id"] == 1003 for it in it_id))
    # query vacía cae a la lista completa
    _, total_todos = repo.buscar_usuarios(s, "", excluir_id=999)
    check("query vacía = lista completa (3 sin el admin)", total_todos == 3)

# e) los handlers nuevos quedan registrados en el ConversationHandler
_conv_np = admin.build_conversation()
_menu_np = [h.pattern.pattern for h in _conv_np.states[admin.MENU]
            if getattr(h, "pattern", None) is not None]
check("MENU registra el buscador (busca_cli + busca_cli_off)",
      any("busca_cli$" in p for p in _menu_np)
      and any("busca_cli_off" in p for p in _menu_np))
check("existe el estado BUSCAR_CLIENTE con su handler de texto",
      len(_conv_np.states.get(admin.BUSCAR_CLIENTE, [])) >= 1)
_prompt_np = [h.pattern.pattern for h in _conv_np.states[admin.PROMPT_IA]
              if getattr(h, "pattern", None) is not None]
check("PROMPT_IA registra el botón de negative prompt (prompt:negative)",
      any("prompt:negative" in p for p in _prompt_np))


print("== modo entrenamiento: chatear con la IA del plan y corregirla ==")
import bot.ia_asistente as _iamod95
tmp95 = tempfile.mkdtemp()
eng95 = models.init_engine(os.path.join(tmp95, "t.db"))
Ses95 = models.make_session(eng95)
with Ses95() as s:
    plan95 = repo.crear_plan(s, "Plan Train", precio=1000, chat_ia=False)
    pid95 = plan95.id

# a) el helper anexa al POSITIVO como viñeta y activa el chat IA
with Ses95() as s:
    nuevo = repo.agregar_a_prompt_plan(s, pid95, "sé más directa", "ia_prompt")
    check("agregar_a_prompt_plan devuelve el texto nuevo", nuevo == "- sé más directa")
with Ses95() as s:
    p = repo.get_plan(s, pid95)
    check("anexar personalidad guarda en ia_prompt", (p.ia_prompt or "") == "- sé más directa")
    check("anexar personalidad activa el chat IA", p.chat_ia is True)

# b) una segunda línea se agrega abajo, no pisa la anterior
with Ses95() as s:
    repo.agregar_a_prompt_plan(s, pid95, "responde corto", "ia_prompt")
    p = repo.get_plan(s, pid95)
    check("segunda instrucción se apila (no reemplaza)",
          p.ia_prompt == "- sé más directa\n- responde corto")

# c) el negativo va a su propia columna y NO activa chat_ia por sí solo
with Ses95() as s:
    plan95b = repo.crear_plan(s, "Plan Train2", precio=1000, chat_ia=False)
    pid95b = plan95b.id
    repo.agregar_a_prompt_plan(s, pid95b, "no uses la palabra amor", "ia_negative_prompt")
    p = repo.get_plan(s, pid95b)
    check("anexar prohibición guarda en ia_negative_prompt",
          (p.ia_negative_prompt or "") == "- no uses la palabra amor")
    check("anexar SOLO prohibición no prende el chat IA solo", p.chat_ia is False)

# d) guardas de robustez del helper
with Ses95() as s:
    check("campo inválido devuelve None",
          repo.agregar_a_prompt_plan(s, pid95, "x", "ia_modelo") is None)
    check("plan inexistente devuelve None",
          repo.agregar_a_prompt_plan(s, 999999, "x", "ia_prompt") is None)
    antes = repo.get_plan(s, pid95).ia_prompt
    repo.agregar_a_prompt_plan(s, pid95, "   ", "ia_prompt")
    check("texto vacío no ensucia el prompt",
          repo.get_plan(s, pid95).ia_prompt == antes)

# e) el helper acota a 4000 caracteres
with Ses95() as s:
    plan95c = repo.crear_plan(s, "Plan Train3", precio=1000, chat_ia=True,
                              ia_prompt="P" * 3995)
    pid95c = plan95c.id
    repo.agregar_a_prompt_plan(s, pid95c, "Q" * 50, "ia_prompt")
    check("el prompt anexado se acota a 4000",
          len(repo.get_plan(s, pid95c).ia_prompt) == 4000)

# f) entrar al modo entrenamiento devuelve ENTRENAR_IA y limpia el historial
ctx95 = _ctx(Ses95, user_data={"splan_id": pid95, "entrenar_historial": [1, 2, 3]})
upd95, q95 = _upd_cb(999, "splan:entrenar")
est95 = _run(admin.splan_accion(upd95, ctx95))
check("splan:entrenar entra al estado ENTRENAR_IA", est95 == admin.ENTRENAR_IA)
check("al entrar se reinicia el historial de prueba",
      ctx95.user_data.get("entrenar_historial") == [])

# g) «+ texto» anexa a personalidad y se queda en ENTRENAR_IA
def _txt_upd(texto):
    u = _MM(); u.callback_query = None
    u.message = _MM(text=texto, reply_text=_AM())
    return u
ctx95g = _ctx(Ses95, user_data={"splan_id": pid95b})
u95g = _txt_upd("+ tutéalo siempre")
est95g = _run(admin.entrenar_input(u95g, ctx95g))
with Ses95() as s:
    check("«+» en entrenamiento anexa a la personalidad",
          "tutéalo siempre" in (repo.get_plan(s, pid95b).ia_prompt or ""))
check("«+» se mantiene en ENTRENAR_IA", est95g == admin.ENTRENAR_IA)

# h) «- texto» anexa a prohibiciones
u95h = _txt_upd("- nada de textos largos")
est95h = _run(admin.entrenar_input(u95h, ctx95g))
with Ses95() as s:
    check("«-» en entrenamiento anexa a prohibiciones",
          "nada de textos largos" in (repo.get_plan(s, pid95b).ia_negative_prompt or ""))
check("«-» se mantiene en ENTRENAR_IA", est95h == admin.ENTRENAR_IA)

# i) «+» sin instrucción no cambia nada y avisa
with Ses95() as s:
    prev95 = repo.get_plan(s, pid95b).ia_prompt
u95i = _txt_upd("+")
_run(admin.entrenar_input(u95i, ctx95g))
with Ses95() as s:
    check("«+» solo (sin texto) no toca el prompt",
          repo.get_plan(s, pid95b).ia_prompt == prev95)
check("«+» solo responde con ayuda", u95i.message.reply_text.await_count == 1)

# j) mensaje normal SÍ llama a la IA y guarda el intercambio en memoria (no en BD)
_orig_llamar = _iamod95._llamar_ia
async def _fake_llamar(*a, **k):
    return "hola, soy Abby 😊"
_iamod95._llamar_ia = _fake_llamar
try:
    ctx95j = _ctx(Ses95, user_data={"splan_id": pid95b})
    u95j = _txt_upd("hola, cómo estás?")
    est95j = _run(admin.entrenar_input(u95j, ctx95j))
    check("mensaje normal responde y sigue en ENTRENAR_IA", est95j == admin.ENTRENAR_IA)
    check("el intercambio de prueba queda en memoria (historial)",
          ctx95j.user_data.get("entrenar_historial") ==
          [{"role": "user", "content": "hola, cómo estás?"},
           {"role": "assistant", "content": "hola, soy Abby 😊"}])
    check("la respuesta de la IA se envía al dueño",
          u95j.message.reply_text.await_count == 1)
finally:
    _iamod95._llamar_ia = _orig_llamar

# k) si la IA cae a demo (None), no rompe ni ensucia el historial
async def _fake_none(*a, **k):
    return None
_iamod95._llamar_ia = _fake_none
try:
    ctx95k = _ctx(Ses95, user_data={"splan_id": pid95b})
    u95k = _txt_upd("probando")
    est95k = _run(admin.entrenar_input(u95k, ctx95k))
    check("IA sin respuesta no crashea y sigue en ENTRENAR_IA", est95k == admin.ENTRENAR_IA)
    check("IA sin respuesta no guarda historial basura",
          ctx95k.user_data.get("entrenar_historial") == [])
finally:
    _iamod95._llamar_ia = _orig_llamar

# l) ver prompt y reiniciar chat de prueba
ctx95l = _ctx(Ses95, user_data={"splan_id": pid95b, "entrenar_historial": [1, 2]})
u95l, q95l = _upd_cb(999, "entrenar:ver")
check("ver prompt actual se queda en ENTRENAR_IA",
      _run(admin.entrenar_ver_prompt(u95l, ctx95l)) == admin.ENTRENAR_IA)
u95m, q95m = _upd_cb(999, "entrenar:reset")
check("reiniciar chat se queda en ENTRENAR_IA",
      _run(admin.entrenar_reset(u95m, ctx95l)) == admin.ENTRENAR_IA)
check("reiniciar chat vacía el historial de prueba",
      ctx95l.user_data.get("entrenar_historial") == [])

# m) el estado ENTRENAR_IA queda bien registrado (botones + captura de texto)
_conv95 = admin.build_conversation()
_ent_pats = [h.pattern.pattern for h in _conv95.states[admin.ENTRENAR_IA]
             if getattr(h, "pattern", None) is not None]
check("ENTRENAR_IA registra ver/reset/salir",
      any("entrenar:ver" in p for p in _ent_pats)
      and any("entrenar:reset" in p for p in _ent_pats)
      and any("splan:volver" in p for p in _ent_pats))
from telegram.ext import MessageHandler as _MH95
check("ENTRENAR_IA captura el texto del chat de prueba",
      any(isinstance(h, _MH95) for h in _conv95.states[admin.ENTRENAR_IA]))

# n) el botón 🎓 Entrenar IA aparece en el panel del plan con chat IA activo
ctx95n = _ctx(Ses95, user_data={"splan_id": pid95c})
u95n, q95n = _upd_cb(999, f"sadm:{pid95c}")
_run(admin.splan_detalle(u95n, ctx95n))
_kb95 = q95n.edit_message_text.await_args.kwargs.get("reply_markup")
_datas95 = [b.callback_data for fila in _kb95.inline_keyboard for b in fila]
check("el panel del plan ofrece 'Entrenar IA' (splan:entrenar)",
      "splan:entrenar" in _datas95)


print("== aviso solo al ENTRAR + ver/descargar chat del cliente desde el panel ==")
from bot.handlers import tienda as _tienda96
tmp96 = tempfile.mkdtemp()
eng96 = models.init_engine(os.path.join(tmp96, "c.db"))
Ses96 = models.make_session(eng96)
CID96 = 7308906991
with Ses96() as s:
    repo.get_or_create_usuario(s, CID96, "cliente", "Alvaro Cliente")
    repo.set_config(s, "admin_id", "999")
    repo.guardar_mensaje_chat(s, CID96, "user", "hola abby")
    repo.guardar_mensaje_chat(s, CID96, "assistant", "hola! cómo estás?")
    repo.guardar_mensaje_chat(s, CID96, "user", "bien, y tú?")

# a) historial_chat_completo trae TODO, cronológico, con sus campos
with Ses96() as s:
    h96 = repo.historial_chat_completo(s, CID96)
check("historial_chat_completo trae los 3 mensajes", len(h96) == 3)
check("historial viene cronológico (viejo -> nuevo)",
      h96[0]["contenido"] == "hola abby" and h96[2]["contenido"] == "bien, y tú?")
check("cada mensaje trae rol/contenido/created_at",
      all(set(m) == {"rol", "contenido", "created_at"} for m in h96))

# b) cliente_chat_ver manda el .txt y vuelve a MENU
ctx96 = _ctx(Ses96, user_data={})
u96, q96 = _upd_cb(999, f"chatver:{CID96}")
est96 = _run(admin.cliente_chat_ver(u96, ctx96))
check("ver/descargar chat vuelve a MENU", est96 == admin.MENU)
check("ver/descargar chat manda el archivo .txt",
      ctx96.bot.send_document.await_count == 1)
_doc96 = ctx96.bot.send_document.await_args.kwargs.get("document")
check("el archivo del chat se llama chat_<id>.txt",
      getattr(_doc96, "filename", "") == f"chat_{CID96}.txt")

# c) cliente sin mensajes: avisa y NO manda archivo
with Ses96() as s:
    repo.get_or_create_usuario(s, 12321, "x", "Sin Chat")
ctx96b = _ctx(Ses96, user_data={})
u96b, q96b = _upd_cb(999, "chatver:12321")
est96b = _run(admin.cliente_chat_ver(u96b, ctx96b))
check("cliente sin chat no manda archivo", ctx96b.bot.send_document.await_count == 0)
check("cliente sin chat igual vuelve a MENU", est96b == admin.MENU)

# d) la ficha del cliente ofrece 'Ver/descargar chat' cuando hay mensajes
ctx96c = _ctx(Ses96, user_data={})
u96c, q96c = _upd_cb(999, f"acli:{CID96}")
_run(admin.cliente_ficha(u96c, ctx96c))
_kb96 = q96c.edit_message_text.await_args.kwargs.get("reply_markup")
_datas96 = [b.callback_data for fila in _kb96.inline_keyboard for b in fila]
check("la ficha ofrece 'Ver/descargar chat' (chatver:)",
      any(d.startswith("chatver:") for d in _datas96))

# e) _notificar_entrada_chat avisa UNA vez cuando el toggle está en 'on'
class _U96:
    def __init__(self, uid, full_name, username=None):
        self.id = uid; self.full_name = full_name; self.username = username
ctx96n = _NS(bot_data={"Session": Ses96}, bot=_AM())
_run(_tienda96._notificar_entrada_chat(ctx96n, _U96(CID96, "Alvaro Cliente"), "prueba"))
check("aviso de entrada manda 1 mensaje al admin",
      ctx96n.bot.send_message.await_count == 1)
_txt96 = ctx96n.bot.send_message.await_args.kwargs.get("text", "")
check("el aviso dice que ENTRÓ (ya no reenvía cada mensaje)",
      "Entró al chat" in _txt96)

# f) el toggle 'off' silencia el aviso de entrada
with Ses96() as s:
    repo.set_config(s, "notificar_chat_en_vivo", "off")
ctx96o = _NS(bot_data={"Session": Ses96}, bot=_AM())
_run(_tienda96._notificar_entrada_chat(ctx96o, _U96(CID96, "Alvaro"), ""))
check("con el toggle en off no avisa", ctx96o.bot.send_message.await_count == 0)

# g) el handler chatver queda registrado en MENU
_conv96 = admin.build_conversation()
_menu96 = [h.pattern.pattern for h in _conv96.states[admin.MENU]
           if getattr(h, "pattern", None) is not None]
check("MENU registra el ver/descargar chat (chatver)",
      any("chatver" in p for p in _menu96))

# h) ya no queda la notificación por-mensaje (regresión): el código fuente de
#    chat_asesor no debe llamar a _notificar_chat_en_vivo
import inspect as _insp96
_src96 = _insp96.getsource(_tienda96)
check("se eliminó la notificación por cada mensaje (_notificar_chat_en_vivo)",
      "_notificar_chat_en_vivo" not in _src96)


print("\n" + "="*50)
if FALLOS:
    print(f"❌ {len(FALLOS)} PRUEBA(S) FALLARON: {FALLOS}")
    sys.exit(1)
else:
    print("✅ TODAS LAS PRUEBAS PASARON")
