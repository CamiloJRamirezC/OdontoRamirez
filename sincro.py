"""Trabajo sin conexión: qué se lleva el dispositivo, cómo vuelve y qué pasa si dos equipos cambian lo mismo.

El dispositivo guarda los datos cifrados con el PIN que elige el usuario. Los cambios hechos sin conexión
se mandan como operaciones con identificador propio: si se corta a mitad de camino y se reenvían, no se duplican.
"""
import json
import uuid as uuids
from datetime import date, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import agenda
import cifrado
import db
import pacientes
import usuarios
from comun import ahora, auditar, fusionar, puede, requiere

bp = Blueprint("sincro", __name__)
CAMPOS_CITA = {"dia": "Día", "hora": "Hora", "minutos": "Duración", "estado": "Estado", "motivo": "Motivo", "nota": "Nota"}


def _habilitado():
    if db.obtener_config("sin_conexion", "1") != "1":
        abort(403, "El uso sin conexión está desactivado en Configuración.")


@bp.get("/api/sincro/sesion")
@requiere("pacientes")
def sesion():
    from app import token_csrf
    return {"usuario": g.usuario["nombre"], "uid": g.usuario["id"], "csrf": token_csrf()}


@bp.get("/api/sincro/datos")
@requiere("pacientes")
def datos():
    """Copia para consultar sin conexión: pacientes, agenda (7 días atrás a 60 adelante) y últimas 3 consultas."""
    _habilitado()
    clinica = puede("clinica")
    consultas = {}
    if clinica:
        for f in db.consultar("SELECT c.paciente_id, c.fecha, c.datos, u.nombre AS profesional FROM consultas c JOIN usuarios u "
                              "ON u.id=c.usuario_id WHERE anulada=0 ORDER BY c.fecha DESC, c.id DESC"):
            lista = consultas.setdefault(f["paciente_id"], [])
            if len(lista) < 3:
                lista.append({"fecha": f["fecha"], "profesional": f["profesional"], **cifrado.descifrar(f["datos"], "consultas")})
    ps = pacientes.todos(con_medico=clinica)
    uuid_de = {p["id"]: p["uuid"] for p in ps}
    h = date.today()
    citas = agenda.citas_entre((h - timedelta(days=7)).isoformat(), (h + timedelta(days=60)).isoformat())
    auditar("datos copiados al dispositivo", detalle=f"{len(ps)} pacientes")
    from app import token_csrf
    return {"generado": ahora(), "usuario": g.usuario["nombre"], "uid": g.usuario["id"], "csrf": token_csrf(), "clinica": clinica,
            "atiende": bool(g.usuario["atiende"]), "profesionales": usuarios.profesionales(), "horario": agenda.horario(),
            "pacientes": [{"uuid": p["uuid"], **{k: p[k] for k in pacientes.PERSONALES},
                           **({"medico": p["medico"], "consultas": consultas.get(p["id"], [])} if clinica else {})} for p in ps],
            "citas": [{"uuid": c["uuid"], "paciente": uuid_de[c["paciente_id"]], "profesional": c["profesional_id"], "dia": c["dia"],
                       "hora": c["hora"], "minutos": c["minutos"], "estado": c["estado"], "motivo": c["motivo"], "nota": c["nota"]}
                      for c in citas if c["paciente_id"] in uuid_de]}


# ---------------------------------------------------------------- recibir cambios

def _paciente(uid):
    f = db.consultar_uno("SELECT id FROM pacientes WHERE uuid=?", (str(uid),))
    if not f:
        raise ValueError("El paciente ya no existe")
    return f["id"]


def _uuid(valor):
    try:
        return str(uuids.UUID(str(valor)))
    except ValueError:
        raise ValueError("Identificador no válido")


def _anotar_conflicto(tipo, datos_, paciente_id=None, cita_id=None):
    db.insertar("conflictos", fecha=ahora(), usuario_id=g.usuario["id"], tipo=tipo, paciente_id=paciente_id, cita_id=cita_id,
                datos=cifrado.cifrar(datos_, "conflictos"))
    auditar("conflicto de sincronización", paciente_id)


def _texto(d):
    return {str(k): str(v if v is not None else "") for k, v in (d or {}).items()} if isinstance(d, dict) else {}


def _aplicar(op):
    """Devuelve 'ok' o 'conflicto'. Lanza ValueError si la operación no se puede aplicar."""
    tipo, d, base = op.get("tipo"), op.get("datos") or {}, _texto(op.get("base"))
    if tipo in ("paciente_nuevo", "paciente_editar", "cita_nueva", "consulta_nueva") and not isinstance(d, dict):
        raise ValueError("Datos no válidos")
    if tipo == "paciente_nuevo":
        uid = _uuid(op.get("uuid"))
        if not db.valor("SELECT COUNT(*) FROM pacientes WHERE uuid=?", (uid,)):
            pacientes.crear(_texto(d), uid=uid, tratante_id=g.usuario["id"] if g.usuario["atiende"] else None)
        return "ok"
    if tipo == "paciente_editar":
        pid = _paciente(op.get("uuid"))
        nuevo = {k: v for k, v in _texto(d).items() if k in pacientes.PERSONALES}
        conflictos = pacientes.modificar(pid, base, nuevo)
        if conflictos:
            _anotar_conflicto("paciente", conflictos, pid)
        return "conflicto" if conflictos else "ok"
    if tipo == "consulta_nueva":
        if not puede("clinica"):
            raise ValueError("Tu usuario no puede cargar consultas")
        uid = _uuid(op.get("uuid"))
        if not db.valor("SELECT COUNT(*) FROM consultas WHERE uuid=?", (uid,)):
            pacientes.crear_consulta(_paciente(op.get("paciente")), d, d.get("fecha"), uid)
        return "ok"
    if tipo == "cita_nueva":
        uid, pid = _uuid(op.get("uuid")), _paciente(op.get("paciente"))
        if db.valor("SELECT COUNT(*) FROM citas WHERE uuid=?", (uid,)):
            return "ok"
        try:
            agenda.crear(pid, d.get("profesional"), d.get("dia"), d.get("hora"), d.get("minutos"), str(d.get("motivo") or ""),
                         str(d.get("nota") or ""), uid=uid)
            return "ok"
        except agenda.Superpuesta as e:
            _anotar_conflicto("cita_nueva", {**{k: d.get(k) for k in (*CAMPOS_CITA, "profesional")}, "mensaje": str(e)}, pid)
            return "conflicto"
    if tipo == "cita_editar":
        fila = db.consultar_uno("SELECT id FROM citas WHERE uuid=?", (str(op.get("uuid")),))
        if not fila:
            raise ValueError("La cita ya no existe")
        c = agenda.obtener(fila["id"])
        actual = {k: str(c[k]) for k in CAMPOS_CITA}
        final, conflictos = fusionar(actual, base, {k: v for k, v in _texto(d).items() if k in CAMPOS_CITA})
        # Día, hora y duración son una sola decisión: si uno chocó, no se mueve a medias
        if any(k in conflictos for k in ("dia", "hora", "minutos")):
            for k in ("dia", "hora", "minutos"):
                if final[k] != actual[k]:
                    conflictos[k] = {"actual": actual[k], "nuevo": final[k]}
                    final[k] = actual[k]
        if final != actual:
            try:
                agenda.modificar(c["id"], c["profesional_id"], final["dia"], final["hora"], final["minutos"], final["motivo"],
                                 final["nota"], c["recordar_horas"], final["estado"])
            except agenda.Superpuesta as e:
                conflictos = {**conflictos, **{k: {"actual": actual[k], "nuevo": final[k]} for k in CAMPOS_CITA if final[k] != actual[k]}}
                _anotar_conflicto("cita", {"campos": conflictos, "mensaje": str(e)}, c["paciente_id"], c["id"])
                return "conflicto"
        if conflictos:
            _anotar_conflicto("cita", {"campos": conflictos}, c["paciente_id"], c["id"])
        return "conflicto" if conflictos else "ok"
    raise ValueError("Operación desconocida")


@bp.post("/api/sincro/cambios")
@requiere("pacientes")
def cambios():
    _habilitado()
    ops = (request.get_json(silent=True) or {}).get("ops")
    if not isinstance(ops, list) or len(ops) > 500:
        abort(400)
    salida = []
    for op in ops:
        if not isinstance(op, dict):
            abort(400)
        try:
            oid = _uuid(op.get("id"))
            with db.lote():
                previa = db.consultar_uno("SELECT resultado FROM sincro_ops WHERE id=?", (oid,))
                if previa:
                    r = json.loads(previa["resultado"])
                else:
                    r = {"id": oid, "resultado": _aplicar(op)}
                    db.insertar("sincro_ops", id=oid, fecha=ahora(), usuario_id=g.usuario["id"], resultado=json.dumps(r))
        except (ValueError, TypeError, AttributeError) as e:
            # No se guarda como hecha: queda en el dispositivo para corregirla o descartarla
            r = {"id": op.get("id"), "resultado": "error", "mensaje": str(e) if isinstance(e, ValueError) else "Datos no válidos"}
        salida.append(r)
    return {"resultados": salida}


# ---------------------------------------------------------------- resolver conflictos

@bp.get("/conflictos")
@requiere("agenda")
def lista():
    filas = db.consultar("SELECT c.*, u.nombre AS usuario FROM conflictos c JOIN usuarios u ON u.id=c.usuario_id "
                         "WHERE resuelto IS NULL ORDER BY c.id")
    ns = pacientes.nombres({f["paciente_id"] for f in filas})
    for f in filas:
        f["d"], f["paciente"] = cifrado.descifrar(f["datos"], "conflictos"), ns.get(f["paciente_id"], "")
        f["campos"] = f["d"] if f["tipo"] == "paciente" else f["d"].get("campos", {})
    return render_template("conflictos.html", filas=filas, etiquetas={**pacientes.PERSONALES, **CAMPOS_CITA})


@bp.post("/conflictos/<int:cid>")
@requiere("agenda")
def resolver(cid):
    c = db.consultar_uno("SELECT * FROM conflictos WHERE id=? AND resuelto IS NULL", (cid,)) or abort(404)
    d = cifrado.descifrar(c["datos"], "conflictos")
    usar = request.form.get("usar") == "dispositivo"
    try:
        with db.lote():
            if usar and c["tipo"] == "paciente":
                actual = pacientes.obtener(c["paciente_id"])
                pacientes.modificar(c["paciente_id"], {k: actual[k] for k in d}, {k: v["nuevo"] for k, v in d.items()})
            elif usar and c["tipo"] == "cita":
                a = agenda.obtener(c["cita_id"])
                f = {**{k: a[k] for k in CAMPOS_CITA}, **{k: v["nuevo"] for k, v in d["campos"].items()}}
                agenda.modificar(a["id"], a["profesional_id"], f["dia"], f["hora"], f["minutos"], f["motivo"], f["nota"],
                                 a["recordar_horas"], f["estado"])
            db.ejecutar("UPDATE conflictos SET resuelto=? WHERE id=?", (ahora(), cid))
            auditar("conflicto resuelto", c["paciente_id"], "versión del dispositivo" if usar else "versión del consultorio")
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("sincro.lista"))
    if usar and c["tipo"] == "cita_nueva":
        return redirect(url_for("agenda.nueva", paciente=c["paciente_id"], dia=d.get("dia"), prof=d.get("profesional"), motivo=d.get("motivo")))
    flash("Resuelto.", "ok")
    return redirect(url_for("sincro.lista"))
