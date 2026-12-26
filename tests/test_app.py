"""Pruebas de la aplicación completa sobre una base temporal."""
import io
import json
import os
import re
import sqlite3
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import crear_app  # noqa: E402
import agenda  # noqa: E402
import caja  # noqa: E402
import db  # noqa: E402
import odontograma as od  # noqa: E402
import pacientes  # noqa: E402
import pdfs  # noqa: E402

CLAVE, RESPALDO = "molar-azul-2026", "respaldo en papel 77"
HOY = date.today().isoformat()
LUNES = (date.today() + timedelta(days=14 - date.today().weekday())).isoformat()


class Cliente:
    """Cliente que agrega solo el token CSRF."""

    def __init__(self, app, ip="127.0.0.1"):
        self.c = app.test_client()
        self.base = {"environ_base": {"REMOTE_ADDR": ip}}

    def get(self, url, **kw):
        return self.c.get(url, **self.base, **kw)

    def token(self):
        with self.c.session_transaction() as s:
            return s.get("csrf") or s.setdefault("csrf", "prueba")

    def post(self, url, datos=None, **kw):
        kw.setdefault("follow_redirects", True)
        return self.c.post(url, data={"csrf": self.token(), **(datos or {})}, **self.base, **kw)

    def api(self, url, cuerpo):
        return self.c.post(url, json=cuerpo, headers={"X-CSRF-Token": self.token()}, **self.base)


def nueva_app(carpeta):
    return crear_app({"INSTANCIA": str(carpeta), "SECRET_KEY": "x" * 32, "TESTING": True})


def instalar(app):
    c = Cliente(app)
    c.get("/primera-vez")
    r = c.post("/primera-vez", dict(consultorio="Consultorio Odontológico Ramírez", ciudad="Asunción", nombre="Dra. Ana Ramírez",
                                    usuario="ana", clave=CLAVE, repetir=CLAVE, atiende="1", registro="1234", respaldo=RESPALDO,
                                    respaldo_repetir=RESPALDO))
    assert "quedó configurado" in r.text
    return c


@pytest.fixture
def app(tmp_path):
    return nueva_app(tmp_path / "inst")


@pytest.fixture
def ana(app):
    return instalar(app)


def otro(app, ana, usuario, rol, **extra):
    ana.post("/usuarios/nuevo", dict(nombre=usuario.title(), usuario=usuario, clave="provisoria-1", rol=rol, **extra))
    c = Cliente(app, "192.168.1.50")
    c.get("/entrar")
    c.post("/entrar", dict(usuario=usuario, clave="provisoria-1"))
    r = c.post("/mi-cuenta", dict(actual="provisoria-1", nueva="definitiva-22", repetir="definitiva-22"))
    assert "Contraseña cambiada" in r.text
    return c


def paciente(c, nombre="Luz", apellido="Ñandutí", **extra):
    r = c.post("/pacientes/nuevo", dict(nombre=nombre, apellido=apellido, **extra))
    assert "Paciente registrado" in r.text, r.text
    with c.c.application.app_context():
        return max(p["id"] for p in pacientes.todos())


# ---------------------------------------------------------------- seguridad

def test_primera_vez_solo_desde_la_pc(app):
    assert Cliente(app, "192.168.1.9").get("/primera-vez").status_code == 403
    assert Cliente(app).get("/").headers["Location"].endswith("/primera-vez")


def test_todo_exige_ingresar(app, ana):
    pid = paciente(ana)
    anonimo = Cliente(app)
    for regla in app.url_map.iter_rules():
        if regla.endpoint in {"static", "salud", "entrar", "sw", "manifest", "sin_conexion", "conectar", "certificado", "instalar", "restaurar_inicial"}:
            continue
        url = re.sub(r"<(?:int:)?\w+>", str(pid), regla.rule)
        for metodo in regla.methods - {"HEAD", "OPTIONS"}:
            r = anonimo.c.open(url, method=metodo)
            assert r.status_code in (302, 401) and "Ñandutí" not in r.text, (metodo, url, r.status_code)
            assert r.status_code == 401 or "/entrar" in r.headers["Location"]


def test_roles(app, ana):
    pid = paciente(ana, alergias="Penicilina")
    recep = otro(app, ana, "carla", "recepcion")
    odo = otro(app, ana, "beto", "odontologo", atiende="1", registro="99")
    r = recep.get(f"/pacientes/{pid}")
    assert r.status_code == 200 and "Penicilina" not in r.text
    for url in (f"/pacientes/{pid}/odontograma", f"/pacientes/{pid}/medico", f"/pacientes/{pid}/documentos", "/informes", "/usuarios", "/respaldos", "/registro", "/configuracion"):
        assert recep.get(url).status_code == 403, url
    assert "medico" not in recep.get("/api/sincro/datos").json["pacientes"][0]
    assert recep.get("/caja").status_code == 200
    assert "Penicilina" in odo.get(f"/pacientes/{pid}").text
    for url in ("/caja", "/informes", "/usuarios", "/respaldos"):
        assert odo.get(url).status_code == 403, url


def test_csrf_y_bloqueo_por_intentos(app, ana):
    assert ana.c.post("/pacientes/nuevo", data={"nombre": "x", "apellido": "y"}).status_code == 400
    c = Cliente(app)
    c.get("/entrar")
    for _ in range(5):
        assert "incorrectos" in c.post("/entrar", dict(usuario="ana", clave="mala")).text
    assert "Demasiados intentos" in c.post("/entrar", dict(usuario="ana", clave=CLAVE)).text


def test_sesion_se_cierra_por_inactividad_y_al_desactivar(app, ana):
    beto = otro(app, ana, "beto", "odontologo")
    with app.app_context():
        uid = db.valor("SELECT id FROM usuarios WHERE usuario='beto'")
    assert beto.get("/").status_code == 200
    ana.post(f"/usuarios/{uid}", dict(nombre="Beto", rol="odontologo"))       # sin «activo»
    assert "/entrar" in beto.get("/").headers["Location"]
    with ana.c.session_transaction() as s:
        s["visto"] -= 31 * 60
    assert "/entrar" in ana.get("/").headers["Location"]


def test_no_se_puede_quedar_sin_administrador(app, ana):
    assert "al menos un administrador" in ana.post("/usuarios/1", dict(nombre="Ana", rol="recepcion", activo="1")).text


def test_nada_personal_en_claro_en_el_disco(app, ana, tmp_path):
    pid = paciente(ana, "Teodolinda", "Zarratea", cedula="7654321", telefono="0981999888", alergias="Anafilaxia-latex")
    ana.post(f"/pacientes/{pid}/consultas/nueva", dict(diagnostico="Pulpitis-secreta", fecha=HOY))
    ana.post("/agenda/nueva", dict(paciente=pid, profesional=1, dia=LUNES, hora="08:00", minutos=30, recordar=24, motivo="Motivo-reservado"))
    with app.app_context():
        db.conexion().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for archivo in Path(tmp_path / "inst").glob("odonto.db*"):
        crudo = archivo.read_bytes()
        for palabra in ("Teodolinda", "Zarratea", "7.654.321", "7654321", "0981999888", "Anafilaxia", "Pulpitis", "Motivo-reservado"):
            assert palabra.encode() not in crudo, palabra


def test_auditoria(app, ana):
    pid = paciente(ana, telefono="111")
    ana.get(f"/pacientes/{pid}")
    ana.post(f"/pacientes/{pid}/editar", dict(nombre="Luz", apellido="Ñandutí", telefono="222", base=json.dumps({"nombre": "Luz", "apellido": "Ñandutí", "telefono": "111"})))
    t = ana.get(f"/registro?paciente={pid}").text
    assert "Ficha vista" in t and "111 → 222" in t


# ---------------------------------------------------------------- respaldos

def test_respaldo_y_restauracion_en_otra_pc(app, ana, tmp_path):
    pid = paciente(ana, "Original")
    assert "creado y verificado" in ana.post("/respaldos/crear").text
    odr = sorted((tmp_path / "inst" / "respaldos").glob("*.odr"))[-1].read_bytes()
    assert b"SQLite" not in odr and "Original".encode() not in odr
    nueva = nueva_app(tmp_path / "otra")
    c = Cliente(nueva)
    c.get("/primera-vez")
    assert "no es correcta" in c.post("/primera-vez/restaurar", dict(clave="equivocada!!", archivo=(io.BytesIO(odr), "a.odr"))).text
    r = c.post("/primera-vez/restaurar", dict(clave=RESPALDO, archivo=(io.BytesIO(odr), "a.odr")))
    assert "Datos restaurados" in r.text
    assert "Hoy" in c.post("/entrar", dict(usuario="ana", clave=CLAVE)).text
    assert "Original" in c.get(f"/pacientes/{pid}").text
    # el sistema restaurado puede seguir haciendo respaldos
    assert "creado y verificado" in c.post("/respaldos/crear").text


def test_restaurar_guarda_copia_previa(app, ana, tmp_path):
    ana.post("/respaldos/crear")
    carpeta = tmp_path / "inst" / "respaldos"
    odr = next(carpeta.glob("*.odr")).read_bytes()
    paciente(ana, "Posterior")
    r = ana.post("/respaldos/restaurar", dict(clave=RESPALDO, confirmar="restaurar", archivo=(io.BytesIO(odr), "a.odr")))
    assert "Volvé a entrar" in r.text
    assert len(list(carpeta.glob("*.odr"))) == 2
    with app.app_context():
        assert pacientes.todos() == []


def test_archivo_que_no_es_respaldo_no_cambia_nada(app, ana):
    pid = paciente(ana)
    r = ana.post("/respaldos/restaurar", dict(clave=RESPALDO, confirmar="RESTAURAR", archivo=(io.BytesIO(b"cualquier cosa"), "a.odr")))
    assert "no es un respaldo" in r.text and ana.get(f"/pacientes/{pid}").status_code == 200


# ---------------------------------------------------------------- pacientes y odontograma

def test_busqueda_y_cedula_repetida(app, ana):
    paciente(ana, "José", "Núñez", cedula="1234567")
    for q in ("nunez jose", "1.234.567", "1234"):
        assert "Núñez, José" in ana.get("/pacientes", query_string={"q": q}).text, q
    assert "Ya hay un paciente" in ana.post("/pacientes/nuevo", dict(nombre="X", apellido="Y", cedula="1.234.567")).text


def test_dos_equipos_editan_el_mismo_paciente(app, ana):
    pid = paciente(ana, telefono="1", direccion="A")
    viejo = {"nombre": "Luz", "apellido": "Ñandutí", "telefono": "1", "direccion": "A"}
    ana.post(f"/pacientes/{pid}/editar", {**viejo, "telefono": "2", "base": json.dumps(viejo)})
    r = ana.post(f"/pacientes/{pid}/editar", {**viejo, "direccion": "B", "base": json.dumps(viejo)})     # otro campo: se suman
    assert "Datos guardados" in r.text and ">2<" in r.text and ">B<" in r.text
    r = ana.post(f"/pacientes/{pid}/editar", {**viejo, "telefono": "3", "base": json.dumps(viejo)})      # mismo campo: avisa
    assert "cambió en otro equipo" in r.text


def test_consulta_se_corrige_o_anula_pero_no_se_borra(app, ana):
    pid = paciente(ana)
    ana.post(f"/pacientes/{pid}/consultas/nueva", dict(motivo="Dolor", fecha=HOY))
    assert "corregida" in ana.post("/consultas/1/editar", dict(motivo="Dolor en 46")).text
    with app.app_context():
        db.ejecutar("UPDATE consultas SET creado='2020-01-01 10:00:00'")
    assert "mismo día" in ana.post("/consultas/1/editar", dict(motivo="otra cosa")).text
    r = ana.post("/consultas/1/anular", dict(motivo="Paciente equivocado"))
    assert "Dolor en 46" in r.text and "Anulada" in r.text


def test_odontograma(app, ana):
    pid = paciente(ana)
    url = f"/api/pacientes/{pid}/odontograma"
    antes = (date.today() - timedelta(days=10)).isoformat()
    ana.api(url, dict(pieza=16, condicion="caries", superficies=["O", "M"], estado="pendiente", fecha=antes))
    r = ana.api(url, dict(pieza=16, condicion="restauracion", superficies=["O"], estado="realizado")).json
    assert r["estado"]["16"]["sup"] == {"O": {"condicion": "restauracion", "estado": "realizado"}, "M": {"condicion": "caries", "estado": "pendiente"}}
    ana.api(url, dict(pieza=36, condicion="endodoncia"))
    r = ana.api(url, dict(pieza=36, condicion="corona")).json
    assert set(r["estado"]["36"]["pieza"]) == {"endodoncia", "corona"}
    r = ana.api(url, dict(pieza=36, condicion="extraccion", estado="realizado")).json
    assert r["estado"]["36"] == {"sup": {}, "pieza": {"ausente": "realizado"}}
    # estado a una fecha anterior
    r = ana.get(f"{url}?hasta={antes}").json
    assert list(r["estado"]) == ["16"] and r["estado"]["16"]["sup"]["O"]["condicion"] == "caries"
    for malo in (dict(pieza=19, condicion="corona"), dict(pieza=56, condicion="corona"), dict(pieza=16, condicion="caries", superficies=[]),
                 dict(pieza=16, condicion="caries", superficies=["Z"]), dict(pieza="x", condicion="corona")):
        assert ana.api(url, malo).status_code == 400
    assert len(od.PIEZAS) == 52


# ---------------------------------------------------------------- agenda

def cita(c, pid, hora, minutos=30, prof=1, dia=LUNES):
    return c.post("/agenda/nueva", dict(paciente=pid, profesional=prof, dia=dia, hora=hora, minutos=minutos, recordar=24, motivo="Control")).text


def test_no_superpone_citas(app, ana):
    otro(app, ana, "beto", "odontologo", atiende="1")
    pid = paciente(ana)
    assert "Cita agendada" in cita(ana, pid, "09:00", 60)
    assert "se superpone" in cita(ana, pid, "09:30")
    assert "se superpone" in cita(ana, pid, "08:45")
    assert "Cita agendada" in cita(ana, pid, "10:00")               # pegada: no choca
    assert "Cita agendada" in cita(ana, pid, "09:00", prof=2)       # otro profesional
    ana.post("/agenda/1/estado", dict(estado="cancelada"))
    assert "Cita agendada" in cita(ana, pid, "09:15", 30)           # el horario se liberó
    assert "se superpone" in ana.post("/agenda/1/estado", dict(estado="agendada", volver="/agenda")).text


def test_horarios_libres(app, ana):
    pid = paciente(ana)
    cita(ana, pid, "07:30", 60)
    h = ana.get(f"/api/agenda/libres?prof=1&dia={LUNES}&minutos=30").json["horas"]
    assert h[0] == "07:00" and h[1] == "08:30" and "11:30" in h and "11:45" not in h and "14:00" in h
    domingo = (date.fromisoformat(LUNES) + timedelta(days=6)).isoformat()
    assert ana.get(f"/api/agenda/libres?prof=1&dia={domingo}&minutos=30").json == {"horas": [], "atiende": False}


def test_vistas_y_recordatorios(app, ana):
    pid = paciente(ana, telefono="0981 123 456")
    manana = (date.today() + timedelta(days=1)).isoformat()
    cita(ana, pid, "09:00", dia=manana)
    for v in ("dia", "semana", "mes"):
        assert "Luz Ñandutí" in ana.get(f"/agenda?vista={v}&dia={manana}").text, v
    t = ana.get("/agenda/recordatorios").text
    assert "wa.me/595981123456" in t and "mañana a las 09:00" in t
    ana.post("/agenda/1/recordado")
    assert "No hay avisos" in ana.get("/agenda/recordatorios").text


# ---------------------------------------------------------------- caja

def presupuesto(c, pid, aceptar=True):
    r = c.post(f"/pacientes/{pid}/presupuestos/nuevo", dict(profesional=1, fecha=HOY, validez=30, descuento="50.000", pieza=["46", ""],
               descripcion=["Restauración", "Limpieza"], cantidad=["2", "1"], precio=["200.000", "150.000"]))
    assert "500.000 Gs" in r.text
    if aceptar:
        c.post("/presupuestos/1/estado", dict(estado="aceptado"))


def test_presupuesto_pagos_y_saldo(app, ana):
    pid = paciente(ana)
    presupuesto(ana, pid, aceptar=False)
    pagar = lambda monto, **k: ana.post(f"/pacientes/{pid}/pagos", dict(presupuesto=1, monto=monto, metodo="efectivo", **k)).text
    assert "aceptado" in pagar("100.000")
    with app.app_context():
        assert caja.cuenta(pid)["saldo"] == 0
    ana.post("/presupuestos/1/estado", dict(estado="aceptado"))
    assert "Pago registrado" in pagar("200.000")
    assert "supera el saldo" in pagar("300.001")
    with app.app_context():
        assert caja.cuenta(pid)["saldo"] == 300000 and caja.deuda_total() == 300000
    assert "Ya tiene pagos" in ana.post("/presupuestos/1/estado", dict(estado="rechazado")).text
    ana.post("/pagos/1/anular", dict(motivo="Error de carga"))
    with app.app_context():
        assert caja.cuenta(pid)["saldo"] == 500000
    assert "Error de carga" in ana.get(f"/pacientes/{pid}/cuenta").text


def test_caja_cierre_e_informes(app, ana):
    pid = paciente(ana)
    ana.post(f"/pacientes/{pid}/cobro-rapido", dict(descripcion="Consulta", precio="150.000", pagado="100.000", metodo="efectivo", profesional=1))
    mov = lambda tipo, monto, metodo="efectivo": ana.post("/caja/movimiento", dict(tipo=tipo, monto=monto, metodo=metodo, categoria="Laboratorio", descripcion="x"))
    mov("gasto", "30.000")
    mov("gasto", "500.000", "transferencia")
    mov("retiro", "20.000")
    r = ana.post("/caja/cerrar", dict(inicial="10.000", contado="55.000")).text
    assert "60.000 Gs" in r and "Faltan 5.000 Gs" in r
    assert "ya está cerrada" in mov("gasto", "1").text
    assert "ya está cerrada" in ana.post("/pagos/1/anular", dict(motivo="x")).text
    with app.app_context():
        i = caja.informe(HOY, HOY, "dia")
        assert i["total"] == {"cobros": 100000, "otros": 0, "gastos": 530000, "neto": -430000}
        assert caja.resumen_dia((date.today() + timedelta(days=1)).isoformat())["inicial"] == 55000
    for mes in (date.today().month, 0):
        assert "530.000" in ana.get(f"/informes?anio={date.today().year}&mes={mes}").text
    assert "Total;100000;0;530000;-430000" in ana.get(f"/informes?anio={date.today().year}&mes={date.today().month}&formato=csv").text
    ana.post("/caja/reabrir", dict(fecha=HOY))
    assert "registrado" in mov("gasto", "1").text


# ---------------------------------------------------------------- documentos

def test_documentos_pdf(app, ana):
    from pypdf import PdfReader
    pid = paciente(ana, cedula="1234567")
    presupuesto(ana, pid)
    ana.post(f"/pacientes/{pid}/pagos", dict(presupuesto=1, monto="200.000", metodo="efectivo"))
    ana.post(f"/pacientes/{pid}/pagos", dict(presupuesto=1, monto="300.000", metodo="qr"))
    ana.post(f"/pacientes/{pid}/documentos/receta", dict(profesional=1, fecha=HOY, medicamento=["Ibuprofeno 400 mg"], indicacion=["1 cada 8 h por 3 días"]))
    ana.post(f"/pacientes/{pid}/documentos/reposo", dict(profesional=1, fecha="2026-02-27", desde="2026-02-27", dias=3))
    ana.post(f"/pacientes/{pid}/documentos/atencion", dict(profesional=1, fecha=HOY, hora="08:00"))
    ana.post(f"/pacientes/{pid}/documentos/consentimiento", dict(profesional=1, fecha=HOY, procedimiento="Extracción", texto="Acepto."))
    ana.api(f"/api/pacientes/{pid}/odontograma", dict(pieza=46, condicion="caries", superficies=["O"], estado="pendiente"))
    esperado = {"/documentos/1.pdf": ["Ibuprofeno 400 mg", "Reg. Prof. N.º 1234", "Luz Ñandutí", "1.234.567"],
                "/documentos/2.pdf": ["3 (tres) días", "1 de marzo de 2026"], "/documentos/3.pdf": ["a las 08:00"], "/documentos/4.pdf": ["Firma del paciente"],
                "/presupuestos/1.pdf": ["500.000", "quinientos mil"], "/pagos/1.pdf": ["Gs. 300.000", "doscientos mil"], "/pagos/2.pdf": ["Cancelación"],
                f"/pacientes/{pid}/odontograma.pdf": ["Caries", "46"]}
    for url, textos in esperado.items():
        r = ana.get(url)
        assert r.status_code == 200 and r.data[:4] == b"%PDF", url
        hoja = PdfReader(io.BytesIO(r.data)).pages[0]
        assert [round(float(x)) for x in hoja.mediabox[2:]] == [595, 842]
        t = " ".join(hoja.extract_text().split())
        for x in textos:
            assert x in t, (url, x, t)
    ana.post("/documentos/1/anular")
    assert "ANULADO" in PdfReader(io.BytesIO(ana.get("/documentos/1.pdf").data)).pages[0].extract_text()
    r = ana.post(f"/pacientes/{pid}/ficha.pdf", dict(clave="para-el-paciente"))
    lector = PdfReader(io.BytesIO(r.data))
    assert lector.is_encrypted and not lector.decrypt("otra") and lector.decrypt("para-el-paciente")


def test_receta_exige_registro_e_indicacion(app, ana):
    pid = paciente(ana)
    assert "necesita su indicación" in ana.post(f"/pacientes/{pid}/documentos/receta", dict(profesional=1, medicamento=["X"], indicacion=[""])).text
    ana.post("/usuarios/1", dict(nombre="Ana", rol="admin", activo="1", atiende="1", registro=""))
    assert "Falta el número de registro" in ana.post(f"/pacientes/{pid}/documentos/receta", dict(profesional=1, medicamento=["X"], indicacion=["Y"])).text


def test_numeros_en_letras():
    casos = {0: "cero", 1000: "mil", 21000: "veintiún mil", 31000: "treinta y un mil", 100000: "cien mil", 101001: "ciento un mil uno",
             250000: "doscientos cincuenta mil", 1000000: "un millón", 1800500: "un millón ochocientos mil quinientos", 21000000: "veintiún millones",
             999: "novecientos noventa y nueve", 516: "quinientos dieciséis", 1500000: "un millón quinientos mil"}
    for n, t in casos.items():
        assert pdfs.letras(n) == t


# ---------------------------------------------------------------- sin conexión

def op(tipo, **k):
    return {"id": str(uuid.uuid4()), "tipo": tipo, **k}


def enviar(c, *ops):
    return [r["resultado"] for r in c.api("/api/sincro/cambios", {"ops": list(ops)}).json["resultados"]]


def test_sincronizacion_completa_y_sin_duplicar(app, ana):
    pu, cu = str(uuid.uuid4()), str(uuid.uuid4())
    ops = [op("paciente_nuevo", uuid=pu, datos=dict(nombre="Nueva", apellido="Offline", cedula="", nacimiento="")),
           op("cita_nueva", uuid=cu, paciente=pu, datos=dict(profesional=1, dia=LUNES, hora="08:00", minutos=30, motivo="Dolor")),
           op("consulta_nueva", uuid=str(uuid.uuid4()), paciente=pu, datos=dict(fecha=HOY, motivo="Dolor", evolucion="Nota")),
           op("cita_editar", uuid=cu, base={"estado": "agendada"}, datos={"estado": "confirmada"})]
    assert enviar(ana, *ops) == ["ok"] * 4
    assert enviar(ana, *ops) == ["ok"] * 4        # reenvío tras un corte: no duplica
    d = ana.get("/api/sincro/datos").json
    assert len(d["pacientes"]) == 1 and len(d["citas"]) == 1 and d["citas"][0]["estado"] == "confirmada"
    assert len(d["pacientes"][0]["consultas"]) == 1


def test_conflictos(app, ana):
    pid = paciente(ana, telefono="1", direccion="A")
    with app.app_context():
        pu = pacientes.obtener(pid)["uuid"]
    base = {"nombre": "Luz", "apellido": "Ñandutí", "telefono": "1", "direccion": "A"}
    ana.post(f"/pacientes/{pid}/editar", {**base, "telefono": "2", "base": json.dumps(base)})
    assert enviar(ana, op("paciente_editar", uuid=pu, base={"telefono": "1", "direccion": "A"}, datos={"telefono": "9", "direccion": "B"})) == ["conflicto"]
    with app.app_context():
        p = pacientes.obtener(pid)
        assert (p["telefono"], p["direccion"]) == ("2", "B")      # lo que no chocó, entró
    assert "En el dispositivo" in ana.get("/conflictos").text
    ana.post("/conflictos/1", dict(usar="dispositivo"))
    with app.app_context():
        assert pacientes.obtener(pid)["telefono"] == "9"
    # dos equipos agendan el mismo horario
    cita(ana, pid, "09:00")
    assert enviar(ana, op("cita_nueva", uuid=str(uuid.uuid4()), paciente=pu, datos=dict(profesional=1, dia=LUNES, hora="09:15", minutos=30))) == ["conflicto"]
    r = ana.post("/conflictos/2", dict(usar="dispositivo"))
    assert "Agendar cita" in r.text and LUNES in r.text


def test_cita_movida_en_los_dos_lados_no_queda_a_medias(app, ana):
    pid = paciente(ana)
    cita(ana, pid, "09:00")
    with app.app_context():
        cu = db.valor("SELECT uuid FROM citas")
    ana.post("/agenda/1", dict(profesional=1, dia=LUNES, hora="10:00", minutos=30, recordar=24, estado="agendada"))
    otro_dia = (date.fromisoformat(LUNES) + timedelta(days=1)).isoformat()
    assert enviar(ana, op("cita_editar", uuid=cu, base={"dia": LUNES, "hora": "09:00"}, datos={"dia": otro_dia, "hora": "11:00"})) == ["conflicto"]
    with app.app_context():
        assert db.valor("SELECT inicio FROM citas") == f"{LUNES} 10:00"
    ana.post("/conflictos/1", dict(usar="dispositivo"))
    with app.app_context():
        assert db.valor("SELECT inicio FROM citas") == f"{otro_dia} 11:00"


def test_operaciones_invalidas_no_rompen_las_demas(app, ana):
    buena = op("paciente_nuevo", uuid=str(uuid.uuid4()), datos=dict(nombre="A", apellido="B"))
    assert enviar(ana, op("paciente_nuevo", uuid="no", datos={}), op("borrar_todo"), op("cita_nueva", uuid=str(uuid.uuid4()), paciente="x", datos=[1]),
                  op("consulta_nueva", uuid=str(uuid.uuid4()), paciente="x", datos=None), buena) == ["error"] * 4 + ["ok"]


def test_sin_conexion_se_puede_desactivar(app, ana):
    ana.post("/configuracion", dict(consultorio="C", inactividad="30"))
    assert ana.get("/api/sincro/datos").status_code == 403


# ---------------------------------------------------------------- ejemplo, fusión, https

def test_datos_de_ejemplo_se_van_del_todo(app, ana):
    ana.post("/ejemplo/cargar")
    pid = paciente(ana, "Real")
    for url in ("/", "/pacientes", "/agenda", "/caja", "/deudas", "/tratamientos", "/informes", "/usuarios", "/registro", "/respaldos", "/configuracion",
                "/pacientes/1", "/pacientes/1/editar", "/pacientes/1/medico", "/pacientes/1/odontograma", "/pacientes/1/cuenta", "/pacientes/1/documentos",
                "/pacientes/1/consultas/nueva", "/pacientes/1/presupuestos/nuevo", "/presupuestos/1", "/agenda/1", "/agenda/nueva", "/mi-cuenta", "/conectar",
                *(f"/pacientes/1/documentos/{t}" for t in ("receta", "atencion", "reposo", "consentimiento"))):
        assert ana.get(url).status_code == 200, url
    ana.post("/ejemplo/borrar")
    with app.app_context():
        assert [p["id"] for p in pacientes.todos(False)] == [pid]
        for tabla in ("citas", "consultas", "odontograma", "presupuestos", "presupuesto_items", "pagos"):
            assert db.valor(f"SELECT COUNT(*) FROM {tabla}") == 0, tabla


def test_https_con_certificado_propio(app, ana, tmp_path):
    import ssl
    import threading
    import urllib.request
    import red
    crt, key = red.certificado(tmp_path / "inst")
    assert red.certificado(tmp_path / "inst")[0].read_bytes() == crt.read_bytes()       # no lo rehace si sigue sirviendo
    s = red.ServidorSeguro("127.0.0.1", 0, app, str(crt), str(key))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        import socket
        lento = socket.create_connection(("127.0.0.1", s.server_port))                 # un equipo colgado no traba al resto
        ctx = ssl.create_default_context(cafile=str(tmp_path / "inst" / "certificados" / "autoridad.crt"))
        r = urllib.request.urlopen(f"https://127.0.0.1:{s.server_port}/entrar", context=ctx, timeout=10)
        assert r.status == 200 and "Secure" in r.headers["Set-Cookie"]
        with pytest.raises(urllib.error.URLError):
            urllib.request.urlopen(f"https://127.0.0.1:{s.server_port}/salud", timeout=10)   # sin el certificado, no confía
        lento.close()
    finally:
        s.shutdown()


# ---------------------------------------------------------------- varios médicos

def test_varios_medicos(app, ana):
    propio = {"horario_propio": "1", "d0_1a": "15:00", "d0_1b": "18:00"}                 # solo lunes a la tarde
    beto = otro(app, ana, "beto", "odontologo", atiende="1", registro="99", especialidad="Ortodoncia", **propio)
    t = ana.get("/medicos").text
    assert "Beto" in t and "Ortodoncia" in t and "lun de 15:00 a 18:00" in t and "lun a vie de 07:00 a 12:00 y 14:00 a 19:00" in t
    libres = lambda prof: ana.get(f"/api/agenda/libres?prof={prof}&dia={LUNES}&minutos=60").json["horas"]
    assert libres(1)[0] == "07:00" and libres(2)[0] == "15:00" and libres(2)[-1] == "17:00"
    martes = (date.fromisoformat(LUNES) + timedelta(days=1)).isoformat()
    assert ana.get(f"/api/agenda/libres?prof=2&dia={martes}&minutos=60").json == {"horas": [], "atiende": False}

    de_ana, de_beto = paciente(ana, "Una", tratante="1"), paciente(ana, "Otra", tratante="2")
    assert "Una" not in ana.get("/pacientes?medico=2").text and "Otra" in ana.get("/pacientes?medico=2").text
    cita(ana, de_ana, "15:00", prof=1)
    cita(ana, de_beto, "15:00", prof=2)
    t = beto.get(f"/agenda?dia={LUNES}").text                                             # cada médico abre en su agenda
    assert "Otra Ñandutí" in t and "Una Ñandutí" not in t
    assert "Una Ñandutí" in beto.get(f"/agenda?dia={LUNES}&prof=0").text
    for v in ("semana", "mes"):
        assert "Una Ñandutí" in ana.get(f"/agenda?vista={v}&dia={LUNES}").text

    for pid, prof, monto in ((de_ana, 1, "100.000"), (de_beto, 2, "250.000")):
        ana.post(f"/pacientes/{pid}/cobro-rapido", dict(descripcion="X", precio=monto, pagado=monto, metodo="efectivo", profesional=prof))
    ana.post(f"/pacientes/{de_ana}/pagos", dict(presupuesto=0, monto="5.000", metodo="efectivo"))
    with app.app_context():
        assert [(m["nombre"], m["cobrado"]) for m in caja.informe(HOY, HOY, "dia")["medicos"]] == [
            ("Beto", 250000), ("Dra. Ana Ramírez", 100000), ("Entregas a cuenta, sin médico", 5000)]
    assert "Por médico" in ana.get("/informes").text

    # si un médico deja de atender, su historial y sus pacientes se conservan
    ana.post("/usuarios/2", dict(nombre="Beto", rol="odontologo"))
    assert "Beto" in ana.get(f"/pacientes/{de_beto}").text and "Beto" not in ana.get("/medicos").text
    datos = {"nombre": "Otra", "apellido": "Ñandutí", "telefono": "5"}
    assert "Datos guardados" in ana.post(f"/pacientes/{de_beto}/editar", {**datos, "tratante": "2", "base": json.dumps({**datos, "telefono": ""})}).text


def test_actualiza_una_base_de_la_primera_version(tmp_path):
    app = nueva_app(tmp_path / "v1")
    ana = instalar(app)
    pid = paciente(ana)
    with app.app_context():
        db.conexion().execute("ALTER TABLE usuarios DROP COLUMN horario")
        db.conexion().execute("ALTER TABLE pacientes DROP COLUMN tratante_id")
    c = Cliente(nueva_app(tmp_path / "v1"))
    c.get("/entrar")
    c.post("/entrar", dict(usuario="ana", clave=CLAVE))
    assert "Sin asignar" in c.get(f"/pacientes/{pid}").text and "Dra. Ana" in c.get("/medicos").text
