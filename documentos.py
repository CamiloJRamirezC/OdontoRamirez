"""Recetas, certificados y consentimientos: se guardan cifrados y se imprimen en PDF A4."""
import io
from datetime import date, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for

import caja
import cifrado
import db
import odontograma
import pacientes
import pdfs
import usuarios
from comun import METODOS, ahora, auditar, edad, fecha_larga, hoy, leer_fecha, puede, requiere, texto

bp = Blueprint("documentos", __name__)

TIPOS = {"receta": "Receta", "atencion": "Certificado de atención", "reposo": "Certificado de reposo",
         "consentimiento": "Consentimiento informado"}

_COMUN = ("Declaro que el profesional me explicó en forma clara mi diagnóstico, en qué consiste el procedimiento, sus beneficios, "
          "las alternativas de tratamiento y las consecuencias de no realizarlo. Informé con veracidad mis enfermedades, alergias, "
          "medicamentos y, si corresponde, embarazo.\n\n{riesgos}\n\nPude hacer preguntas y fueron respondidas. Sé que puedo retirar "
          "este consentimiento en cualquier momento antes del procedimiento.")
CONSENTIMIENTOS = {
    "general": ("Tratamiento odontológico general", _COMUN.format(riesgos=(
        "Riesgos informados: molestias, sensibilidad o inflamación después de la atención; necesidad de ajustar o repetir "
        "restauraciones; reacciones a los materiales o a la anestesia local."))),
    "anestesia": ("Anestesia local", _COMUN.format(riesgos=(
        "Riesgos informados: adormecimiento prolongado, hematoma, dolor en la zona de aplicación, palpitaciones, lesiones por "
        "morderse la zona dormida y, con muy poca frecuencia, reacciones alérgicas o alteración de la sensibilidad."))),
    "extraccion": ("Extracción dental", _COMUN.format(riesgos=(
        "Riesgos informados: dolor, inflamación, sangrado, hematoma, infección, alveolitis, fractura de la raíz o del hueso, lesión de "
        "piezas vecinas, comunicación con el seno maxilar en piezas superiores y alteración temporal o permanente de la sensibilidad "
        "del labio, la lengua o el mentón en piezas inferiores."))),
    "endodoncia": ("Tratamiento de conducto (endodoncia)", _COMUN.format(riesgos=(
        "Riesgos informados: dolor o inflamación posterior, fractura de instrumentos dentro del conducto, perforación, fractura de la "
        "pieza, persistencia de la infección y posible necesidad de repetir el tratamiento, realizar cirugía o extraer la pieza. La pieza "
        "tratada necesita una restauración definitiva."))),
}


def _con_edad(p):
    return {"nombre": p["completo"], "cedula": p["cedula"], "nacimiento": p["nacimiento"], "edad": edad(p["nacimiento"]),
            "responsable": p["responsable"]}


def _consultorio():
    from app import datos_consultorio
    return dict(datos_consultorio())


def _contenido(tipo, fecha):
    f = request.form
    if tipo == "receta":
        filas = [{"medicamento": m.strip()[:200], "indicacion": i.strip()[:500]}
                 for m, i in zip(f.getlist("medicamento"), f.getlist("indicacion")) if m.strip() or i.strip()]
        if not filas:
            raise ValueError("Cargá al menos un medicamento")
        if any(not x["medicamento"] or not x["indicacion"] for x in filas):
            raise ValueError("Cada medicamento necesita su indicación (dosis, cada cuánto y por cuántos días)")
        return {"medicamentos": filas, "indicaciones": texto("indicaciones", largo=2000)}
    if tipo == "atencion":
        return {"hora": texto("hora", largo=5), "hora_fin": texto("hora_fin", largo=5),
                "motivo": texto("motivo", largo=500), "destino": texto("destino", largo=200)}
    if tipo == "reposo":
        dias = f.get("dias", 0, int)
        if not 1 <= dias <= 90:
            raise ValueError("Los días de reposo van de 1 a 90")
        desde = leer_fecha(f.get("desde"), fecha)
        return {"dias": dias, "desde": desde, "hasta": (date.fromisoformat(desde) + timedelta(days=dias - 1)).isoformat(),
                "motivo": texto("motivo", largo=500), "destino": texto("destino", largo=200)}
    return {"procedimiento": texto("procedimiento", True, "Procedimiento", 200), "pieza": texto("pieza", largo=60),
            "texto": texto("texto", True, "Texto", 8000), "firmante": texto("firmante", largo=200)}


@bp.get("/pacientes/<int:pid>/documentos")
@requiere("documentos")
def lista(pid):
    p = pacientes.exigir(pid)
    return render_template("documentos.html", p=p, TIPOS=TIPOS, seccion="documentos", docs=db.consultar(
        "SELECT d.id, d.tipo, d.fecha, d.creado, d.anulado, u.nombre AS profesional FROM documentos d "
        "JOIN usuarios u ON u.id=d.profesional_id WHERE paciente_id=? ORDER BY d.id DESC", (pid,)))


@bp.route("/pacientes/<int:pid>/documentos/<tipo>", methods=["GET", "POST"])
@requiere("documentos")
def nuevo(pid, tipo):
    p = pacientes.exigir(pid)
    if tipo not in TIPOS:
        abort(404)
    if request.method == "POST":
        try:
            fecha = leer_fecha(request.form.get("fecha"), hoy())
            prof = usuarios.profesional(request.form.get("profesional"))
            if not prof["registro"]:
                raise ValueError(f"Falta el número de registro profesional de {prof['nombre']}. Se carga en Usuarios.")
            # Se guarda una foto de los datos: al reimprimir sale idéntico aunque después cambie la ficha
            datos = {**_contenido(tipo, fecha), "paciente": _con_edad(p), "consultorio": _consultorio(),
                     "profesional": {k: prof[k] for k in ("nombre", "registro", "especialidad")}}
            with db.lote():
                did = db.insertar("documentos", paciente_id=pid, profesional_id=prof["id"], tipo=tipo, fecha=fecha, creado=ahora(),
                                  datos=cifrado.cifrar(datos, "documentos"))
                auditar("documento creado", pid, f"{TIPOS[tipo]} N.º {did}")
            flash(f"{TIPOS[tipo]} N.º {did} lista para imprimir." if tipo == "receta" else f"{TIPOS[tipo]} N.º {did} listo para imprimir.", "ok")
            return redirect(url_for("documentos.lista", pid=pid, nuevo=did))
        except ValueError as e:
            flash(str(e), "error")
    modelo = request.values.get("modelo", "general")
    titulo, cuerpo = CONSENTIMIENTOS.get(modelo, CONSENTIMIENTOS["general"])
    return render_template("documento_form.html", p=p, tipo=tipo, nombre=TIPOS[tipo], f=request.form, profs=usuarios.profesionales(),
                           modelos=CONSENTIMIENTOS, modelo=modelo, titulo=titulo, cuerpo=cuerpo, menor=(edad(p["nacimiento"]) or 99) < 18)


@bp.post("/documentos/<int:did>/anular")
@requiere("documentos")
def anular(did):
    d = db.consultar_uno("SELECT * FROM documentos WHERE id=?", (did,)) or abort(404)
    db.ejecutar("UPDATE documentos SET anulado=1 WHERE id=?", (did,))
    auditar("documento anulado", d["paciente_id"], f"{TIPOS[d['tipo']]} N.º {did}")
    flash("Documento anulado. Si se imprime, sale con la marca ANULADO.", "ok")
    return redirect(url_for("documentos.lista", pid=d["paciente_id"]))


# ---------------------------------------------------------------- PDF

def _enviar(contenido, nombre):
    # Se abre en el visor del navegador (para imprimir); con ?bajar=1 se descarga
    return send_file(io.BytesIO(contenido), mimetype="application/pdf", download_name=nombre,
                     as_attachment=bool(request.args.get("bajar")))


@bp.get("/documentos/<int:did>.pdf")
@requiere("documentos")
def pdf(did):
    d = db.consultar_uno("SELECT * FROM documentos WHERE id=?", (did,)) or abort(404)
    auditar("documento impreso", d["paciente_id"], f"{TIPOS[d['tipo']]} N.º {did}")
    return _enviar(pdfs.documento(d["tipo"], did, d["fecha"], cifrado.descifrar(d["datos"], "documentos"), bool(d["anulado"])),
                   f"{d['tipo']}-{did}.pdf")


@bp.get("/presupuestos/<int:prid>.pdf")
@requiere("presupuestos")
def presupuesto_pdf(prid):
    pre = caja.presupuesto(prid) or abort(404)
    p = pacientes.exigir(pre["paciente_id"])
    prof = db.consultar_uno("SELECT * FROM usuarios WHERE id=?", (pre["profesional_id"],))
    auditar("presupuesto impreso", p["id"], f"N.º {prid}")
    return _enviar(pdfs.presupuesto(pre, _con_edad(p), _consultorio(), prof), f"presupuesto-{prid}.pdf")


@bp.get("/pagos/<int:xid>.pdf")
@requiere("presupuestos", "caja")
def recibo_pdf(xid):
    x = db.consultar_uno("SELECT x.*, u.nombre AS cobrador FROM pagos x JOIN usuarios u ON u.id=x.usuario_id WHERE x.id=?", (xid,)) or abort(404)
    p = pacientes.exigir(x["paciente_id"])
    pre = caja.presupuesto(x["presupuesto_id"]) if x["presupuesto_id"] else None
    # saldo que quedaba después de ESTE pago, para que el recibo no cambie al reimprimirlo
    saldo = pre["total"] - db.valor("SELECT SUM(monto) FROM pagos WHERE presupuesto_id=? AND id<=? AND anulado IS NULL",
                                    (pre["id"], xid)) if pre else None
    auditar("recibo impreso", p["id"], f"N.º {xid}")
    return _enviar(pdfs.recibo(x, METODOS[x["metodo"]], pre, saldo, _con_edad(p), _consultorio()), f"recibo-{xid}.pdf")


@bp.get("/pacientes/<int:pid>/odontograma.pdf")
@requiere("clinica")
def odontograma_pdf(pid):
    p = pacientes.exigir(pid)
    try:
        hasta = leer_fecha(request.args.get("hasta"), hoy())
    except ValueError:
        hasta = hoy()
    evs = odontograma.eventos(pid, hasta)
    auditar("odontograma impreso", pid)
    return _enviar(pdfs.odontograma(odontograma.estado(evs), odontograma.historial(evs), hasta, _con_edad(p), _consultorio()),
                   f"odontograma-{pid}.pdf")


@bp.post("/pacientes/<int:pid>/ficha.pdf")
@requiere("clinica")
def ficha_pdf(pid):
    """Copia completa de la historia clínica, protegida con contraseña (AES-256)."""
    p = pacientes.exigir(pid)
    clave = request.form.get("clave", "")
    if len(clave) < 8:
        flash("Poné una contraseña de al menos 8 caracteres para proteger el archivo.", "error")
        return redirect(url_for("pacientes.ficha", pid=pid))
    evs = odontograma.eventos(pid)
    contenido = pdfs.ficha(p, pacientes.consultas_de(pid), odontograma.estado(evs), odontograma.historial(evs), _consultorio(), clave)
    auditar("ficha exportada", pid)
    return send_file(io.BytesIO(contenido), mimetype="application/pdf", as_attachment=True, download_name=f"historia-clinica-{pid}.pdf")
