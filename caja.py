"""Caja: tratamientos y precios, presupuestos, pagos, saldos, gastos, cierre diario e informes.

Todo en guaraníes enteros. La deuda de un paciente es lo aceptado menos lo pagado.
Los pagos y gastos no se borran: se anulan con un motivo.
"""
import csv
import io
from datetime import date, timedelta

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

import cifrado
import db
import pacientes
import usuarios
from comun import (MESES, METODOS, ahora, auditar, fecha_corta, guaranies, hoy, leer_fecha, opcion, puede, requiere, texto)

bp = Blueprint("caja", __name__)

ESTADOS = {"pendiente": "Pendiente", "aceptado": "Aceptado", "rechazado": "Rechazado"}
CATEGORIAS = {"gasto": ["Insumos odontológicos", "Laboratorio", "Alquiler", "Servicios (luz, agua, internet)", "Sueldos",
                        "Impuestos", "Mantenimiento", "Otros gastos"],
              "ingreso": ["Otros ingresos"], "retiro": ["Retiro / depósito al banco"]}
TIPOS = {"gasto": "Gasto", "ingreso": "Otro ingreso", "retiro": "Retiro de efectivo"}
CATALOGO = ["Consulta", "Limpieza y profilaxis", "Aplicación de flúor", "Sellador", "Restauración simple", "Restauración compuesta",
            "Endodoncia unirradicular", "Endodoncia multirradicular", "Extracción simple", "Extracción quirúrgica", "Corona",
            "Prótesis removible", "Blanqueamiento", "Radiografía periapical", "Urgencia"]

TOTAL = ("(SELECT COALESCE(SUM(cantidad * precio), 0) FROM presupuesto_items i WHERE i.presupuesto_id = p.id) - p.descuento")
PAGADO = "(SELECT COALESCE(SUM(monto), 0) FROM pagos x WHERE x.presupuesto_id = p.id AND x.anulado IS NULL)"


def cargar_catalogo():
    for nombre in CATALOGO:
        db.ejecutar("INSERT OR IGNORE INTO tratamientos (nombre, precio) VALUES (?, 0)", (nombre,))


# ---------------------------------------------------------------- saldos

def presupuestos_de(pid):
    return db.consultar(f"SELECT p.*, u.nombre AS profesional, {TOTAL} AS total, {PAGADO} AS pagado FROM presupuestos p "
                        "JOIN usuarios u ON u.id = p.profesional_id WHERE p.paciente_id = ? ORDER BY p.fecha DESC, p.id DESC", (pid,))


def cuenta(pid):
    pres = presupuestos_de(pid)
    pagos = db.consultar("SELECT x.*, u.nombre AS cobrador FROM pagos x JOIN usuarios u ON u.id = x.usuario_id "
                         "WHERE paciente_id = ? ORDER BY fecha DESC, x.id DESC", (pid,))
    aceptado = sum(p["total"] for p in pres if p["estado"] == "aceptado")
    pagado = sum(x["monto"] for x in pagos if not x["anulado"])
    return {"presupuestos": pres, "pagos": pagos, "aceptado": aceptado, "pagado": pagado, "saldo": aceptado - pagado}


def saldos():
    """{paciente_id: saldo} de todos los que tienen algo cargado."""
    s = {}
    for f in db.consultar(f"SELECT p.paciente_id AS pid, SUM({TOTAL}) AS t FROM presupuestos p WHERE estado='aceptado' GROUP BY 1"):
        s[f["pid"]] = f["t"]
    for f in db.consultar("SELECT paciente_id AS pid, SUM(monto) AS t FROM pagos WHERE anulado IS NULL GROUP BY 1"):
        s[f["pid"]] = s.get(f["pid"], 0) - f["t"]
    return s


def deuda_total():
    return sum(v for v in saldos().values() if v > 0)


def presupuesto(prid):
    p = db.consultar_uno(f"SELECT p.*, u.nombre AS profesional, {TOTAL} AS total, {PAGADO} AS pagado FROM presupuestos p "
                         "JOIN usuarios u ON u.id = p.profesional_id WHERE p.id = ?", (prid,))
    if p:
        p["items"] = db.consultar("SELECT * FROM presupuesto_items WHERE presupuesto_id = ? ORDER BY id", (prid,))
        p["subtotal"] = p["total"] + p["descuento"]
        p["saldo"] = p["total"] - p["pagado"]
        p["notas"] = cifrado.descifrar(p["notas"], "presupuestos") or ""
        p["vence"] = (date.fromisoformat(p["fecha"]) + timedelta(days=p["validez_dias"])).isoformat()
    return p


# ---------------------------------------------------------------- caja del día

def _dia_abierto(dia):
    if db.valor("SELECT COUNT(*) FROM cierres WHERE fecha = ?", (dia,)):
        raise ValueError(f"La caja del {fecha_corta(dia)} ya está cerrada. Un administrador puede reabrirla.")


def _fecha_caja(valor):
    dia = leer_fecha(valor, hoy())
    if dia > hoy():
        raise ValueError("La fecha no puede ser futura")
    _dia_abierto(dia)
    return dia


def resumen_dia(dia):
    pagos = db.consultar(
        "SELECT x.*, u.nombre AS cobrador, d.nombre AS medico FROM pagos x JOIN usuarios u ON u.id = x.usuario_id "
        "LEFT JOIN presupuestos p ON p.id = x.presupuesto_id LEFT JOIN usuarios d ON d.id = p.profesional_id "
        "WHERE x.fecha = ? ORDER BY x.id", (dia,))
    movs = db.consultar("SELECT m.*, u.nombre AS cobrador FROM movimientos m JOIN usuarios u ON u.id=m.usuario_id WHERE fecha=? ORDER BY m.id", (dia,))
    ns = pacientes.nombres({p["paciente_id"] for p in pagos})
    for p in pagos:
        p["paciente"] = ns.get(p["paciente_id"], "")
    vp, vm = [p for p in pagos if not p["anulado"]], [m for m in movs if not m["anulado"]]
    entradas = vp + [m for m in vm if m["tipo"] == "ingreso"]
    salidas = [m for m in vm if m["tipo"] != "ingreso"]
    anterior = db.consultar_uno("SELECT contado FROM cierres WHERE fecha < ? ORDER BY fecha DESC LIMIT 1", (dia,))
    return {"pagos": pagos, "movimientos": movs, "ingresos": sum(e["monto"] for e in entradas),
            "gastos": sum(m["monto"] for m in vm if m["tipo"] == "gasto"),
            "metodos": {k: sum(e["monto"] for e in entradas if e["metodo"] == k) for k in METODOS
                        if any(e["metodo"] == k for e in entradas)},
            "efectivo": sum(e["monto"] for e in entradas if e["metodo"] == "efectivo")
            - sum(m["monto"] for m in salidas if m["metodo"] == "efectivo"),
            "inicial": anterior["contado"] if anterior else 0,
            "cierre": db.consultar_uno("SELECT c.*, u.nombre AS responsable FROM cierres c JOIN usuarios u ON u.id=c.usuario_id "
                                       "WHERE fecha = ?", (dia,))}


@bp.get("/caja")
@requiere("caja")
def ver():
    try:
        dia = leer_fecha(request.args.get("dia"), hoy())
    except ValueError:
        dia = hoy()
    d = date.fromisoformat(dia)
    return render_template("caja.html", dia=dia, r=resumen_dia(dia), TIPOS=TIPOS, CATEGORIAS=CATEGORIAS, f=request.args,
                           anterior=(d - timedelta(days=1)).isoformat(), siguiente=(d + timedelta(days=1)).isoformat())


@bp.post("/caja/movimiento")
@requiere("caja")
def movimiento():
    dia = request.form.get("fecha") or hoy()
    try:
        with db.lote():
            dia = _fecha_caja(dia)
            tipo = opcion(request.form.get("tipo"), TIPOS, "el tipo")
            monto = guaranies(request.form.get("monto"), minimo=1)
            metodo = "efectivo" if tipo == "retiro" else opcion(request.form.get("metodo"), METODOS, "el método de pago")
            categoria = texto("categoria", largo=80) if tipo == "gasto" else CATEGORIAS[tipo][0]
            if tipo == "gasto" and categoria not in CATEGORIAS["gasto"]:
                raise ValueError("Elegí la categoría del gasto")
            db.insertar("movimientos", usuario_id=g.usuario["id"], fecha=dia, creado=ahora(), tipo=tipo, categoria=categoria,
                        descripcion=texto("descripcion", True, "Descripción", 200), monto=monto, metodo=metodo)
            auditar(f"caja: {TIPOS[tipo].lower()}", detalle=f"{monto} Gs")
        flash(f"{TIPOS[tipo]} registrado.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("caja.ver", dia=dia))


def _anular(tabla, fid):
    fila = db.consultar_uno(f"SELECT * FROM {tabla} WHERE id = ?", (fid,)) or abort(404)
    motivo = texto("motivo", largo=200)
    try:
        if not motivo:
            raise ValueError("Escribí el motivo de la anulación")
        with db.lote():
            _dia_abierto(fila["fecha"])
            if not db.ejecutar(f"UPDATE {tabla} SET anulado=?, motivo_anulacion=? WHERE id=? AND anulado IS NULL",
                               (ahora(), motivo, fid)):
                raise ValueError("Ya estaba anulado")
            auditar("pago anulado" if tabla == "pagos" else "movimiento anulado", fila.get("paciente_id"),
                    f"N.º {fid}, {fila['monto']} Gs: {motivo}")
        flash("Anulado. Queda registrado, pero ya no suma.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return fila


@bp.post("/caja/movimiento/<int:mid>/anular")
@requiere("caja")
def anular_movimiento(mid):
    return redirect(url_for("caja.ver", dia=_anular("movimientos", mid)["fecha"]))


@bp.post("/caja/cerrar")
@requiere("caja")
def cerrar():
    dia = request.form.get("fecha") or hoy()
    try:
        with db.lote():
            dia = _fecha_caja(dia)
            inicial = guaranies(request.form.get("inicial"), "efectivo inicial")
            contado = guaranies(request.form.get("contado"), "efectivo contado")
            esperado = inicial + resumen_dia(dia)["efectivo"]
            db.insertar("cierres", fecha=dia, usuario_id=g.usuario["id"], creado=ahora(), inicial=inicial, esperado=esperado,
                        contado=contado, nota=texto("nota", largo=300))
            auditar("caja cerrada", detalle=f"{fecha_corta(dia)}: esperado {esperado}, contado {contado}")
        flash("Caja cerrada.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("caja.ver", dia=dia))


@bp.post("/caja/reabrir")
@requiere("admin")
def reabrir():
    dia = request.form.get("fecha", "")
    if db.ejecutar("DELETE FROM cierres WHERE fecha = ?", (dia,)):
        auditar("caja reabierta", detalle=fecha_corta(dia))
        flash("Caja reabierta. Acordate de volver a cerrarla.", "ok")
    return redirect(url_for("caja.ver", dia=dia))


# ---------------------------------------------------------------- pagos

def registrar_pago(pid, monto, metodo, presupuesto_id=None, referencia="", fecha=None):
    with db.lote():
        dia = _fecha_caja(fecha)
        opcion(metodo, METODOS, "el método de pago")
        if presupuesto_id:
            p = presupuesto(presupuesto_id)
            if not p or p["paciente_id"] != pid:
                raise ValueError("Ese presupuesto no es de este paciente")
            if p["estado"] != "aceptado":
                raise ValueError("Primero marcá el presupuesto como aceptado")
            if monto > p["saldo"]:
                raise ValueError(f"El pago supera el saldo del presupuesto ({p['saldo']:,} Gs)".replace(",", "."))
        xid = db.insertar("pagos", paciente_id=pid, presupuesto_id=presupuesto_id or None, usuario_id=g.usuario["id"], fecha=dia,
                          creado=ahora(), monto=monto, metodo=metodo, referencia=referencia)
        auditar("pago registrado", pid, f"recibo N.º {xid}: {monto} Gs")
    return xid


@bp.get("/pacientes/<int:pid>/cuenta")
@requiere("presupuestos")
def ver_cuenta(pid):
    p = pacientes.exigir(pid)
    return render_template("cuenta.html", p=p, c=cuenta(pid), ESTADOS=ESTADOS, seccion="cuenta",
                           tratamientos=db.consultar("SELECT * FROM tratamientos WHERE activo=1 ORDER BY nombre"),
                           profs=usuarios.profesionales())


@bp.post("/pacientes/<int:pid>/pagos")
@requiere("presupuestos")
def pagar(pid):
    pacientes.exigir(pid)
    try:
        xid = registrar_pago(pid, guaranies(request.form.get("monto"), minimo=1), request.form.get("metodo"),
                             request.form.get("presupuesto", 0, int), texto("referencia", largo=120), request.form.get("fecha"))
        flash(f"Pago registrado: recibo N.º {xid}.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("caja.ver_cuenta", pid=pid))


@bp.post("/pacientes/<int:pid>/cobro-rapido")
@requiere("presupuestos")
def cobro_rapido(pid):
    """Un tratamiento del día, sin presupuesto previo: queda aceptado y, si se paga algo, con su recibo."""
    pacientes.exigir(pid)
    try:
        precio = guaranies(request.form.get("precio"), "precio", 1)
        pagado = guaranies(request.form.get("pagado"), "pago", 0, False)
        if pagado > precio:
            raise ValueError("El pago no puede ser mayor que el precio")
        with db.lote():
            prof = usuarios.profesional(request.form.get("profesional"))
            prid = db.insertar("presupuestos", paciente_id=pid, profesional_id=prof["id"], fecha=hoy(), estado="aceptado")
            db.insertar("presupuesto_items", presupuesto_id=prid, pieza=texto("pieza", largo=20),
                        descripcion=texto("descripcion", True, "Tratamiento", 200), precio=precio)
            auditar("tratamiento cobrado", pid, f"N.º {prid}: {precio} Gs")
            if pagado:
                registrar_pago(pid, pagado, request.form.get("metodo"), prid)
        flash("Tratamiento registrado." + (" Queda un saldo pendiente." if pagado < precio else " Pagado."), "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("caja.ver_cuenta", pid=pid))


@bp.post("/pagos/<int:xid>/anular")
@requiere("presupuestos")
def anular_pago(xid):
    return redirect(url_for("caja.ver_cuenta", pid=_anular("pagos", xid)["paciente_id"]))


@bp.get("/deudas")
@requiere("presupuestos")
def deudas():
    s = {k: v for k, v in saldos().items() if v > 0}
    ps = pacientes.varios(s)
    filas = sorted(({"p": ps[i], "saldo": v} for i, v in s.items()), key=lambda f: -f["saldo"])
    ultimos = {f["pid"]: f["u"] for f in db.consultar("SELECT paciente_id AS pid, MAX(fecha) AS u FROM pagos WHERE anulado IS NULL GROUP BY 1")}
    return render_template("deudas.html", filas=filas, total=sum(s.values()), ultimos=ultimos)


# ---------------------------------------------------------------- presupuestos

def _items():
    items = []
    listas = [request.form.getlist(c) for c in ("pieza", "descripcion", "cantidad", "precio")]
    for n, (pieza, desc, cantidad, precio) in enumerate(zip(*listas), 1):
        if not desc.strip() and not precio.strip():
            continue
        if not desc.strip():
            raise ValueError(f"Fila {n}: falta el tratamiento")
        cant = guaranies(cantidad or "1", f"cantidad de la fila {n}", 1)
        if cant > 999:
            raise ValueError(f"Fila {n}: la cantidad es demasiado grande")
        items.append((pieza.strip()[:20], desc.strip()[:200], cant, guaranies(precio, f"precio de la fila {n}")))
    if not items:
        raise ValueError("Cargá al menos un tratamiento")
    return items


def _guardar(prid, pid):
    items = _items()
    descuento = guaranies(request.form.get("descuento"), "descuento", 0, False)
    if descuento > sum(i[2] * i[3] for i in items):
        raise ValueError("El descuento no puede ser mayor que el total")
    validez = request.form.get("validez", 30, int)
    if not 1 <= validez <= 365:
        raise ValueError("La validez va de 1 a 365 días")
    notas = texto("notas", largo=2000)
    campos = dict(profesional_id=usuarios.profesional(request.form.get("profesional"))["id"], fecha=leer_fecha(request.form.get("fecha"), hoy()),
                  descuento=descuento, validez_dias=validez, notas=cifrado.cifrar(notas, "presupuestos") if notas else None)
    with db.lote():
        if prid:
            if db.valor("SELECT estado FROM presupuestos WHERE id=?", (prid,)) != "pendiente":
                raise ValueError("Ese presupuesto ya no se puede editar")
            db.ejecutar(f"UPDATE presupuestos SET {', '.join(k + '=?' for k in campos)} WHERE id=?", (*campos.values(), prid))
            db.ejecutar("DELETE FROM presupuesto_items WHERE presupuesto_id=?", (prid,))
        else:
            prid = db.insertar("presupuestos", paciente_id=pid, **campos)
        for pieza, desc, cant, precio in items:
            db.insertar("presupuesto_items", presupuesto_id=prid, pieza=pieza, descripcion=desc, cantidad=cant, precio=precio)
        auditar("presupuesto guardado", pid, f"N.º {prid}")
    return prid


def _form_presupuesto(p, pre):
    if request.method == "POST":
        try:
            prid = _guardar(pre and pre["id"], p["id"])
            flash("Presupuesto guardado.", "ok")
            return redirect(url_for("caja.ver_presupuesto", prid=prid))
        except ValueError as e:
            flash(str(e), "error")
        f = request.form
        items = [dict(zip(("pieza", "descripcion", "cantidad", "precio"), fila)) for fila in
                 zip(*(request.form.getlist(c) for c in ("pieza", "descripcion", "cantidad", "precio")))]
    elif pre:
        f, items = {**pre, "profesional": pre["profesional_id"], "validez": pre["validez_dias"]}, pre["items"]
    else:
        f, items = {"fecha": hoy(), "validez": 30, "profesional": g.usuario["id"] if g.usuario["atiende"] else p["tratante_id"]}, []
    return render_template("presupuesto_form.html", p=p, pre=pre, f=f, items=items, profs=usuarios.profesionales(),
                           tratamientos=db.consultar("SELECT * FROM tratamientos WHERE activo=1 ORDER BY nombre"))


@bp.route("/pacientes/<int:pid>/presupuestos/nuevo", methods=["GET", "POST"])
@requiere("presupuestos")
def nuevo_presupuesto(pid):
    return _form_presupuesto(pacientes.exigir(pid), None)


@bp.route("/presupuestos/<int:prid>/editar", methods=["GET", "POST"])
@requiere("presupuestos")
def editar_presupuesto(prid):
    pre = presupuesto(prid) or abort(404)
    if pre["estado"] != "pendiente":
        flash("Solo se editan los presupuestos pendientes.", "error")
        return redirect(url_for("caja.ver_presupuesto", prid=prid))
    return _form_presupuesto(pacientes.exigir(pre["paciente_id"]), pre)


@bp.get("/presupuestos/<int:prid>")
@requiere("presupuestos")
def ver_presupuesto(prid):
    pre = presupuesto(prid) or abort(404)
    return render_template("presupuesto.html", p=pacientes.exigir(pre["paciente_id"]), pre=pre, ESTADOS=ESTADOS, seccion="cuenta",
                           pagos=db.consultar("SELECT * FROM pagos WHERE presupuesto_id=? ORDER BY id", (prid,)))


@bp.post("/presupuestos/<int:prid>/estado")
@requiere("presupuestos")
def estado_presupuesto(prid):
    nuevo = request.form.get("estado")
    try:
        opcion(nuevo, ESTADOS, "un estado")
        with db.lote():
            pre = presupuesto(prid) or abort(404)
            if nuevo != "aceptado" and pre["pagado"]:
                raise ValueError("Ya tiene pagos: primero hay que anularlos")
            db.ejecutar("UPDATE presupuestos SET estado=? WHERE id=?", (nuevo, prid))
            auditar("estado de presupuesto", pre["paciente_id"], f"N.º {prid}: {ESTADOS[nuevo]}")
        flash(f"Presupuesto {ESTADOS[nuevo].lower()}.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("caja.ver_presupuesto", prid=prid))


# ---------------------------------------------------------------- tratamientos y precios

@bp.route("/tratamientos", methods=["GET", "POST"])
@requiere("presupuestos")
def tratamientos():
    if request.method == "POST":
        if not puede("admin"):
            abort(403)
        try:
            with db.lote():
                for tid in request.form.getlist("id"):
                    db.ejecutar("UPDATE tratamientos SET nombre=?, precio=?, activo=? WHERE id=?",
                                (texto(f"nombre_{tid}", True, "Nombre", 200), guaranies(request.form.get(f"precio_{tid}"), "precio", 0, False),
                                 int(bool(request.form.get(f"activo_{tid}"))), int(tid)))
                if texto("nombre_nuevo"):
                    db.insertar("tratamientos", nombre=texto("nombre_nuevo", largo=200),
                                precio=guaranies(request.form.get("precio_nuevo"), "precio", 0, False))
                auditar("precios editados")
            flash("Precios guardados. Los presupuestos ya hechos no cambian.", "ok")
            return redirect(url_for("caja.tratamientos"))
        except db.ErrorDeIntegridad:
            flash("Hay dos tratamientos con el mismo nombre.", "error")
        except ValueError as e:
            flash(str(e), "error")
    return render_template("tratamientos.html", lista=db.consultar("SELECT * FROM tratamientos ORDER BY activo DESC, nombre"))


# ---------------------------------------------------------------- informes

def informe(desde, hasta, por):
    """Totales entre dos fechas (inclusive), agrupados por día ('dia') o por mes ('mes')."""
    corte = "fecha" if por == "dia" else "substr(fecha, 1, 7)"
    rango = (desde, hasta)
    filas, metodos, categorias = {}, {}, {}

    def sumar(clave, campo, monto):
        filas.setdefault(clave, {"cobros": 0, "otros": 0, "gastos": 0})[campo] += monto

    for f in db.consultar(f"SELECT {corte} AS k, metodo, SUM(monto) AS t FROM pagos WHERE anulado IS NULL AND fecha BETWEEN ? AND ? GROUP BY 1, 2", rango):
        sumar(f["k"], "cobros", f["t"])
        metodos[f["metodo"]] = metodos.get(f["metodo"], 0) + f["t"]
    for f in db.consultar(f"SELECT {corte} AS k, tipo, categoria, metodo, SUM(monto) AS t FROM movimientos WHERE anulado IS NULL "
                          "AND tipo <> 'retiro' AND fecha BETWEEN ? AND ? GROUP BY 1, 2, 3, 4", rango):
        sumar(f["k"], "gastos" if f["tipo"] == "gasto" else "otros", f["t"])
        if f["tipo"] == "gasto":
            categorias[f["categoria"]] = categorias.get(f["categoria"], 0) + f["t"]
        else:
            metodos[f["metodo"]] = metodos.get(f["metodo"], 0) + f["t"]
    medicos = {}

    def de_medico(consulta, campo, params):
        for f in db.consultar(consulta, params):
            medicos.setdefault(f["pid"] or 0, {"citas": 0, "aceptado": 0, "cobrado": 0})[campo] = f["n"]

    de_medico("SELECT profesional_id AS pid, COUNT(*) AS n FROM citas WHERE estado='atendida' AND inicio >= ? AND inicio < ? "
              "GROUP BY 1", "citas", (desde, hasta + " 24"))
    de_medico(f"SELECT p.profesional_id AS pid, SUM({TOTAL}) AS n FROM presupuestos p WHERE p.estado='aceptado' "
              "AND p.fecha BETWEEN ? AND ? GROUP BY 1", "aceptado", rango)
    de_medico("SELECT p.profesional_id AS pid, SUM(x.monto) AS n FROM pagos x LEFT JOIN presupuestos p ON p.id = x.presupuesto_id "
              "WHERE x.anulado IS NULL AND x.fecha BETWEEN ? AND ? GROUP BY 1", "cobrado", rango)
    quienes = {u["id"]: u["nombre"] for u in db.consultar("SELECT id, nombre FROM usuarios")}
    por_medico = sorted(({"nombre": quienes.get(i, "Entregas a cuenta, sin médico"), **v} for i, v in medicos.items()),
                        key=lambda m: -m["cobrado"])
    total = {c: sum(f[c] for f in filas.values()) for c in ("cobros", "otros", "gastos")}
    total["neto"] = total["cobros"] + total["otros"] - total["gastos"]
    citas = {f["estado"]: f["n"] for f in db.consultar("SELECT estado, COUNT(*) AS n FROM citas WHERE inicio >= ? AND inicio < ? GROUP BY 1",
                                                       (desde, hasta + " 24"))}
    return {"filas": dict(sorted(filas.items())), "metodos": dict(sorted(metodos.items(), key=lambda x: -x[1])),
            "categorias": dict(sorted(categorias.items(), key=lambda x: -x[1])), "total": total, "citas": citas, "medicos": por_medico,
            "nuevos": db.valor("SELECT COUNT(*) FROM pacientes WHERE creado BETWEEN ? AND ?", (desde, hasta + " 24"))}


@bp.get("/informes")
@requiere("informes")
def informes():
    h = date.today()
    anio = max(2000, min(2100, request.args.get("anio", h.year, int)))
    mes = request.args.get("mes", h.month, int)     # 0 = todo el año
    if not 0 <= mes <= 12:
        mes = h.month
    if mes:
        desde = date(anio, mes, 1)
        hasta = (desde + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        por, titulo = "dia", f"{MESES[mes - 1].capitalize()} de {anio}"
    else:
        desde, hasta, por, titulo = date(anio, 1, 1), date(anio, 12, 31), "mes", f"Año {anio}"
    r = informe(desde.isoformat(), hasta.isoformat(), por)
    etiqueta = (lambda k: fecha_corta(k)) if mes else (lambda k: MESES[int(k[5:7]) - 1].capitalize())
    if request.args.get("formato") == "csv":
        s = io.StringIO()
        w = csv.writer(s, delimiter=";")
        w.writerow(["Día" if mes else "Mes", "Cobros", "Otros ingresos", "Gastos", "Neto"])
        for k, f in r["filas"].items():
            w.writerow([etiqueta(k), f["cobros"], f["otros"], f["gastos"], f["cobros"] + f["otros"] - f["gastos"]])
        w.writerow(["Total", *(r["total"][c] for c in ("cobros", "otros", "gastos", "neto"))])
        w.writerow([])
        w.writerow(["Médico", "Citas atendidas", "Tratamientos aceptados", "Cobrado"])
        for m in r["medicos"]:
            w.writerow([m["nombre"], m["citas"], m["aceptado"], m["cobrado"]])
        auditar("informe exportado", detalle=titulo)
        return Response("\ufeff" + s.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename=informe-{anio}{f'-{mes:02d}' if mes else ''}.csv"})
    maximo = max([max(f["cobros"] + f["otros"], f["gastos"]) for f in r["filas"].values()] or [1])
    return render_template("informes.html", r=r, anio=anio, mes=mes, titulo=titulo, MESES=MESES, etiqueta=etiqueta, maximo=maximo or 1)
