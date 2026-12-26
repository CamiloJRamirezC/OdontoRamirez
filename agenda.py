"""Agenda: día, semana y mes; horarios libres, sin superposiciones, y recordatorios."""
import json
import re
import uuid
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import cifrado
import db
import pacientes
import usuarios
from comun import DIAS, MESES, ahora, auditar, fecha_corta, hoy, leer_fecha, puede, requiere, telefono_wa, texto

bp = Blueprint("agenda", __name__)

ESTADOS = {"agendada": "Agendada", "confirmada": "Confirmada", "atendida": "Atendida", "cancelada": "Cancelada",
           "ausente": "Ausente"}
OCUPAN = ("agendada", "confirmada", "atendida")       # cancelada y ausente liberan el horario
DURACIONES = [15, 20, 30, 40, 45, 60, 75, 90, 120, 150, 180]
RECORDAR = {0: "Sin recordatorio", 2: "2 horas antes", 24: "1 día antes", 48: "2 días antes", 72: "3 días antes"}
HORARIO = [["07:00-12:00", "14:00-19:00"]] * 5 + [["07:00-12:00"], []]


class Superpuesta(ValueError):
    pass


# ---------------------------------------------------------------- horario de atención

def horario(profesional_id=None):
    """Horario propio del médico si tiene; si no, el del consultorio."""
    if profesional_id:
        propio = db.valor("SELECT horario FROM usuarios WHERE id = ?", (profesional_id,), None)
        if propio:
            return json.loads(propio)
    guardado = db.obtener_config("horario")
    return json.loads(guardado) if guardado else HORARIO


def resumen_horario(h):
    """[("lun a vie", "07:00 a 12:00 y 14:00 a 19:00"), ...] juntando los días seguidos iguales."""
    grupos = []
    for i, tramos in enumerate(h):
        if grupos and grupos[-1][2] == tramos:
            grupos[-1][1] = i
        else:
            grupos.append([i, i, tramos])
    return [(DIAS[a][:3] if a == b else f"{DIAS[a][:3]} {'y' if b == a + 1 else 'a'} {DIAS[b][:3]}",
             " y ".join(t.replace("-", " a ") for t in tramos)) for a, b, tramos in grupos if tramos]


def horario_del_formulario(form):
    salida = []
    for i, dia in enumerate(DIAS):
        tramos = []
        for n in (1, 2):
            desde, hasta = form.get(f"d{i}_{n}a", ""), form.get(f"d{i}_{n}b", "")
            if not desde and not hasta:
                continue
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", desde) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hasta) or desde >= hasta:
                raise ValueError(f"Revisá el horario del {dia}")
            if tramos and desde < tramos[-1][6:]:
                raise ValueError(f"Los dos turnos del {dia} se pisan")
            tramos.append(f"{desde}-{hasta}")
        salida.append(tramos)
    return salida


def libres(profesional_id, dia, minutos, excepto=None):
    """Horarios libres de ese día, cada 15 minutos, dentro del horario de atención."""
    ocupados = db.consultar(f"SELECT inicio, fin FROM citas WHERE profesional_id=? AND inicio < ? AND fin > ? AND id <> ? "
                            f"AND estado IN {OCUPAN}", (profesional_id, f"{dia} 24", f"{dia} 00:00", excepto or 0))
    salida, minimo = [], datetime.now().strftime("%Y-%m-%d %H:%M")
    for tramo in horario(profesional_id)[date.fromisoformat(dia).weekday()]:
        t = datetime.fromisoformat(f"{dia} {tramo[:5]}")
        fin_tramo = datetime.fromisoformat(f"{dia} {tramo[6:]}")
        while t + timedelta(minutes=minutos) <= fin_tramo:
            a, b = f"{t:%Y-%m-%d %H:%M}", f"{t + timedelta(minutes=minutos):%Y-%m-%d %H:%M}"
            if a >= minimo and not any(o["inicio"] < b and o["fin"] > a for o in ocupados):
                salida.append(a[11:])
            t += timedelta(minutes=15)
    return salida


# ---------------------------------------------------------------- citas

def _abrir(filas):
    ps = pacientes.varios({f["paciente_id"] for f in filas})
    for f in filas:
        f.update(cifrado.descifrar(f.pop("datos"), "citas"))
        p = ps.get(f["paciente_id"], {})
        f["color"] = usuarios.COLORES[(f["profesional_id"] - 1) % len(usuarios.COLORES)]
        f["paciente"], f["telefono"] = p.get("completo", ""), p.get("telefono", "")
        f["hora"], f["hasta"], f["dia"] = f["inicio"][11:], f["fin"][11:], f["inicio"][:10]
        f["minutos"] = int((datetime.fromisoformat(f["fin"]) - datetime.fromisoformat(f["inicio"])).total_seconds() // 60)
    return filas


SELECT = "SELECT c.*, u.nombre AS profesional FROM citas c JOIN usuarios u ON u.id = c.profesional_id "


def citas_entre(desde, hasta, profesional_id=None):
    sql, params = SELECT + "WHERE c.inicio >= ? AND c.inicio < ?", [desde, f"{hasta} 24"]
    if profesional_id:
        sql += " AND c.profesional_id = ?"
        params.append(profesional_id)
    return _abrir(db.consultar(sql + " ORDER BY c.inicio, c.id", params))


def obtener(cid):
    filas = _abrir(db.consultar(SELECT + "WHERE c.id = ?", (cid,)))
    return filas[0] if filas else None


def _momento(dia, hora, minutos):
    dia = leer_fecha(dia)
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hora or ""):
        raise ValueError("Elegí la hora de la cita")
    try:
        minutos = int(minutos)
    except (TypeError, ValueError):
        raise ValueError("Elegí la duración")
    if not 5 <= minutos <= 600:
        raise ValueError("La duración va de 5 minutos a 10 horas")
    inicio = datetime.fromisoformat(f"{dia} {hora}")
    fin = inicio + timedelta(minutes=minutos)
    if fin.date() != inicio.date():
        raise ValueError("La cita tiene que terminar en el mismo día")
    return f"{inicio:%Y-%m-%d %H:%M}", f"{fin:%Y-%m-%d %H:%M}"


def _verificar_libre(profesional_id, inicio, fin, excepto=0):
    choque = db.consultar_uno(f"SELECT inicio, fin, paciente_id FROM citas WHERE profesional_id=? AND inicio < ? AND fin > ? "
                              f"AND id <> ? AND estado IN {OCUPAN} ORDER BY inicio", (profesional_id, fin, inicio, excepto))
    if choque:
        quien = pacientes.nombres([choque["paciente_id"]]).get(choque["paciente_id"], "otro paciente")
        raise Superpuesta(f"Ese horario se superpone con la cita de {quien} ({choque['inicio'][11:]} a {choque['fin'][11:]})")


def crear(paciente_id, profesional_id, dia, hora, minutos, motivo="", nota="", recordar=24, uid=None):
    inicio, fin = _momento(dia, hora, minutos)
    prof = usuarios.profesional(profesional_id)
    if recordar not in RECORDAR:
        raise ValueError("Recordatorio no válido")
    with db.lote():
        if not db.valor("SELECT COUNT(*) FROM pacientes WHERE id=?", (paciente_id,)):
            raise ValueError("Elegí el paciente")
        _verificar_libre(prof["id"], inicio, fin)
        cid = db.insertar("citas", uuid=uid or str(uuid.uuid4()), paciente_id=paciente_id, profesional_id=prof["id"],
                          inicio=inicio, fin=fin, recordar_horas=recordar, creado=ahora(), actualizado=ahora(),
                          datos=cifrado.cifrar({"motivo": motivo[:500], "nota": nota[:2000]}, "citas"))
        auditar("cita creada", paciente_id, f"{fecha_corta(inicio)} {inicio[11:]}")
    return cid


def modificar(cid, profesional_id, dia, hora, minutos, motivo, nota, recordar, estado):
    inicio, fin = _momento(dia, hora, minutos)
    if estado not in ESTADOS or recordar not in RECORDAR:
        raise ValueError("Estado no válido")
    with db.lote():
        c = db.consultar_uno("SELECT * FROM citas WHERE id=?", (cid,))
        if int(profesional_id or 0) != c["profesional_id"]:
            usuarios.profesional(profesional_id)
        if estado in OCUPAN:
            _verificar_libre(int(profesional_id), inicio, fin, cid)
        movida = inicio != c["inicio"]
        db.ejecutar("UPDATE citas SET profesional_id=?, inicio=?, fin=?, estado=?, recordar_horas=?, recordado=?, datos=?, "
                    "actualizado=? WHERE id=?",
                    (profesional_id, inicio, fin, estado, recordar, None if movida else c["recordado"],
                     cifrado.cifrar({"motivo": motivo[:500], "nota": nota[:2000]}, "citas"), ahora(), cid))
        auditar("cita editada", c["paciente_id"], {"horario": [c["inicio"], inicio], "estado": [c["estado"], estado]})


def cambiar_estado(cid, estado):
    if estado not in ESTADOS:
        raise ValueError("Estado no válido")
    with db.lote():
        c = db.consultar_uno("SELECT * FROM citas WHERE id=?", (cid,))
        if not c:
            raise ValueError("Esa cita ya no existe")
        if estado in OCUPAN and c["estado"] not in OCUPAN:
            _verificar_libre(c["profesional_id"], c["inicio"], c["fin"], cid)
        if estado != c["estado"]:
            db.ejecutar("UPDATE citas SET estado=?, actualizado=? WHERE id=?", (estado, ahora(), cid))
            auditar("estado de cita", c["paciente_id"], f"{fecha_corta(c['inicio'])} {c['inicio'][11:]}: {c['estado']} → {estado}")
    return c


def por_recordar():
    """Citas futuras cuyo aviso ya corresponde enviar y todavía no se envió."""
    ahora_ = datetime.now()
    filas = db.consultar(SELECT + "WHERE c.estado IN ('agendada','confirmada') AND c.recordar_horas > 0 AND c.recordado IS NULL "
                         "AND c.inicio > ? ORDER BY c.inicio", (f"{ahora_:%Y-%m-%d %H:%M}",))
    def corresponde(f):
        inicio = datetime.fromisoformat(f["inicio"])
        # "1 día antes" se muestra durante todo el día anterior, no recién a la hora exacta
        aviso = inicio - timedelta(hours=f["recordar_horas"])
        return ahora_ >= (aviso.replace(hour=0, minute=0) if f["recordar_horas"] >= 24 else aviso)
    return _abrir([f for f in filas if corresponde(f)])


# ---------------------------------------------------------------- pantallas

def _ir(dia, vista="dia"):
    return redirect(url_for("agenda.ver", vista=vista, dia=dia))


def _propia():
    return g.usuario["id"] if g.usuario["atiende"] and g.usuario["rol"] == "odontologo" else 0


@bp.get("/agenda")
@requiere("agenda")
def ver():
    vista = request.args.get("vista", "dia")
    try:
        d = date.fromisoformat(leer_fecha(request.args.get("dia"), hoy()))
    except ValueError:
        d = date.today()
    # Un médico ve primero su propia agenda; con «Todos» ve la de los demás
    prof = request.args.get("prof", _propia(), int)
    profs = usuarios.con_agenda(usuarios.profesionales())
    horarios = [p["horario"] for p in profs if not prof or p["id"] == prof] or [horario()]
    extra = {}
    if vista == "mes":
        primero = d.replace(day=1)
        siguiente = (primero + timedelta(days=32)).replace(day=1)
        desde = primero - timedelta(days=primero.weekday())
        fin_mes = siguiente - timedelta(days=1)
        hasta = fin_mes + timedelta(days=6 - fin_mes.weekday())
        anterior, titulo = (primero - timedelta(days=1)).replace(day=1), f"{MESES[d.month - 1]} de {d.year}"
        extra["mes"] = d.month
    elif vista == "semana":
        desde = d - timedelta(days=d.weekday())
        hasta = desde + timedelta(days=6)
        anterior, siguiente = d - timedelta(days=7), d + timedelta(days=7)
        titulo = f"{desde.day} de {MESES[desde.month - 1]} al {hasta.day} de {MESES[hasta.month - 1]}"
    else:
        vista, desde, hasta = "dia", d, d
        anterior, siguiente = d - timedelta(days=1), d + timedelta(days=1)
        titulo = f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]}"
    citas = citas_entre(desde.isoformat(), hasta.isoformat(), prof)
    if vista == "dia":
        extra.update(_columnas(d.isoformat(), citas, [p for p in profs if not prof or p["id"] == prof]))
    else:
        por_dia = {}
        for c in citas:
            por_dia.setdefault(c["dia"], []).append(c)
        n = (hasta - desde).days + 1
        extra["dias"] = [{"iso": x.isoformat(), "num": x.day, "nombre": DIAS[x.weekday()], "mes": x.month,
                          "atiende": any(h[x.weekday()] for h in horarios), "citas": por_dia.get(x.isoformat(), [])}
                         for x in (desde + timedelta(days=i) for i in range(n))]
    return render_template("agenda.html", vista=vista, dia=d.isoformat(), titulo=titulo, anterior=anterior.isoformat(),
                           siguiente=siguiente.isoformat(), citas=citas, profs=profs, prof=prof,
                           recordatorios=len(por_recordar()), DIAS=DIAS, **extra)


def _minuto(h):
    return int(h[:2]) * 60 + int(h[3:5])


def _columnas(dia, citas, profs):
    """Posiciones para la grilla del día: una columna por profesional, 1 minuto = 1.2 px."""
    semana = date.fromisoformat(dia).weekday()
    columnas = [{"id": p["id"], "nombre": p["nombre"], "color": p["color"], "tramos": p["horario"][semana]} for p in profs]
    columnas += [{"id": i, "nombre": n, "color": c, "tramos": []} for i, (n, c) in
                 {c["profesional_id"]: (c["profesional"], c["color"]) for c in citas}.items() if i not in {p["id"] for p in profs}]
    tramos = [t for col in columnas for t in col["tramos"]]
    inicios = [_minuto(t[:5]) for t in tramos] + [_minuto(c["hora"]) for c in citas]
    fines = [_minuto(t[6:]) for t in tramos] + [_minuto(c["hasta"]) for c in citas]
    desde = (min(inicios) // 60 if inicios else 8) * 60
    hasta = (-(-max(fines) // 60) if fines else 18) * 60
    escala = 1.2
    for col in columnas:
        propias = [c for c in citas if c["profesional_id"] == col["id"]]
        for c in propias:
            c["top"], c["alto"] = (_minuto(c["hora"]) - desde) * escala, max(c["minutos"] * escala, 24)
            c["libera"] = c["estado"] not in OCUPAN
        col["citas"] = propias
        col["abiertos"] = [{"top": (_minuto(t[:5]) - desde) * escala, "alto": (_minuto(t[6:]) - _minuto(t[:5])) * escala}
                           for t in col["tramos"]]
    return {"columnas": columnas, "alto": (hasta - desde) * escala,
            "horas": [{"t": f"{m // 60:02d}:00", "top": (m - desde) * escala} for m in range(desde, hasta, 60)],
            "ahora": (datetime.now().hour * 60 + datetime.now().minute - desde) * escala
            if dia == hoy() and desde <= datetime.now().hour * 60 + datetime.now().minute <= hasta else None}


def _del_formulario():
    f = request.form
    return dict(profesional_id=f.get("profesional", 0, int), dia=f.get("dia"), hora=f.get("hora"), minutos=f.get("minutos"),
                motivo=texto("motivo", largo=500), nota=texto("nota", largo=2000), recordar=f.get("recordar", 24, int))


@bp.route("/agenda/nueva", methods=["GET", "POST"])
@requiere("agenda")
def nueva():
    pid = request.values.get("paciente", 0, int)
    p = pacientes.obtener(pid) if pid else None
    if request.method == "POST":
        try:
            if not p:
                raise ValueError("Elegí el paciente")
            crear(pid, **_del_formulario())
            flash(f"Cita agendada para el {fecha_corta(request.form['dia'])} a las {request.form['hora']}.", "ok")
            return _ir(request.form["dia"])
        except ValueError as e:
            flash(str(e), "error")
        f = request.form
    else:
        profs = usuarios.profesionales()
        propio = p["tratante_id"] if p and p["tratante_id"] in {x["id"] for x in profs} else (
            g.usuario["id"] if g.usuario["atiende"] else (profs[0]["id"] if len(profs) == 1 else 0))
        f = {"dia": request.args.get("dia") or hoy(), "hora": request.args.get("hora", ""), "minutos": "30", "recordar": "24",
             "profesional": request.args.get("prof") or propio, "motivo": request.args.get("motivo", "")}
    return render_template("cita_form.html", c=None, p=p, f=f, profs=usuarios.profesionales(), DURACIONES=DURACIONES,
                           RECORDAR=RECORDAR)


@bp.route("/agenda/<int:cid>", methods=["GET", "POST"])
@requiere("agenda")
def editar(cid):
    c = obtener(cid) or abort(404)
    f = {"dia": c["dia"], "hora": c["hora"], "minutos": c["minutos"], "recordar": c["recordar_horas"], "nota": c["nota"],
         "profesional": c["profesional_id"], "motivo": c["motivo"], "estado": c["estado"]}
    if request.method == "POST":
        try:
            modificar(cid, estado=request.form.get("estado"), **_del_formulario())
            flash("Cita guardada.", "ok")
            return _ir(request.form["dia"])
        except ValueError as e:
            flash(str(e), "error")
        f = request.form
    profs = usuarios.profesionales()
    if c["profesional_id"] not in {x["id"] for x in profs}:
        profs.append({"id": c["profesional_id"], "nombre": c["profesional"]})
    return render_template("cita_form.html", c=c, p=pacientes.obtener(c["paciente_id"]), f=f, profs=profs,
                           DURACIONES=sorted({*DURACIONES, c["minutos"]}), RECORDAR=RECORDAR)


@bp.post("/agenda/<int:cid>/estado")
@requiere("agenda")
def estado(cid):
    try:
        cambiar_estado(cid, request.form.get("estado"))
    except ValueError as e:
        flash(str(e), "error")
    volver = request.form.get("volver", "")
    return redirect(volver if volver.startswith("/") and not volver.startswith(("//", "/\\")) else url_for("inicio"))


@bp.get("/api/agenda/libres")
@requiere("agenda")
def api_libres():
    try:
        dia = leer_fecha(request.args.get("dia"))
        minutos = max(5, min(600, request.args.get("minutos", 30, int)))
        return {"horas": libres(request.args.get("prof", 0, int), dia, minutos, request.args.get("excepto", 0, int)),
                "atiende": bool(horario(request.args.get("prof", 0, int))[date.fromisoformat(dia).weekday()])}
    except ValueError as e:
        return {"mensaje": str(e)}, 400


@bp.get("/agenda/recordatorios")
@requiere("agenda")
def recordatorios():
    citas = por_recordar()
    consultorio = db.obtener_config("consultorio", "Consultorio Odontológico Ramírez")
    for c in citas:
        d = date.fromisoformat(c["dia"])
        cuando = "hoy" if c["dia"] == hoy() else ("mañana" if d == date.today() + timedelta(days=1)
                                                  else f"el {DIAS[d.weekday()]} {d.day}/{d.month}")
        nombre = c["paciente"].split(" ")[0]
        c["wa"] = telefono_wa(c["telefono"])
        c["mensaje"] = (f"Hola {nombre}, te recordamos tu cita con {c['profesional']} en {consultorio} {cuando} a las {c['hora']}. "
                        "¿Nos confirmás si venís? ¡Gracias!")
    return render_template("recordatorios.html", citas=citas)


@bp.post("/agenda/<int:cid>/recordado")
@requiere("agenda")
def recordado(cid):
    c = db.consultar_uno("SELECT * FROM citas WHERE id=?", (cid,)) or abort(404)
    db.ejecutar("UPDATE citas SET recordado=? WHERE id=?", (ahora(), cid))
    auditar("recordatorio enviado", c["paciente_id"])
    return redirect(url_for("agenda.recordatorios"))
