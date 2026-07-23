# 🛒 Bot de Tienda Multi-Tenant (SaaS)

**Renta un bot de tienda a múltiples negocios desde UN servidor.**

Cada negocio tiene su propio bot, catálogo y datos completamente aislados.
Tú (Alvaro) controlas todo desde un panel super admin.

---

## 📚 DOCUMENTACIÓN RÁPIDA

### Para TI (Alvaro — dueño del SaaS)

1. **[PRIMEROS_PASOS.md](PRIMEROS_PASOS.md)** ← EMPIEZA AQUÍ
   - Cómo crear un bot en @BotFather
   - Cómo agregarlo a tu sistema en 2 minutos
   - Checklist para verificar que funciona

2. **[GUIA_VPS.md](GUIA_VPS.md)**
   - Paso a paso: subir el bot a un servidor (para que corra 24/7)
   - Comandos exactos, sin jerga técnica
   - Cómo respaldarlo

---

### Para el dueño de cada tienda (no programador)

3. **[GUIA_IA.md](GUIA_IA.md)** ← cómo sacar la clave de OpenRouter y activarla
   - Paso a paso, sin jerga
   - Qué cuesta y cuánto dura
   - Qué hacer si deja de funcionar

4. **[GUIA_ADMIN.md](GUIA_ADMIN.md)** ← LES PASAS ESTO
   - Cómo crear categorías y productos
   - Cómo configurar precios y variantes
   - Cómo aprobar pedidos y cobrar
   - Preguntas frecuentes resolvidas

---

### Para los clientes que compran

4. **[README_USUARIO_FINAL.txt](README_USUARIO_FINAL.txt)** ← VERSIÓN ULTRA-CORTA
   - 3 frases: cómo encontrar el bot y comprar
   - Pégalo en la descripción del bot en Telegram

5. **[GUIA_CLIENTE.md](GUIA_CLIENTE.md)** ← GUÍA COMPLETA (si necesitan detalles)
   - Cómo comprar paso a paso
   - Cómo enviar comprobante
   - Preguntas frecuentes

---

## 🚀 EMPEZAR AHORA (5 minutos)

```bash
# 1. Instalar dependencias
python -m venv venv
venv\Scripts\activate        # Windows
pip install -r requirements.txt

# 2. Configurar
copy .env.example .env
# Edita .env: pon tu MASTER_BOT_TOKEN y SUPER_ADMIN_ID

# 3. Lanzar
python run.py
```

Luego abre Telegram, escribe `/superadmin` a tu bot maestro y agrega tu primer negocio.

---

## ✨ Características

✅ **Cada negocio es independiente** (sus datos no se mezclan)
✅ **Datos editables desde Telegram** (sin código, sin terminal)
✅ **Asistente de ventas con IA** (listo para chatear, ayuda a vender)
✅ **Gestión de pedidos** (aprobación, entrega, notificaciones automáticas)
✅ **Estadísticas** (usuarios, ingresos, productos más vendidos)
✅ **Corte manual y automático** (desactiva a quien no pague)
✅ **Compatible con teléfono** (todo se hace desde Telegram)

---

## 🎯 Tres niveles de acceso

| Quién | Comando | Qué hace |
|-------|---------|----------|
| **TÚ (Alvaro)** | `/superadmin` | Ves negocios, agregas clientes, controlas pagos |
| **Dueño tienda** | `/admin` | Edita catálogo, precios, pedidos, datos de pago |
| **Clientes** | `/start` | Compran, chatean con asesor, ven estado pedido |

---

## 📞 Contacto / Soporte

Si algo no funciona:
- Revisa `[PRIMEROS_PASOS.md](PRIMEROS_PASOS.md)` (sección "Si algo no funciona")
- O revisa `[GUIA_ADMIN.md](GUIA_ADMIN.md)` (sección "❓ Preguntas frecuentes")

---

## 💡 Tips

- El bot se PUEDE USAR EN TU PC sin servidor (solo para pruebas)
- Para producción 24/7, necesitas un VPS ($5-10/mes) — ver `[GUIA_VPS.md](GUIA_VPS.md)`
- Cada negocio te paga renta mensual; con 2-3 clientes cubres el servidor
- No hay límite de negocios en un servidor de 2GB RAM

---

**¡Listo para rentar tu primer bot? Lee [PRIMEROS_PASOS.md](PRIMEROS_PASOS.md)!**
