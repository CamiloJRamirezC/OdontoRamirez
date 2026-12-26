"""Usuarios, inicio de sesión, configuración del consultorio y registro de accesos."""
import json
import re
import secrets
from datetime import datetime, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import cifrado
import db
from comun import DIAS, PERMISOS, POR_ROL, ROLES, ahora, auditar, hoy, opcion, requiere, texto

bp = Blueprint("usuarios", __name__)
MAX_INTENTOS, BLOQUEO_MIN = 5, 15
COLORES = ["#0f6b5c", "#8a4fbf", "#c9742b", "#2c7fb8", "#b03a6f", "#5b7f1f", "#6b5b4b", "#1f8a9e"]
_FALSA = generate_password_hash(secrets.token_hex(16))   # para que un usuario inexistente tarde lo mismo


def validar_clave(clave, usuario=""):
    if len(clave) < 10:
        raise ValueError("La contraseña tiene que tener al menos 10 caracteres")
    if usuario and clave.lower() == usuario.lower() or len(set(clave)) < 5:
        raise ValueError("Esa contraseña es muy fácil de adivinar")
    return clave


def crear_usuario(usuario, nombre, clave, rol, atiende=False, registro="", especialidad="", debe_cambiar=False):
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", usuario):
        raise ValueError("El usuario lleva de 3 a 40 letras o números, sin espacios ni tildes")
    opcion(rol, ROLES, "un rol")
    try:
        return db.insertar("usuarios", usuario=usuario, nombre=nombre,
                           clave=generate_password_hash(validar_clave(clave, usuario)), rol=rol,
                           atiende=int(atiende), registro=registro, especialidad=especialidad,
                           debe_cambiar=int(debe_cambiar))
    except db.ErrorDeIntegridad:
        raise ValueError("Ya existe ese nombre de usuario")


def poner_clave(uid, clave, provisoria=False):
    """Cambia la contraseña y cierra las sesiones abiertas de ese usuario."""
    db.ejecutar("UPDATE usuarios SET clave=?, debe_cambiar=?, intentos=0, bloqueado_hasta=NULL, sesion=sesion+1 "
                "WHERE id=?", (generate_password_hash(clave), int(provisoria), uid))


def clave_provisoria(usuario):
    u = db.consultar_uno("SELECT * FROM usuarios WHERE usuario = ?", (usuario,))
    if not u:
        return None
    letras = "abcdefghjkmnpqrstuvwxyz23456789"
    clave = "-".join("".join(secrets.choice(letras) for _ in range(4)) for _ in range(3))
    poner_clave(u["id"], clave, provisoria=True)
    auditar("contraseña provisoria generada", detalle=u["usuario"])
    return clave


def verificar(usuario, clave):
    """Devuelve el usuario si puede entrar; si no, lanza ValueError con el mensaje."""
    u = db.consultar_uno("SELECT * FROM usuarios WHERE usuario = ? AND activo = 1", (usuario,))
    if u and u["bloqueado_hasta"] and u["bloqueado_hasta"] > ahora():
        auditar("ingreso bloqueado", usuario=u)
        raise ValueError(f"Demasiados intentos. Probá de nuevo después de las {u['bloqueado_hasta'][11:16]}.")
    if not check_password_hash(u["clave"] if u else _FALSA, clave) or not u:
        if u:
            # suma en la base, no en memoria: dos intentos a la vez cuentan los dos
            db.ejecutar("UPDATE usuarios SET intentos = intentos + 1 WHERE id = ?", (u["id"],))
            if db.valor("SELECT intentos FROM usuarios WHERE id = ?", (u["id"],)) >= MAX_INTENTOS:
                hasta = (datetime.now() + timedelta(minutes=BLOQUEO_MIN)).strftime("%Y-%m-%d %H:%M:%S")
                db.ejecutar("UPDATE usuarios SET bloqueado_hasta=?, intentos=0 WHERE id=?", (hasta, u["id"]))
        auditar("ingreso fallido", usuario=u or {"usuario": usuario[:40]})
        raise ValueError("Usuario o contraseña incorrectos")
    db.ejecutar("UPDATE usuarios SET intentos=0, bloqueado_hasta=NULL, ultimo_acceso=? WHERE id=?", (ahora(), u["id"]))
    return u


def abrir_sesion(u):
    session.clear()
    session.update(uid=u["id"], sesion=u["sesion"], visto=datetime.now().timestamp(), csrf=secrets.token_hex(16))
    auditar("ingreso", usuario=u)


def profesionales():
    return db.consultar("SELECT id, nombre, registro, especialidad FROM usuarios WHERE atiende=1 AND activo=1 ORDER BY nombre")


def con_agenda(filas):
    """Agrega a cada médico su horario y su color fijo para reconocerlo en la agenda."""
    import agenda
    for f in filas:
        f["horario"], f["color"] = agenda.horario(f["id"]), COLORES[(f["id"] - 1) % len(COLORES)]
    return filas


def profesional(pid):
    try:
        pid = int(pid or 0)
    except ValueError:
        pid = 0
    p = db.consultar_uno("SELECT * FROM usuarios WHERE id = ? AND atiende = 1 AND activo = 1", (pid,))
    if not p:
        raise ValueError("Elegí el médico")
    return p


# ---------------------------------------------------------------- pantallas

@bp.route("/mi-cuenta", methods=["GET", "POST"])
def mi_cuenta():
    if request.method == "POST":
        try:
            if not check_password_hash(g.usuario["clave"], request.form.get("actual", "")):
                raise ValueError("La contraseña actual no es correcta")
            nueva = request.form.get("nueva", "")
            if nueva != request.form.get("repetir"):
                raise ValueError("Las dos contraseñas nuevas no son iguales")
            if nueva == request.form.get("actual"):
                raise ValueError("La contraseña nueva tiene que ser distinta")
            poner_clave(g.usuario["id"], validar_clave(nueva, g.usuario["usuario"]))
            auditar("contraseña cambiada")
            abrir_sesion(db.consultar_uno("SELECT * FROM usuarios WHERE id = ?", (g.usuario["id"],)))
            flash("Contraseña cambiada. Se cerraron tus otras sesiones.", "ok")
            return redirect(url_for("inicio"))
        except ValueError as e:
            flash(str(e), "error")
    return render_template("mi_cuenta.html")


@bp.get("/medicos")
@requiere("agenda")
def medicos():
    import agenda
    hoy_ = hoy()
    filas = con_agenda(profesionales())
    citas = {f["pid"]: f["n"] for f in db.consultar(
        "SELECT profesional_id AS pid, COUNT(*) AS n FROM citas WHERE inicio >= ? AND inicio < ? "
        f"AND estado IN {agenda.OCUPAN} GROUP BY 1", (hoy_, hoy_ + " 24"))}
    pacs = {f["tratante_id"]: f["n"] for f in db.consultar(
        "SELECT tratante_id, COUNT(*) AS n FROM pacientes WHERE activo = 1 GROUP BY 1")}
    for f in filas:
        f["citas"], f["pacientes"], f["semana"] = citas.get(f["id"], 0), pacs.get(f["id"], 0), agenda.resumen_horario(f["horario"])
    return render_template("medicos.html", medicos=filas)


@bp.get("/usuarios")
@requiere("admin")
def lista():
    return render_template("usuarios.html", usuarios=db.consultar("SELECT * FROM usuarios ORDER BY activo DESC, nombre"),
                           PERMISOS=PERMISOS, POR_ROL=POR_ROL)


def _form_usuario():
    return dict(nombre=texto("nombre", True, "Nombre", 120), rol=opcion(request.form.get("rol"), ROLES, "un rol"),
                atiende=int(bool(request.form.get("atiende"))), registro=texto("registro", largo=60),
                especialidad=texto("especialidad", largo=120))


def _form_horario():
    """Horario propio del médico en JSON, o None si usa el del consultorio."""
    import agenda
    if not request.form.get("atiende") or not request.form.get("horario_propio"):
        return None
    propio = agenda.horario_del_formulario(request.form)
    if not any(propio):
        raise ValueError("Cargá al menos un día en el horario propio, o destildalo para usar el del consultorio")
    return json.dumps(propio)


def _pantalla(u, f):
    import agenda
    try:
        horario = agenda.horario_del_formulario(request.form) if request.method == "POST" else agenda.horario(u and u["id"])
    except ValueError:
        horario = agenda.horario(u and u["id"])
    propio = bool(request.form.get("horario_propio")) if request.method == "POST" else bool(u and u["horario"])
    return render_template("usuario_form.html", u=u, f=f, horario=horario, propio=propio, DIAS=DIAS,
                           medico=bool(request.args.get("medico")))


@bp.route("/usuarios/nuevo", methods=["GET", "POST"])
@requiere("admin")
def nuevo():
    if request.method == "POST":
        try:
            datos, propio = _form_usuario(), _form_horario()
            usuario = texto("usuario", True, "Usuario")
            uid = crear_usuario(usuario, clave=request.form.get("clave", ""), debe_cambiar=True, **datos)
            db.ejecutar("UPDATE usuarios SET horario=? WHERE id=?", (propio, uid))
            auditar("usuario creado", detalle=f"{usuario} ({ROLES[datos['rol']]})")
            flash(f"Usuario «{usuario}» creado. Al entrar va a tener que elegir su propia contraseña.", "ok")
            return redirect(url_for("usuarios.medicos" if datos["atiende"] else "usuarios.lista"))
        except ValueError as e:
            flash(str(e), "error")
    f = request.form
    if request.method == "GET" and request.args.get("medico"):
        f = {"rol": "odontologo", "atiende": 1}
    return _pantalla(None, f)


@bp.route("/usuarios/<int:uid>", methods=["GET", "POST"])
@requiere("admin")
def editar(uid):
    u = db.consultar_uno("SELECT * FROM usuarios WHERE id = ?", (uid,)) or abort(404)
    if request.method == "POST":
        try:
            datos, propio = _form_usuario(), _form_horario()
            activo = int(bool(request.form.get("activo")))
            with db.lote():
                otros = db.valor("SELECT COUNT(*) FROM usuarios WHERE rol='admin' AND activo=1 AND id<>?", (uid,))
                if not otros and (datos["rol"] != "admin" or not activo):
                    raise ValueError("Tiene que quedar al menos un administrador activo")
                cambia_acceso = datos["rol"] != u["rol"] or activo != u["activo"]
                db.ejecutar("UPDATE usuarios SET nombre=?, rol=?, atiende=?, registro=?, especialidad=?, activo=?, "
                            "horario=?, sesion=sesion+? WHERE id=?", (*datos.values(), activo, propio, int(cambia_acceso), uid))
                auditar("usuario editado", detalle=f"{u['usuario']}: {ROLES[datos['rol']]}, {'activo' if activo else 'desactivado'}")
            flash("Usuario guardado.", "ok")
            return redirect(url_for("usuarios.medicos" if datos["atiende"] and activo else "usuarios.lista"))
        except ValueError as e:
            flash(str(e), "error")
    return _pantalla(u, request.form if request.method == "POST" else u)


@bp.post("/usuarios/<int:uid>/clave")
@requiere("admin")
def provisoria(uid):
    u = db.consultar_uno("SELECT * FROM usuarios WHERE id = ?", (uid,)) or abort(404)
    clave = clave_provisoria(u["usuario"])
    flash(f"Contraseña provisoria de «{u['usuario']}»: {clave} (anotala, no se vuelve a mostrar)", "ok")
    return redirect(url_for("usuarios.lista"))


@bp.get("/registro")
@requiere("admin")
def registro():
    pagina = max(1, request.args.get("p", 1, int))
    quien, paciente = request.args.get("usuario", ""), request.args.get("paciente", 0, int)
    donde, params = ["1=1"], []
    if quien:
        donde.append("usuario = ?")
        params.append(quien)
    if paciente:
        donde.append("paciente_id = ?")
        params.append(paciente)
    filas = db.consultar(f"SELECT * FROM auditoria WHERE {' AND '.join(donde)} ORDER BY id DESC LIMIT 101 OFFSET ?",
                         (*params, (pagina - 1) * 100))
    from pacientes import nombres
    ns = nombres({f["paciente_id"] for f in filas if f["paciente_id"]})
    for f in filas:
        f["paciente"] = ns.get(f["paciente_id"], "")
        try:
            f["detalle"] = cifrado.descifrar(f["detalle"], "auditoria")
        except cifrado.ErrorDeCifrado:
            f["detalle"] = "(registro alterado)"
    return render_template("registro.html", filas=filas[:100], hay_mas=len(filas) > 100, pagina=pagina, quien=quien,
                           paciente=paciente, usuarios=db.consultar("SELECT usuario FROM usuarios ORDER BY usuario"))
