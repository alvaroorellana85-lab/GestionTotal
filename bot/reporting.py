"""
Reporte de consumo de IA por negocio (tenant / admin_id).

Recorre las BDs AISLADAS de cada negocio en data/ y suma llamadas, tokens y
costo (USD, reportado por OpenRouter) de los últimos N días. El aislamiento
se respeta: cada total sale de la BD propia del negocio, nunca cruzado.

Uso por consola (desde la carpeta del proyecto):
    python -m bot.reporting          → últimos 7 días (semana)
    python -m bot.reporting 30       → últimos 30 días

También es importable: reporte_consumo(dias=7) devuelve la estructura cruda
para reusarla (ej: un botón futuro en el panel del super admin).
"""
import os
import sys
from datetime import datetime, timezone, timedelta

from .db import central, repo
from .db.models import init_engine, init_central, make_session


def reporte_consumo(dias=7, data_dir="data", central_db="central.db"):
    """
    Devuelve una lista de dicts, uno por negocio registrado en la BD central:
      {tenant_id, nombre, admin_id, llamadas, prompt_tokens,
       completion_tokens, costo_usd, por_modelo: [...]}
    Los negocios sin BD todavía (sin actividad) aparecen con totales en 0.
    """
    desde = datetime.now(timezone.utc) - timedelta(days=dias)
    engine_c = init_central(central_db)
    SesionCentral = make_session(engine_c)
    with SesionCentral() as s:
        tenants = central.listar_tenants(s)

    filas = []
    for t in tenants:
        fila = {"tenant_id": t.id, "nombre": t.nombre_negocio,
                "admin_id": t.admin_id, "llamadas": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "costo_usd": 0.0, "por_modelo": []}
        db_path = central.path_bd_tenant(t.id, data_dir)
        if os.path.exists(db_path):
            eng = None
            try:
                eng = init_engine(db_path)
                Ses = make_session(eng)
                with Ses() as ts:
                    tot = repo.consumo_ia_desde(ts, desde)
                    fila.update(tot)
                    fila["por_modelo"] = repo.consumo_ia_por_modelo(ts, desde)
            except Exception as e:
                fila["error"] = str(e)
            finally:
                # v69 — el engine se cerraba solo cuando el GC pasara. Con muchos
                # negocios eso son conexiones SQLite abiertas acumulándose (y en
                # Windows, archivos .db bloqueados).
                if eng is not None:
                    try:
                        eng.dispose()
                    except Exception:
                        pass
        filas.append(fila)
    return filas


def _fmt_reporte(filas, dias):
    """Texto legible del reporte (para consola o Telegram)."""
    lineas = [f"📊 CONSUMO DE IA — últimos {dias} día(s)", "=" * 46]
    total_usd = 0.0
    for f in filas:
        total_usd += f.get("costo_usd") or 0.0
        lineas.append(
            f"\n🏪 {f['nombre']} (tenant {f['tenant_id']}, "
            f"admin {f['admin_id'] or '—'})")
        if f.get("error"):
            lineas.append(f"   ⚠️ no se pudo leer su BD: {f['error']}")
            continue
        lineas.append(
            f"   Llamadas: {f['llamadas']} | tokens in: {f['prompt_tokens']} "
            f"| tokens out: {f['completion_tokens']} "
            f"| costo: ${f['costo_usd']:.4f} USD")
        for m in f.get("por_modelo") or []:
            lineas.append(
                f"     • {m['modelo']}: {m['llamadas']} llamada(s), "
                f"${m['costo_usd']:.4f} USD")
    lineas.append("\n" + "=" * 46)
    lineas.append(f"💰 TOTAL plataforma: ${total_usd:.4f} USD")
    return "\n".join(lineas)


def main():
    dias = 7
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        dias = int(sys.argv[1])
    filas = reporte_consumo(dias=dias)
    if not filas:
        print("No hay negocios registrados todavía (central.db vacía).")
        return
    print(_fmt_reporte(filas, dias))


if __name__ == "__main__":
    main()
