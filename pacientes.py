"""Pacientes: datos personales, ficha médica y consultas (evolución por fecha)."""
import json
import re
import unicodedata
import uuid
from datetime import date

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import cifrado
import db
import usuarios
from comun import ahora, auditar, fecha_corta, fusionar, hoy, leer_fecha, puede, requiere, texto

bp = Blueprint("pacientes", __name__)

PERSONALES = {"nombre": "Nombre", "apellido": "Apellido", "cedula": "Cédula", "nacimiento": "Fecha de nacimiento",
              "telefono": "Teléfono", "correo": "Correo", "direccion": "Dirección",
              "emergencia_nombre": "Contacto de emergencia", "emergencia_vinculo": "Vínculo",
              "emergencia_telefono": "Teléfono de emergencia", "responsable": "Responsable (si es menor)", "notas": "Notas"}
MEDICOS = {"alergias": "Alergias", "antecedentes": "Antecedentes médicos", "medicamentos": "Medicamentos que toma",
           "observaciones": "Otras observaciones"}
CONSULTA = {"motivo": "Motivo de consulta", "examen": "Examen clínico", "diagnostico": "Diagnóstico",
            "plan": "Plan de tratamiento", "evolucion": "Evolución / lo que se hizo", "indicaciones": "Indicaciones",
            "control": "Próximo control"}


def normalizar(t):
    t = unicodedata.normalize("NFD", str(t or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


# ---------------------------------------------------------------- acceso

def _abrir(fila, con_medico=False):
    p = {**{k: "" for k in PERSONALES}, **cifrado.descifrar(fila["datos"], "pacientes")}
    p.update({k: fila[k] for k in ("id", "uuid", "activo", "ejemplo", "creado", "actualizado", "tratante_id")})
    p["completo"] = f"{p['nombre']} {p['apellido']}".strip()
    if con_medico:
        p["medico"] = {**{k: "" for k in MEDICOS}, **(cifrado.descifrar(fila["medico"], "medico") or {})}
    return p


def obtener(pid, con_medico=False):
    fila = db.consultar_uno("SELECT * FROM pacientes WHERE id = ?", (pid,))
    return _abrir(fila, con_medico) if fila else None


def exigir(pid):
    return obtener(pid, puede("clinica")) or abort(404)


def todos(activos=True, con_medico=False):
    filas = db.consultar("SELECT * FROM pacientes" + (" WHERE activo = 1" if activos else ""))
    return sorted((_abrir(f, con_medico) for f in filas), key=lambda p: normalizar(p["apellido"] + " " + p["nombre"]))


def varios(ids):
    ids = [i for i in ids if i]
    salida = {}
    for desde in range(0, len(ids), 500):
        tanda = ids[desde:desde + 500]
        for f in db.consultar(f"SELECT * FROM pacientes WHERE id IN ({','.join('?' * len(tanda))})", tanda):
            salida[f["id"]] = _abrir(f)
    return salida


def nombres(ids):
    return {i: p["completo"] for i, p in varios(ids).items()}


def buscar(q, lista):
    palabras = normalizar(q).split()
    digitos = re.sub(r"\D", "", q)
    if not palabras:
        return lista

    def coincide(p):
        donde = normalizar(f"{p['nombre']} {p['apellido']}")
        numeros = [re.sub(r"\D", "", p[c]) for c in ("cedula", "telefono")]
        return all(x in donde for x in palabras) or (len(digitos) >= 3 and digitos == re.sub(r"[\s.\-+]", "", q)
                                                     and any(digitos in n for n in numeros))
    return [p for p in lista if coincide(p)]


# ---------------------------------------------------------------- guardar

def validar(datos):
    """Limpia y verifica los datos personales. Lanza ValueError."""
    d = {k: str(datos.get(k) or "").strip()[:500] for k in PERSONALES}
    if not d["nombre"] or not d["apellido"]:
        raise ValueError("Nombre y apellido son obligatorios")
    if d["nacimiento"]:
        d["nacimiento"] = leer_fecha(d["nacimiento"], nombre="fecha de nacimiento")
        if d["nacimiento"] > hoy():
            raise ValueError("La fecha de nacimiento no puede ser futura")
    if d["correo"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", d["correo"]):
        raise ValueError("El correo no es válido")
    if d["cedula"]:
        d["cedula"] = d["cedula"].upper()
        solo = re.sub(r"[.\s]", "", d["cedula"])
        if solo.isdigit():
            d["cedula"] = f"{int(solo):,}".replace(",", ".")
    return d


def cedula_repetida(cedula, excepto=None):
    clave = re.sub(r"\W", "", cedula)
    if not clave:
        return None
    return next((p for p in todos(activos=False) if p["id"] != excepto and re.sub(r"\W", "", p["cedula"]) == clave), None)


def tratante_del_formulario(vigente=None):
    """Id del médico tratante elegido, o None. Se acepta el que ya tenía aunque hoy no atienda."""
    elegido = request.form.get("tratante", 0, int)
    if not elegido or elegido == vigente:
        return elegido or None
    return usuarios.profesional(elegido)["id"]


def cambiar_tratante(pid, tratante_id):
    if db.ejecutar("UPDATE pacientes SET tratante_id=? WHERE id=? AND tratante_id IS NOT ?", (tratante_id, pid, tratante_id)):
        nombre = db.valor("SELECT nombre FROM usuarios WHERE id=?", (tratante_id,), "ninguno")
        auditar("médico tratante cambiado", pid, nombre)


def crear(datos, medico=None, uid=None, ejemplo=0, tratante_id=None):
    d = validar(datos)
    with db.lote():
        repetido = cedula_repetida(d["cedula"])
        if repetido:
            raise ValueError(f"Ya hay un paciente con esa cédula: {repetido['completo']}")
        pid = db.insertar("pacientes", uuid=uid or str(uuid.uuid4()), ejemplo=ejemplo, tratante_id=tratante_id, creado=ahora(), actualizado=ahora(),
                          datos=cifrado.cifrar(d, "pacientes"), medico=cifrado.cifrar(medico, "medico") if medico else None)
        auditar("paciente creado", pid)
    return pid


def modificar(pid, base, nuevo):
    """Guarda los cambios sobre la versión actual. Devuelve los conflictos (vacío = todo guardado).
    Si otro equipo cambió otros campos mientras tanto, se conservan los dos cambios."""
    with db.lote():
        actual = obtener(pid)
        actual = {k: actual[k] for k in PERSONALES}
        final, conflictos = fusionar(actual, base, nuevo)
        final = validar(final)
        if final["cedula"] != actual["cedula"]:
            repetido = cedula_repetida(final["cedula"], pid)
            if repetido:
                raise ValueError(f"Ya hay un paciente con esa cédula: {repetido['completo']}")
        cambios = {k: [actual[k], final[k]] for k in PERSONALES if actual[k] != final[k]}
        if cambios:
            db.ejecutar("UPDATE pacientes SET datos=?, actualizado=? WHERE id=?",
                        (cifrado.cifrar(final, "pacientes"), ahora(), pid))
            auditar("datos personales editados", pid, cambios)
    return conflictos


def guardar_medico(pid, base, nuevo):
    with db.lote():
        actual = obtener(pid, True)["medico"]
        final, conflictos = fusionar(actual, base, nuevo)
        cambios = {k: [actual[k], final[k]] for k in MEDICOS if actual[k] != final[k]}
        if cambios:
            db.ejecutar("UPDATE pacientes SET medico=?, actualizado=? WHERE id=?",
                        (cifrado.cifrar(final, "medico"), ahora(), pid))
            auditar("ficha médica editada", pid, cambios)
    return conflictos


def crear_consulta(pid, datos, fecha=None, uid=None, usuario_id=None):
    d = {k: str(datos.get(k) or "").replace("\r\n", "\n").strip()[:8000] for k in CONSULTA}
    if d["control"]:
        d["control"] = leer_fecha(d["control"], nombre="fecha de control")
    if not any(d[k] for k in CONSULTA if k != "control"):
        raise ValueError("Escribí al menos un dato de la consulta")
    fecha = leer_fecha(fecha, hoy())
    if fecha > hoy():
        raise ValueError("La fecha de la consulta no puede ser futura")
    with db.lote():
        cid = db.insertar("consultas", uuid=uid or str(uuid.uuid4()), paciente_id=pid, usuario_id=usuario_id or g.usuario["id"],
                          fecha=fecha, creado=ahora(), datos=cifrado.cifrar(d, "consultas"))
        auditar("consulta registrada", pid, f"consulta del {fecha_corta(fecha)}")
    return cid


def consultas_de(pid, con_anuladas=True):
    filas = db.consultar("SELECT c.*, u.nombre AS profesional FROM consultas c JOIN usuarios u ON u.id = c.usuario_id "
                         "WHERE paciente_id = ?" + ("" if con_anuladas else " AND anulada = 0")
                         + " ORDER BY fecha DESC, c.id DESC", (pid,))
    for f in filas:
        f.update({"d": {**{k: "" for k in CONSULTA}, **cifrado.descifrar(f.pop("datos"), "consultas")}})
        f["editable"] = bool(not f["anulada"] and g.get("usuario") and f["usuario_id"] == g.usuario["id"]
                             and f["creado"][:10] == hoy())
    return filas


def _base():
    try:
        base = json.loads(request.form.get("base") or "{}")
        return base if isinstance(base, dict) else {}
    except ValueError:
        return {}


def _avisar_conflictos(conflictos, etiquetas):
    for campo, c in conflictos.items():
        flash(f"«{etiquetas[campo]}» cambió en otro equipo mientras editabas. Ahí dice: «{c['actual'] or 'vacío'}». "
              "Revisá y volvé a guardar.", "error")


# ---------------------------------------------------------------- pantallas

@bp.get("/pacientes")
@requiere("pacientes")
def lista():
    q = request.args.get("q", "").strip()
    archivados = bool(request.args.get("archivados"))
    medico_id = request.args.get("medico", 0, int)
    encontrados = [p for p in buscar(q, todos(activos=False)) if bool(p["activo"]) != archivados
                   and (not medico_id or p["tratante_id"] == medico_id)]
    return render_template("pacientes.html", profs=usuarios.profesionales(), medico=medico_id,
                           medicos={u["id"]: u["nombre"] for u in db.consultar("SELECT id, nombre FROM usuarios")}, pacientes=encontrados[:100], total=len(encontrados), q=q, archivados=archivados)


@bp.get("/api/pacientes")
@requiere("pacientes")
def api_buscar():
    q = request.args.get("q", "").strip()
    return {"pacientes": [{"id": p["id"], "nombre": p["completo"], "cedula": p["cedula"], "telefono": p["telefono"]}
                          for p in buscar(q, todos())[:12]] if q else []}


@bp.route("/pacientes/nuevo", methods=["GET", "POST"])
@requiere("pacientes")
def nuevo():
    if request.method == "POST":
        try:
            datos = {k: texto(k, largo=500) for k in PERSONALES}
            medico = {k: texto(k) for k in MEDICOS} if puede("clinica") else None
            pid = crear(datos, medico if medico and any(medico.values()) else None, tratante_id=tratante_del_formulario())
            flash("Paciente registrado.", "ok")
            return redirect(url_for("agenda.nueva", paciente=pid) if request.form.get("luego") == "cita"
                            else url_for("pacientes.ficha", pid=pid))
        except ValueError as e:
            flash(str(e), "error")
    profs = usuarios.profesionales()
    sugerido = g.usuario["id"] if g.usuario["atiende"] else (profs[0]["id"] if len(profs) == 1 else 0)
    return render_template("paciente_form.html", p=None, f=request.form, base="{}", profs=profs,
                           tratante=request.form.get("tratante", sugerido, int))


@bp.get("/pacientes/<int:pid>")
@requiere("pacientes")
def ficha(pid):
    p = exigir(pid)
    auditar("ficha vista" if puede("clinica") else "datos personales vistos", pid)
    citas = db.consultar("SELECT c.*, u.nombre AS profesional FROM citas c JOIN usuarios u ON u.id=c.profesional_id "
                         "WHERE paciente_id = ? ORDER BY inicio DESC", (pid,)) if puede("agenda") else []
    for c in citas:
        c["motivo"] = cifrado.descifrar(c["datos"], "citas").get("motivo", "")
    import caja
    return render_template("ficha.html", p=p, tratante=db.valor("SELECT nombre FROM usuarios WHERE id=?", (p["tratante_id"],), ""), citas=citas, consultas=consultas_de(pid) if puede("clinica") else [],
                           cuenta=caja.cuenta(pid) if puede("presupuestos") else None,
                           CONSULTA=CONSULTA, MEDICOS=MEDICOS, PERSONALES=PERSONALES, seccion="ficha")


@bp.route("/pacientes/<int:pid>/editar", methods=["GET", "POST"])
@requiere("pacientes")
def editar(pid):
    p = exigir(pid)
    actuales = {k: p[k] for k in PERSONALES}
    formulario, base = actuales, actuales
    if request.method == "POST":
        formulario = {k: str(request.form.get(k) or "") for k in PERSONALES}
        base = {k: str(v) for k, v in _base().items() if k in PERSONALES}
        try:
            with db.lote():
                tratante = tratante_del_formulario(p["tratante_id"])
                conflictos = modificar(pid, base, validar(formulario))
                if tratante != p["tratante_id"]:
                    cambiar_tratante(pid, tratante)
            if not conflictos:
                flash("Datos guardados.", "ok")
                return redirect(url_for("pacientes.ficha", pid=pid))
            _avisar_conflictos(conflictos, PERSONALES)
            vigente = obtener(pid)
            base = {k: vigente[k] for k in PERSONALES}
        except ValueError as e:
            flash(str(e), "error")
    profs = usuarios.profesionales()
    if p["tratante_id"] and p["tratante_id"] not in {x["id"] for x in profs}:
        profs += db.consultar("SELECT id, nombre FROM usuarios WHERE id=?", (p["tratante_id"],))
    return render_template("paciente_form.html", p=p, f=formulario, base=json.dumps(base, ensure_ascii=False), profs=profs,
                           tratante=request.form.get("tratante", p["tratante_id"] or 0, int))


@bp.route("/pacientes/<int:pid>/medico", methods=["GET", "POST"])
@requiere("clinica")
def medico(pid):
    p = exigir(pid)
    formulario = base = p["medico"]
    if request.method == "POST":
        try:
            formulario = {k: texto(k) for k in MEDICOS}
            base = {k: str(v) for k, v in _base().items() if k in MEDICOS}
            conflictos = guardar_medico(pid, base, formulario)
            if not conflictos:
                flash("Ficha médica guardada.", "ok")
                return redirect(url_for("pacientes.ficha", pid=pid))
            _avisar_conflictos(conflictos, MEDICOS)
            base = obtener(pid, True)["medico"]
        except ValueError as e:
            flash(str(e), "error")
    return render_template("medico_form.html", p=p, f=formulario, MEDICOS=MEDICOS,
                           base=json.dumps(base, ensure_ascii=False))


@bp.post("/pacientes/<int:pid>/archivar")
@requiere("pacientes")
def archivar(pid):
    p = exigir(pid)
    nuevo_estado = 0 if p["activo"] else 1
    db.ejecutar("UPDATE pacientes SET activo=?, actualizado=? WHERE id=?", (nuevo_estado, ahora(), pid))
    auditar("paciente reactivado" if nuevo_estado else "paciente archivado", pid)
    flash("Paciente reactivado." if nuevo_estado else
          "Paciente archivado: no aparece en las búsquedas, pero su historia se conserva completa.", "ok")
    return redirect(url_for("pacientes.ficha", pid=pid))


@bp.route("/pacientes/<int:pid>/consultas/nueva", methods=["GET", "POST"])
@requiere("clinica")
def consulta_nueva(pid):
    p = exigir(pid)
    cita_id = request.values.get("cita", 0, int)
    cita = db.consultar_uno("SELECT * FROM citas WHERE id=? AND paciente_id=?", (cita_id, pid)) if cita_id else None
    f = request.form
    if request.method == "POST":
        try:
            with db.lote():
                crear_consulta(pid, request.form, request.form.get("fecha"))
                if cita and cita["estado"] in ("agendada", "confirmada"):
                    db.ejecutar("UPDATE citas SET estado='atendida', actualizado=? WHERE id=?", (ahora(), cita["id"]))
            flash("Consulta registrada.", "ok")
            return redirect(url_for("pacientes.ficha", pid=pid) + "#consultas")
        except ValueError as e:
            flash(str(e), "error")
    elif cita:
        f = {"motivo": cifrado.descifrar(cita["datos"], "citas").get("motivo", ""), "fecha": min(cita["inicio"][:10], hoy())}
    return render_template("consulta_form.html", p=p, c=None, f=f, CONSULTA=CONSULTA, cita=cita_id)


@bp.route("/consultas/<int:cid>/editar", methods=["GET", "POST"])
@requiere("clinica")
def consulta_editar(cid):
    c = db.consultar_uno("SELECT * FROM consultas WHERE id = ?", (cid,)) or abort(404)
    c = next(x for x in consultas_de(c["paciente_id"]) if x["id"] == cid)
    p = exigir(c["paciente_id"])
    if not c["editable"]:
        flash("Una consulta solo la puede corregir quien la escribió y en el mismo día. Después, registrá una nueva "
              "aclaración o anulala.", "error")
        return redirect(url_for("pacientes.ficha", pid=p["id"]))
    f = {**c["d"], "fecha": c["fecha"]}
    if request.method == "POST":
        f = request.form
        try:
            d = {k: texto(k, largo=8000) for k in CONSULTA}
            if d["control"]:
                d["control"] = leer_fecha(d["control"], nombre="fecha de control")
            if not any(d[k] for k in CONSULTA if k != "control"):
                raise ValueError("Escribí al menos un dato de la consulta")
            with db.lote():
                db.ejecutar("UPDATE consultas SET datos=? WHERE id=?", (cifrado.cifrar(d, "consultas"), cid))
                auditar("consulta corregida", p["id"], {k: [c["d"][k], d[k]] for k in CONSULTA if c["d"][k] != d[k]})
            flash("Consulta corregida.", "ok")
            return redirect(url_for("pacientes.ficha", pid=p["id"]) + "#consultas")
        except ValueError as e:
            flash(str(e), "error")
    return render_template("consulta_form.html", p=p, c=c, f=f, CONSULTA=CONSULTA, cita=0)


@bp.post("/consultas/<int:cid>/anular")
@requiere("clinica")
def consulta_anular(cid):
    c = db.consultar_uno("SELECT * FROM consultas WHERE id = ?", (cid,)) or abort(404)
    if c["usuario_id"] != g.usuario["id"] and not puede("admin"):
        abort(403)
    motivo = texto("motivo", largo=300)
    if not motivo:
        flash("Escribí el motivo para anular la consulta.", "error")
    else:
        with db.lote():
            db.ejecutar("UPDATE consultas SET anulada=1 WHERE id=?", (cid,))
            auditar("consulta anulada", c["paciente_id"], f"consulta del {fecha_corta(c['fecha'])}: {motivo}")
        flash("Consulta anulada. Sigue visible, tachada, en el historial.", "ok")
    return redirect(url_for("pacientes.ficha", pid=c["paciente_id"]) + "#consultas")
