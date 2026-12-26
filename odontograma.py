"""Odontograma: numeración FDI, dentición permanente y temporal, cinco superficies e historial.

Cada registro es un evento con fecha; el estado de la boca en cualquier día se obtiene aplicando
los eventos hasta esa fecha. Nada se borra: quitar algo es otro evento.
"""
import uuid

from flask import Blueprint, g, render_template, request, url_for

import cifrado
import db
from comun import ahora, auditar, edad, hoy, leer_fecha, requiere
from pacientes import exigir

bp = Blueprint("odontograma", __name__)

PERMANENTES = [[18, 17, 16, 15, 14, 13, 12, 11, 21, 22, 23, 24, 25, 26, 27, 28],
               [48, 47, 46, 45, 44, 43, 42, 41, 31, 32, 33, 34, 35, 36, 37, 38]]
TEMPORALES = [[55, 54, 53, 52, 51, 61, 62, 63, 64, 65], [85, 84, 83, 82, 81, 71, 72, 73, 74, 75]]
PIEZAS = {p for arcada in PERMANENTES + TEMPORALES for p in arcada}
SUPERFICIES = {"V": "Vestibular", "L": "Lingual / palatino", "M": "Mesial", "D": "Distal", "O": "Oclusal / incisal"}

# (nombre, dónde va, abreviatura)
CONDICIONES = {
    "caries": ("Caries", "superficie", "Ca"),
    "restauracion": ("Restauración", "superficie", "Re"),
    "sellador": ("Sellador", "superficie", "Se"),
    "fractura": ("Fractura", "superficie", "Fr"),
    "corona": ("Corona", "pieza", "Co"),
    "endodoncia": ("Endodoncia", "pieza", "En"),
    "extraccion": ("Extracción", "pieza", "Ex"),
    "ausente": ("Ausente", "pieza", "Au"),
    "implante": ("Implante", "pieza", "Im"),
    "protesis": ("Prótesis", "pieza", "Pr"),
    "movilidad": ("Movilidad", "pieza", "Mo"),
    "otro": ("Otro tratamiento", "pieza", "Ot"),
}
ESTADOS = {"pendiente": "A tratar", "realizado": "Realizado / existente"}


def cuadrante(pieza):
    return pieza // 10


def nombre_superficie(pieza, s):
    if s == "O":
        return "Incisal" if pieza % 10 <= 3 else "Oclusal"
    if s == "L":
        return "Palatina" if cuadrante(pieza) in (1, 2, 5, 6) else "Lingual"
    return SUPERFICIES.get(s, "")


def eventos(pid, hasta=None):
    filas = db.consultar("SELECT o.*, u.nombre AS profesional FROM odontograma o JOIN usuarios u ON u.id=o.usuario_id "
                         "WHERE paciente_id = ? AND fecha <= ? ORDER BY fecha, o.id", (pid, hasta or "9999"))
    for f in filas:
        f["nota"] = cifrado.descifrar(f["nota"], "odontograma") or ""
    return filas


def estado(evs):
    """{pieza: {"sup": {"O": {condicion, estado}}, "pieza": {condicion: estado}}}"""
    boca = {}
    for e in evs:
        p = boca.setdefault(e["pieza"], {"sup": {}, "pieza": {}})
        if e["condicion"] == "sano":
            if e["superficie"]:
                p["sup"].pop(e["superficie"], None)
            else:
                p["sup"], p["pieza"] = {}, {}
        elif e["accion"] == "quitar":
            if e["superficie"]:
                if p["sup"].get(e["superficie"], {}).get("condicion") == e["condicion"]:
                    p["sup"].pop(e["superficie"])
            else:
                p["pieza"].pop(e["condicion"], None)
        elif e["superficie"]:
            p["sup"][e["superficie"]] = {"condicion": e["condicion"], "estado": e["estado"]}
        else:
            if e["condicion"] == "extraccion" and e["estado"] == "realizado":
                p["sup"], p["pieza"] = {}, {"ausente": "realizado"}   # pieza extraída = ausente
                continue
            if e["condicion"] in ("implante", "protesis"):
                p["pieza"].pop("ausente", None)
            p["pieza"][e["condicion"]] = e["estado"]
    return {k: v for k, v in boca.items() if v["sup"] or v["pieza"]}


def registrar(pid, pieza, condicion, superficies=(), estado_="realizado", accion="poner", nota="", fecha=None):
    try:
        pieza = int(pieza)
    except (TypeError, ValueError):
        raise ValueError("Pieza dental no válida")
    if pieza not in PIEZAS:
        raise ValueError("Esa pieza no existe en la numeración FDI")
    fecha = leer_fecha(fecha, hoy())
    if fecha > hoy():
        raise ValueError("La fecha no puede ser futura")
    if accion not in ("poner", "quitar") or estado_ not in ESTADOS:
        raise ValueError("Registro no válido")
    superficies = list(dict.fromkeys(superficies or []))
    if any(s not in SUPERFICIES for s in superficies):
        raise ValueError("Superficie no válida")
    if condicion == "sano":
        superficies = superficies or [""]
    elif condicion not in CONDICIONES:
        raise ValueError("Elegí qué registrar")
    elif CONDICIONES[condicion][1] == "superficie":
        if not superficies:
            raise ValueError("Tocá al menos una superficie del diente")
    else:
        superficies = [""]
    grupo, nota = str(uuid.uuid4()), str(nota or "").strip()[:500]
    with db.lote():
        for s in superficies:
            db.insertar("odontograma", paciente_id=pid, usuario_id=g.usuario["id"], fecha=fecha, creado=ahora(),
                        pieza=pieza, superficie=s, condicion=condicion, estado=estado_, accion=accion, grupo=grupo,
                        nota=cifrado.cifrar(nota, "odontograma") if nota else None)
        auditar("odontograma modificado", pid, f"pieza {pieza}: {accion} {condicion} {''.join(superficies)}")
    return grupo


def historial(evs):
    """Agrupa las superficies registradas juntas y arma el texto para mostrar. Lo más nuevo primero."""
    grupos = {}
    for e in evs:
        grupos.setdefault(e["grupo"], {**e, "superficies": []})["superficies"].append(e["superficie"])
    salida = []
    for h in grupos.values():
        sup = ", ".join(nombre_superficie(h["pieza"], s).lower() for s in h["superficies"] if s)
        if h["condicion"] == "sano":
            que = "Sin hallazgos (se limpió el registro)"
        else:
            que = CONDICIONES[h["condicion"]][0] + (" (quitado)" if h["accion"] == "quitar" else "")
        salida.append({"id": h["id"], "fecha": h["fecha"], "pieza": h["pieza"], "que": que, "superficies": sup,
                       "estado": "" if h["condicion"] == "sano" or h["accion"] == "quitar" else ESTADOS[h["estado"]],
                       "clase": h["estado"], "nota": h["nota"], "profesional": h["profesional"]})
    return salida[::-1]


def _vista(pid, hasta=None):
    todos = eventos(pid)
    evs = [e for e in todos if not hasta or e["fecha"] <= hasta]
    return {"estado": estado(evs), "historial": historial(evs), "fechas": sorted({e["fecha"] for e in todos}, reverse=True)}


@bp.get("/pacientes/<int:pid>/odontograma")
@requiere("clinica")
def ver(pid):
    p = exigir(pid)
    auditar("odontograma visto", pid)
    a = edad(p["nacimiento"])
    vista = _vista(pid)
    con_temporales = any(k >= 50 for k in vista["estado"])
    denticion = "mixta" if con_temporales or (a is not None and 6 <= a <= 12) else ("temporal" if a is not None and a < 6
                                                                                   else "permanente")
    return render_template("odontograma.html", p=p, seccion="odontograma", datos={
        "url": url_for("odontograma.api", pid=pid), "vista": vista, "denticion": denticion,
        "permanentes": PERMANENTES, "temporales": TEMPORALES, "condiciones": CONDICIONES, "estados": ESTADOS, "hoy": hoy()})


@bp.route("/api/pacientes/<int:pid>/odontograma", methods=["GET", "POST"])
@requiere("clinica")
def api(pid):
    exigir(pid)
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        try:
            registrar(pid, d.get("pieza"), d.get("condicion"), d.get("superficies"), d.get("estado", "realizado"),
                      d.get("accion", "poner"), d.get("nota"), d.get("fecha"))
        except ValueError as e:
            return {"mensaje": str(e)}, 400
        return _vista(pid)
    try:
        return _vista(pid, leer_fecha(request.args.get("hasta"), "9999-12-31") if request.args.get("hasta") else None)
    except ValueError as e:
        return {"mensaje": str(e)}, 400
