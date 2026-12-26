"""Copias de seguridad cifradas (.odr): automáticas, manuales y restauración."""
import base64
import io
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from flask import (Blueprint, current_app, flash, redirect, render_template, request, send_file,
                   session, url_for)

import cifrado
import db
from comun import ahora, auditar, requiere

bp = Blueprint("respaldos", __name__)
CADA_HORAS = 4          # con la app abierta, si hubo cambios
DIARIOS, MENSUALES = 30, 12
_candado = threading.Lock()


def carpeta():
    c = Path(current_app.instance_path) / "respaldos"
    c.mkdir(parents=True, exist_ok=True)
    return c


# ---------------------------------------------------------------- clave de respaldo

def definir_clave(clave):
    if len(clave.strip()) < 10:
        raise ValueError("La clave de respaldo tiene que tener al menos 10 caracteres")
    sal = os.urandom(16)
    llave = cifrado.derivar(clave, sal)
    # Se guarda la llave derivada (cifrada con la clave de datos) para poder respaldar sin preguntar
    db.guardar_config("respaldo_sal", base64.b64encode(sal).decode())
    db.guardar_config("respaldo_llave", cifrado.cifrar(base64.b64encode(llave).decode(), "respaldo"))


def _llave():
    sal = db.obtener_config("respaldo_sal")
    if not sal:
        return None, None
    return base64.b64decode(cifrado.descifrar(db.obtener_config("respaldo_llave"), "respaldo")), base64.b64decode(sal)


# ---------------------------------------------------------------- crear

def crear(motivo="manual"):
    """Copia en caliente de la base + clave de datos, todo cifrado. Devuelve la ruta."""
    llave, sal = _llave()
    if llave is None:
        raise ValueError("Primero definí la clave de respaldo")
    with _candado, tempfile.TemporaryDirectory(dir=current_app.instance_path) as tmp:
        copia = Path(tmp) / "copia.db"
        destino = sqlite3.connect(copia)
        db.conexion().backup(destino)
        # sin WAL: un solo archivo, y verificado antes de darlo por bueno
        destino.execute("PRAGMA journal_mode = DELETE")
        if destino.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            destino.close()
            raise ValueError("La base de datos tiene un problema: no se hizo la copia. No borres las copias anteriores.")
        destino.close()
        info = {"creado": ahora(), "motivo": motivo,
                "clave": base64.b64encode(cifrado.clave_datos(current_app.instance_path)).decode()}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copia, "odonto.db")
            z.writestr("info.json", json.dumps(info))
        paquete = cifrado.empaquetar(buf.getvalue(), llave, sal)
        base = f"odonto-{datetime.now():%Y%m%d-%H%M%S}"
        ruta, n = carpeta() / f"{base}.odr", 2
        while ruta.exists():
            ruta, n = carpeta() / f"{base}-{n}.odr", n + 1
        parcial = ruta.with_suffix(".parcial")
        parcial.write_bytes(paquete)
        os.replace(parcial, ruta)
        db.guardar_config("respaldo_ultimo", ahora())
        db.guardar_config("respaldo_marca", _marca())
        _copiar_extra(ruta)
        _limpiar(carpeta())
    return ruta


def _copiar_extra(ruta):
    extra = current_app.config.get("RESPALDO_EXTRA")
    if not extra:
        return
    try:
        destino = Path(extra)
        destino.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ruta, destino / ruta.name)
        _limpiar(destino)
        db.guardar_config("respaldo_extra_error", "")
    except OSError as e:
        db.guardar_config("respaldo_extra_error", f"{ahora()}: {e}")


def _limpiar(donde):
    """Conserva las copias de los últimos 30 días con copia (la última de cada día) y una por mes durante un año.
    Todas las de hoy se conservan."""
    por_dia, por_mes, hoy = {}, {}, f"{datetime.now():%Y%m%d}"
    archivos = sorted(Path(donde).glob("odonto-*.odr"))
    for a in archivos:
        dia = a.name[7:15]
        por_dia[dia], por_mes[dia[:6]] = a, a
    conservar = {por_dia[d] for d in sorted(por_dia)[-DIARIOS:]} | {por_mes[m] for m in sorted(por_mes)[-MENSUALES:]}
    for a in archivos:
        if a not in conservar and a.name[7:15] != hoy:
            a.unlink(missing_ok=True)


def _marca():
    """Cambia cada vez que alguien modifica algo (toda modificación queda en la auditoría)."""
    return str(db.valor("SELECT MAX(id) FROM auditoria"))


def tarea(app):
    """Hilo que hace las copias automáticas mientras la app está abierta."""
    while True:
        try:
            with app.app_context():
                ultimo = db.obtener_config("respaldo_ultimo")
                vencido = not ultimo or (datetime.now() - datetime.fromisoformat(ultimo)).total_seconds() > CADA_HORAS * 3600
                if vencido and db.obtener_config("respaldo_sal") and db.obtener_config("respaldo_marca") != _marca():
                    crear("automático")
                    db.guardar_config("respaldo_error", "")
        except Exception as e:
            print(f"Respaldo automático: {e!r}", flush=True)
            try:
                with app.app_context():
                    db.guardar_config("respaldo_error", f"{ahora()}: {e}")
            except Exception:
                pass
        time.sleep(300)


# ---------------------------------------------------------------- restaurar

def abrir_paquete(paquete, clave_respaldo):
    """Descifra y verifica. Devuelve (bytes de la base, info)."""
    contenido = cifrado.desempaquetar(paquete, clave_respaldo)
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        return z.read("odonto.db"), json.loads(z.read("info.json"))


def restaurar(paquete, clave_respaldo):
    """Reemplaza TODOS los datos por los del respaldo. Antes guarda una copia de los actuales."""
    base, info = abrir_paquete(paquete, clave_respaldo)
    inst = current_app.instance_path
    if db.obtener_config("respaldo_sal"):
        crear("antes de restaurar")
    with _candado, tempfile.TemporaryDirectory(dir=inst) as tmp:
        ruta = Path(tmp) / "nueva.db"
        ruta.write_bytes(base)
        origen = sqlite3.connect(ruta)
        try:
            if origen.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("El respaldo está dañado. No se cambió nada.")
            origen.execute("SELECT COUNT(*) FROM usuarios, pacientes").fetchone()
            anterior = cifrado.clave_datos(inst)
            cifrado.cambiar_clave(inst, base64.b64decode(info["clave"]))
            try:
                origen.backup(db.conexion())
            except sqlite3.Error:
                cifrado.cambiar_clave(inst, anterior)
                raise
        finally:
            origen.close()
    db.crear_tablas()
    # Cierra todas las sesiones abiertas
    db.ejecutar("UPDATE usuarios SET sesion = sesion + 1")
    return info


def paquete_subido():
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename:
        raise ValueError("Elegí el archivo de respaldo (.odr)")
    return archivo.read()


@bp.get("/respaldos")
@requiere("admin")
def ver():
    copias = [{"nombre": a.name, "tamano": a.stat().st_size, "fecha": datetime.fromtimestamp(a.stat().st_mtime)}
              for a in sorted(carpeta().glob("odonto-*.odr"), reverse=True)]
    return render_template("respaldos.html", copias=copias, ultimo=db.obtener_config("respaldo_ultimo"),
                           error=db.obtener_config("respaldo_error"), extra=current_app.config.get("RESPALDO_EXTRA"),
                           extra_error=db.obtener_config("respaldo_extra_error"),
                           con_clave=bool(db.obtener_config("respaldo_sal")))


@bp.post("/respaldos/crear")
@requiere("admin")
def crear_ahora():
    try:
        ruta = crear()
        auditar("respaldo creado", detalle=ruta.name)
        flash("Respaldo creado y verificado.", "ok")
    except (ValueError, OSError, sqlite3.Error) as e:
        flash(f"No se pudo crear el respaldo: {e}", "error")
    return redirect(url_for("respaldos.ver"))


@bp.get("/respaldos/<nombre>")
@requiere("admin")
def bajar(nombre):
    ruta = carpeta() / Path(nombre).name
    if ruta.suffix != ".odr" or not ruta.is_file():
        flash("Ese respaldo ya no existe.", "error")
        return redirect(url_for("respaldos.ver"))
    auditar("respaldo descargado", detalle=ruta.name)
    return send_file(ruta, as_attachment=True, download_name=ruta.name, mimetype="application/octet-stream")


@bp.post("/respaldos/clave")
@requiere("admin")
def cambiar_clave():
    try:
        if request.form.get("clave") != request.form.get("repetir"):
            raise ValueError("Las dos claves no son iguales")
        definir_clave(request.form.get("clave", ""))
        auditar("clave de respaldo cambiada")
        crear("cambio de clave")
        flash("Clave de respaldo cambiada. Los respaldos anteriores se abren con la clave anterior.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("respaldos.ver"))


@bp.post("/respaldos/restaurar")
@requiere("admin")
def restaurar_ahora():
    if request.form.get("confirmar", "").strip().upper() != "RESTAURAR":
        flash("Para confirmar, escribí RESTAURAR en el casillero.", "error")
        return redirect(url_for("respaldos.ver"))
    try:
        info = restaurar(paquete_subido(), request.form.get("clave", ""))
    except (ValueError, cifrado.ErrorDeCifrado, zipfile.BadZipFile, KeyError, sqlite3.Error) as e:
        flash(str(e), "error")
        return redirect(url_for("respaldos.ver"))
    auditar("datos restaurados", detalle=f"respaldo del {info['creado']}")
    session.clear()
    flash(f"Datos restaurados al {info['creado'][:16]}. Volvé a entrar con el usuario de ese respaldo.", "ok")
    return redirect(url_for("entrar"))
