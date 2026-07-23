# 🚀 Guía: subir el bot a un VPS (paso a paso)

Esta guía asume que recién partes con servidores. Sigue los pasos en orden.
Los comandos van entre ``` ```; cópialos tal cual.

---

## Antes de empezar necesitas

1. **Un VPS** con Ubuntu 22.04 o 24.04 (1 GB RAM basta para empezar).
   Proveedores comunes: Hostinger, DigitalOcean, Hetzner, Kamatera.
   Elige un data center en América (EE.UU. o Brasil) para menor latencia en Chile/México.
2. **El bot maestro** creado en @BotFather (es un bot aparte, solo para ti).
3. **Tu user_id** de Telegram (te lo da @userinfobot).

Al contratar el VPS te llega: una **IP**, un **usuario** (normalmente `root`) y una **contraseña**.

---

## Paso 1 — Conectarte al VPS

Desde tu PC (Windows: abre PowerShell o la app "Terminal"):

```
ssh root@LA_IP_DE_TU_VPS
```

Te pedirá la contraseña. (No se ve mientras la escribes, es normal.) Escribe `yes` si pregunta por el fingerprint.

---

## Paso 2 — Instalar lo necesario

Una vez dentro del VPS, copia esto (todo junto):

```
apt update && apt upgrade -y
apt install -y python3 python3-pip python3-venv git
```

---

## Paso 3 — Subir el proyecto

Tienes dos formas. La más simple:

**Opción A — con un ZIP (subes desde tu PC):**
Desde tu PC, en otra ventana de terminal (no la del VPS):
```
scp tienda_bot.zip root@LA_IP_DE_TU_VPS:/root/
```
Luego, en el VPS:
```
cd /root
apt install -y unzip
unzip tienda_bot.zip
cd tienda_bot
```

**Opción B — con git** (si subiste el código a GitHub):
```
cd /root
git clone TU_REPO_URL tienda_bot
cd tienda_bot
```

---

## Paso 4 — Instalar dependencias

Dentro de `/root/tienda_bot`:

```
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

---

## Paso 5 — Configurar el .env

```
cp .env.example .env
nano .env
```

Se abre un editor. Rellena:
- `MASTER_BOT_TOKEN` = el token del bot maestro (de BotFather)
- `SUPER_ADMIN_ID` = tu user_id

Guarda con `Ctrl+O`, `Enter`, y sal con `Ctrl+X`.

---

## Paso 6 — Probar que arranca

```
python run.py
```

Si ves `👑 Bot maestro (super admin) ON`, ¡funciona! Abre Telegram, escríbele
`/superadmin` a tu bot maestro y agrega tu primer negocio.

Para detener la prueba: `Ctrl+C`.

---

## Paso 7 — Que corra 24/7 (autoarranque con systemd)

Esto es lo que hace que el bot NO se muera si el VPS se reinicia.

Crea el servicio:
```
nano /etc/systemd/system/tiendabot.service
```

Pega esto (ajusta la ruta si no usaste /root/tienda_bot):
```
[Unit]
Description=Bot de Tienda Multi-Tenant
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/tienda_bot
ExecStart=/root/tienda_bot/venv/bin/python run.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Guarda (`Ctrl+O`, `Enter`, `Ctrl+X`) y activa:
```
systemctl daemon-reload
systemctl enable tiendabot
systemctl start tiendabot
```

Listo. El bot ahora corre siempre, y se reinicia solo si falla o si el VPS se reinicia.

---

## Comandos útiles del día a día

Ver si está corriendo:
```
systemctl status tiendabot
```

Ver los registros (logs) en vivo:
```
journalctl -u tiendabot -f
```

Reiniciar el bot (después de actualizar código):
```
systemctl restart tiendabot
```

Detenerlo:
```
systemctl stop tiendabot
```

---

## Actualizar el código más adelante

Si cambias algo del bot:
1. Sube los archivos nuevos (scp o git pull).
2. `systemctl restart tiendabot`

---

## Respaldos (importante)

Tus datos están en `/root/tienda_bot/central.db` y en la carpeta
`/root/tienda_bot/data/`. Respáldalos de vez en cuando:
```
cd /root/tienda_bot
tar -czf backup_$(date +%Y%m%d).tar.gz central.db data/
```
Y bájalo a tu PC:
```
scp root@LA_IP_DE_TU_VPS:/root/tienda_bot/backup_*.tar.gz .
```

---

## Si algo falla

- **El bot no responde:** revisa `systemctl status tiendabot` y `journalctl -u tiendabot -f`.
- **"token no válido":** revisa que copiaste bien el token en `.env` o en el /superadmin.
- **No puedo conectarme por SSH:** revisa la IP y que el VPS esté encendido en el panel del proveedor.
