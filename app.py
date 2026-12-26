"""Consultorio Odontológico Ramírez: programa odontológico (app web Flask).

Pantallas generales: primera configuración, ingreso, inicio del día, configuración y sistema.
El resto está separado por tema: pacientes, odontograma, agenda, caja, documentos, sincro, etc.
"""
import hmac
import json
import os
import secrets
import sqlite3
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file,
                   send_from_directory, session, url_for)
from flask.sessions import SecureCookieSessionInterface

import agenda
import caja
import cifrado
import comun
import db
import documentos
import odontograma
import pacientes
import respaldos
import sincro
import usuarios
from comun import ahora, auditar, puede, requiere, texto
from utils import cant, gs

LIBRES = {"static", "salud", "entrar", "instalar", "restaurar_inicial", "sw", "manifest", "sin_conexion", "conectar",
          "certificado"}
CONSULTORIO = {"consultorio": "Consultorio Odontológico Ramírez", "direccion": "", "telefono": "", "correo": "",
               "ruc": "", "ciudad": "", "inactividad": "30", "sin_conexion": "1"}


class Sesiones(SecureCookieSessionInterface):
    """Cookie con Secure en las conexiones https (red) y normal en http://127.0.0.1."""

    def get_cookie_secure(self, app):
        return bool(request and request.is_secure)


def crear_app(config=None):
    config = config or {}
    app = Flask(__name__, instance_path=config.get("INSTANCIA") or os.environ.get("ODONTO_INSTANCIA")
                or str(Path(__file__).resolve().parent / "instance"))
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_NAME="odonto", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=500 * 1024 * 1024, MAX_FORM_MEMORY_SIZE=2 * 1024 * 1024,
        RESPALDO_EXTRA=os.environ.get("RESPALDO_EXTRA", ""),
        SERVICIO_CONTROL=os.environ.get("ODONTO_CONTROL", ""), SERVICIO_ESTADO=os.environ.get("ODONTO_ESTADO", ""),
    )
    app.config.update(config)
    app.session_interface = Sesiones()
    app.json.sort_keys = False   # respeta el orden en que se escribieron las opciones
    os.makedirs(app.instance_path, exist_ok=True)
    app.teardown_appcontext(db.cerrar)
    app.jinja_env.filters.update(gs=gs, cant=cant, fecha=comun.fecha_corta, fecha_hora=comun.fecha_hora,
                                 fecha_larga=comun.fecha_larga, edad=comun.edad_texto, wa=comun.telefono_wa)
    with app.app_context():
        db.crear_tablas()
        cifrado.preparar_clave(app.instance_path, bool(db.valor("SELECT COUNT(*) FROM usuarios")))
    for modulo in (usuarios, pacientes, odontograma, agenda, caja, documentos, sincro, respaldos):
        app.register_blueprint(modulo.bp)
    registrar(app)
    return app


def token_csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def datos_consultorio():
    if "consultorio" not in g:
        g.consultorio = {k: db.obtener_config(k, v) for k, v in CONSULTORIO.items()}
    return g.consultorio


def _es_local():
    return request.remote_addr in ("127.0.0.1", "::1")


def _marcar_uso(app):
    """Deja constancia de que alguien está usando la app (ver servicio.en_uso)."""
    marca = Path(app.instance_path) / "ultima_actividad"
    try:
        if not marca.exists() or datetime.now().timestamp() - marca.stat().st_mtime > 30:
            marca.touch()
    except OSError:
        pass


def registrar(app):

    @app.context_processor
    def globales():
        pendientes = 0
        if g.get("usuario") and puede("agenda"):
            pendientes = db.valor("SELECT COUNT(*) FROM conflictos WHERE resuelto IS NULL")
        return {"csrf_token": token_csrf, "puede": puede, "yo": g.get("usuario"), "cons": datos_consultorio(),
                "ROLES": comun.ROLES, "METODOS": comun.METODOS, "ESTADOS_CITA": agenda.ESTADOS, "hoy": comun.hoy(),
                "conflictos_pendientes": pendientes}

    @app.before_request
    def proteger():
        g.usuario = None
        if request.endpoint is None or request.endpoint in LIBRES - {"entrar", "instalar", "restaurar_inicial"}:
            return None
        sin_usuarios = not db.valor("SELECT COUNT(*) FROM usuarios")
        if sin_usuarios:
            if request.endpoint not in ("instalar", "restaurar_inicial"):
                return redirect(url_for("instalar"))
            if not _es_local():
                abort(403, "La primera configuración se hace en la PC donde está instalado el programa.")
        elif request.endpoint in ("instalar", "restaurar_inicial"):
            return redirect(url_for("inicio"))

        uid = session.get("uid")
        if uid:
            u = db.consultar_uno("SELECT * FROM usuarios WHERE id = ? AND activo = 1", (uid,))
            limite = max(5, int(datos_consultorio()["inactividad"] or 30)) * 60
            inactivo = datetime.now().timestamp() - session.get("visto", 0) > limite
            if u and u["sesion"] == session.get("sesion") and not inactivo:
                g.usuario = u
                session["visto"] = datetime.now().timestamp()
                _marcar_uso(app)
            else:
                session.clear()
                if u and inactivo and request.method == "GET" and not request.path.startswith("/api/"):
                    flash("La sesión se cerró por inactividad.", "info")
        if not g.usuario and request.endpoint not in LIBRES:
            if request.path.startswith("/api/"):
                return jsonify(error="sesion", mensaje="Hay que volver a entrar"), 401
            return redirect(url_for("entrar", siguiente=request.path if request.method == "GET" else None))
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            enviado = request.headers.get("X-CSRF-Token") or request.form.get("csrf") or ""
            if not hmac.compare_digest(enviado, session.get("csrf", "") or "-"):
                abort(400, "El formulario venció. Volvé atrás, recargá la página y probá de nuevo.")
        if g.usuario and g.usuario["debe_cambiar"] and request.endpoint not in ("usuarios.mi_cuenta", "salir"):
            if request.path.startswith("/api/"):
                return jsonify(error="clave", mensaje="Primero elegí tu contraseña nueva"), 403
            flash("Elegí tu propia contraseña para seguir.", "info")
            return redirect(url_for("usuarios.mi_cuenta"))
        return None

    @app.after_request
    def cabeceras(resp):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Frame-Options"] = "DENY"
        if request.endpoint not in ("static", "sw", "manifest", "sin_conexion"):
            resp.headers["Cache-Control"] = "no-store"   # nada clínico queda guardado en el navegador
        elif request.endpoint == "static":
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error(e):
        mensajes = {403: "Tu usuario no tiene permiso para ver esto.", 404: "Eso no existe o ya no está.",
                    413: "El archivo es demasiado grande."}
        propio = e.description if e.description and e.description != type(e).description else None
        mensaje = propio or mensajes.get(e.code, "No se pudo completar.")
        if request.path.startswith("/api/"):
            return jsonify(error=e.code, mensaje=mensaje), e.code
        return render_template("error.html", codigo=e.code, mensaje=mensaje), e.code

    @app.errorhandler(cifrado.ErrorDeCifrado)
    def error_cifrado(e):
        return render_template("error.html", codigo=500, mensaje=str(e)), 500

    # ---------- app instalable
    @app.get("/sw.js")
    def sw():
        resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript", max_age=0)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/manifest.webmanifest")
    def manifest():
        return send_from_directory(app.static_folder, "manifest.webmanifest", mimetype="application/manifest+json")

    @app.get("/sin-conexion")
    def sin_conexion():
        """Página fija (sin datos): los datos salen del propio dispositivo, cifrados con el PIN."""
        return send_from_directory(app.static_folder, "sin-conexion.html", max_age=0)

    @app.get("/salud")
    def salud():
        db.valor("SELECT 1")
        return "ok"

    @app.get("/api/vivo")
    def vivo():
        return jsonify(ok=True)

    # ---------- conectar el celular
    @app.get("/conectar")
    def conectar():
        return render_template("conectar.html", segura=request.is_secure, url_red=(_estado(app) or {}).get("url_red", ""))

    @app.get("/certificado.crt")
    def certificado():
        import red
        from cryptography.hazmat.primitives.serialization import Encoding
        import io
        ca, _ = red.autoridad(app.instance_path)
        return send_file(io.BytesIO(ca.public_bytes(Encoding.DER)), mimetype="application/x-x509-ca-cert",
                         as_attachment=True, download_name="odonto-ramirez.crt")

    # ---------- primera configuración
    @app.route("/primera-vez", methods=["GET", "POST"])
    def instalar():
        if request.method == "POST":
            try:
                clave, respaldo = request.form.get("clave", ""), request.form.get("respaldo", "")
                if clave != request.form.get("repetir"):
                    raise ValueError("Las dos contraseñas no son iguales")
                if respaldo != request.form.get("respaldo_repetir"):
                    raise ValueError("Las dos claves de respaldo no son iguales")
                if respaldo == clave:
                    raise ValueError("La clave de respaldo tiene que ser distinta de tu contraseña")
                with db.lote():
                    if db.valor("SELECT COUNT(*) FROM usuarios"):
                        return redirect(url_for("entrar"))
                    usuarios.crear_usuario(texto("usuario", True, "Usuario"), texto("nombre", True, "Nombre", largo=120),
                                           clave, "admin", bool(request.form.get("atiende")), texto("registro", largo=60),
                                           texto("especialidad", largo=120))
                    respaldos.definir_clave(respaldo)
                    for campo in ("consultorio", "direccion", "telefono", "ciudad"):
                        db.guardar_config(campo, texto(campo, largo=200) or CONSULTORIO[campo])
                    caja.cargar_catalogo()
                    u = db.consultar_uno("SELECT * FROM usuarios")
                    usuarios.abrir_sesion(u)
                flash("Listo. El programa quedó configurado. Si atienden otros médicos, agregalos en «Médicos».", "ok")
                return redirect(url_for("inicio"))
            except ValueError as e:
                flash(str(e), "error")
        return render_template("primera_vez.html", f=request.form)

    @app.post("/primera-vez/restaurar")
    def restaurar_inicial():
        try:
            info = respaldos.restaurar(respaldos.paquete_subido(), request.form.get("clave", ""))
            auditar("datos restaurados", detalle=f"respaldo del {info['creado']}")
            flash(f"Datos restaurados al {info['creado'][:16]}. Entrá con tu usuario de siempre.", "ok")
            return redirect(url_for("entrar"))
        except (ValueError, cifrado.ErrorDeCifrado, zipfile.BadZipFile, KeyError, sqlite3.Error) as e:
            flash(str(e), "error")
            return redirect(url_for("instalar"))

    # ---------- ingreso
    @app.route("/entrar", methods=["GET", "POST"])
    def entrar():
        if g.usuario:
            return redirect(url_for("inicio"))
        if request.method == "POST":
            try:
                usuarios.abrir_sesion(usuarios.verificar(request.form.get("usuario", "").strip(), request.form.get("clave", "")))
                destino = request.args.get("siguiente") or ""
                ok = destino.startswith("/") and not destino.startswith(("//", "/\\"))
                return redirect(destino if ok else url_for("inicio"))
            except ValueError as e:
                flash(str(e), "error")
        return render_template("entrar.html")

    @app.post("/salir")
    def salir():
        auditar("salida")
        session.clear()
        return redirect(url_for("entrar"))

    # ---------- inicio del día
    @app.get("/")
    def inicio():
        dia = comun.hoy()
        avisos = []
        if puede("admin"):
            ultimo = db.obtener_config("respaldo_ultimo")
            if db.obtener_config("respaldo_error"):
                avisos.append(("El último respaldo automático falló.", url_for("respaldos.ver")))
            elif db.obtener_config("respaldo_extra_error"):
                avisos.append(("No se pudo copiar el respaldo a la carpeta adicional.", url_for("respaldos.ver")))
            elif ultimo and datetime.fromisoformat(ultimo) < datetime.now() - timedelta(days=7):
                avisos.append(("Hace más de una semana que no se crea un respaldo.", url_for("respaldos.ver")))
        propia = agenda._propia()
        solo_mias = bool(propia) and not request.args.get("todas")
        citas = agenda.citas_entre(dia, dia, propia if solo_mias else None) if puede("agenda") else []
        return render_template("inicio.html", citas=citas, propia=propia, solo_mias=solo_mias, cuantos=len(usuarios.profesionales()), avisos=avisos, dia_nombre=comun.DIAS[date.today().weekday()],
                               recordatorios=len(agenda.por_recordar()) if puede("agenda") else 0,
                               deuda=caja.deuda_total() if puede("presupuestos") else None,
                               cobrado=caja.resumen_dia(dia)["ingresos"] if puede("caja") else None,
                               hay_pacientes=db.valor("SELECT COUNT(*) FROM pacientes"))

    # ---------- configuración
    @app.route("/configuracion", methods=["GET", "POST"])
    @requiere("admin")
    def configuracion():
        if request.method == "POST":
            try:
                nuevos = {k: texto(k, k == "consultorio", "Nombre del consultorio", 200)
                          for k in ("consultorio", "direccion", "telefono", "correo", "ruc", "ciudad")}
                minutos = texto("inactividad") or "30"
                if not minutos.isdigit() or not 5 <= int(minutos) <= 480:
                    raise ValueError("El cierre por inactividad va de 5 a 480 minutos")
                nuevos["inactividad"], nuevos["sin_conexion"] = minutos, "1" if request.form.get("sin_conexion") else "0"
                horario = agenda.horario_del_formulario(request.form)
                with db.lote():
                    for k, v in nuevos.items():
                        db.guardar_config(k, v)
                    db.guardar_config("horario", json.dumps(horario))
                    auditar("configuración cambiada")
                g.pop("consultorio", None)
                flash("Configuración guardada.", "ok")
                return redirect(url_for("configuracion"))
            except ValueError as e:
                flash(str(e), "error")
        return render_template("configuracion.html", horario=agenda.horario(), DIAS=comun.DIAS, sistema=_estado(app),
                               ejemplos=db.valor("SELECT COUNT(*) FROM pacientes WHERE ejemplo = 1"),
                               pacientes=db.valor("SELECT COUNT(*) FROM pacientes"))

    @app.post("/ejemplo/<accion>")
    @requiere("admin")
    def ejemplo(accion):
        import ejemplo as datos
        if accion == "cargar" and not db.valor("SELECT COUNT(*) FROM pacientes"):
            datos.cargar()
            auditar("datos de ejemplo cargados")
            flash("Se cargaron pacientes inventados para probar. Se borran desde Configuración.", "ok")
            return redirect(url_for("inicio"))
        if accion == "borrar":
            datos.borrar()
            auditar("datos de ejemplo borrados")
            flash("Se borraron los pacientes de ejemplo y todo lo suyo.", "ok")
        return redirect(url_for("configuracion"))

    # ---------- servicio local (ver servicio.py)
    @app.get("/sistema/estado")
    @requiere("admin")
    def sistema_estado():
        estado = _estado(app)
        return jsonify(estado) if estado is not None else abort(404)

    @app.post("/sistema/<accion>")
    @requiere("admin")
    def sistema_accion(accion):
        if accion not in ("actualizar", "reiniciar", "volver") or not app.config["SERVICIO_CONTROL"]:
            abort(404)
        estado = _estado(app) or {}
        control = Path(app.config["SERVICIO_CONTROL"])
        control.mkdir(parents=True, exist_ok=True)
        (control / accion).write_text(ahora(), encoding="utf-8")
        auditar(f"sistema: {accion}")
        return redirect(url_for("sistema_espera", accion=accion, rev=estado.get("ultima_revision", ""),
                                ini=estado.get("servidor_iniciado", "")))

    @app.get("/sistema/espera")
    @requiere("admin")
    def sistema_espera():
        return render_template("espera.html", accion=request.args.get("accion", "reiniciar"),
                               rev=request.args.get("rev", ""), ini=request.args.get("ini", ""))


def _estado(app):
    """Estado que deja escrito el servicio en segundo plano; None si la app corre suelta."""
    if not app.config["SERVICIO_ESTADO"]:
        return None
    try:
        return json.loads(Path(app.config["SERVICIO_ESTADO"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def __getattr__(nombre):
    """`from app import app` crea la app recién cuando se la pide (así las pruebas usan su propia carpeta)."""
    if nombre == "app":
        globals()["app"] = crear_app()
        return globals()["app"]
    raise AttributeError(nombre)
