"""Pacientes inventados para probar el programa sin usar datos reales."""
from datetime import date, datetime, timedelta

from flask import g

import agenda
import caja
import db
import odontograma as od
import pacientes

GENTE = [("Lucía", "Benítez Ovelar", "4.812.330", 34, "0981 555 101", {"alergias": "Penicilina", "medicamentos": "Ninguno"}),
         ("Marcos", "Giménez", "3.905.118", 47, "0971 555 202", {"antecedentes": "Hipertensión controlada", "medicamentos": "Losartán 50 mg"}),
         ("Sofía", "Acosta Villalba", "6.340.772", 8, "0985 555 303", {}), ("Ramón", "Duarte", "1.227.904", 68, "0961 555 404",
         {"antecedentes": "Diabetes tipo 2", "medicamentos": "Metformina 850 mg"}), ("Paola", "Fretes Ayala", "5.101.246", 25, "0994 555 505", {})]


def cargar():
    h = date.today()
    prof = db.consultar_uno("SELECT id FROM usuarios WHERE atiende=1 AND activo=1 ORDER BY id") or {"id": g.usuario["id"]}
    if not db.valor("SELECT atiende FROM usuarios WHERE id=?", (prof["id"],)):
        db.ejecutar("UPDATE usuarios SET atiende=1 WHERE id=?", (prof["id"],))
    # Si ya hay varios médicos cargados, se reparten los pacientes entre ellos
    todos = [u["id"] for u in db.consultar("SELECT id FROM usuarios WHERE atiende=1 AND activo=1 ORDER BY id")]
    de = [todos[i % len(todos)] for i in range(len(GENTE))]
    with db.lote():
        ids = [pacientes.crear({"nombre": n, "apellido": a, "cedula": c, "nacimiento": h.replace(year=h.year - e, day=min(h.day, 28)).isoformat(),
                                "telefono": t, "emergencia_nombre": "Contacto de ejemplo", "emergencia_telefono": "0981 555 000"}, m or None, ejemplo=1, tratante_id=de[i])
               for i, (n, a, c, e, t, m) in enumerate(GENTE)]
        antes = (h - timedelta(days=40)).isoformat()
        for pieza, cond, sup, est, f in [(16, "restauracion", "OM", "realizado", antes), (26, "caries", "O", "pendiente", antes),
                                         (36, "endodoncia", "", "realizado", antes), (36, "corona", "", "realizado", antes),
                                         (48, "ausente", "", "realizado", antes), (11, "fractura", "O", "pendiente", h.isoformat()),
                                         (46, "caries", "OD", "pendiente", h.isoformat()), (28, "extraccion", "", "pendiente", h.isoformat())]:
            od.registrar(ids[0], pieza, cond, list(sup), est, fecha=f)
        od.registrar(ids[2], 65, "caries", ["O", "M"], "pendiente")
        od.registrar(ids[2], 74, "restauracion", ["O"], "realizado")
        od.registrar(ids[2], 16, "sellador", ["O"], "realizado")
        pacientes.crear_consulta(ids[0], {"motivo": "Dolor al masticar del lado derecho", "examen": "Caries en 46, sensibilidad al frío",
                                          "diagnostico": "Caries dentinaria 46", "plan": "Restauración 46, control de 26",
                                          "evolucion": "Se realizó profilaxis", "indicaciones": "Cepillado con técnica indicada",
                                          "control": (h + timedelta(days=15)).isoformat()}, antes)
        for i, (hora, dur, motivo) in enumerate([("08:00", 30, "Control"), ("08:45", 60, "Restauración 46"), ("10:00", 30, "Sellador"),
                                                 ("15:00", 45, "Prótesis, prueba")]):
            agenda.crear(ids[i], de[i], h.isoformat(), hora, dur, motivo)
        manana = h + timedelta(days=1)
        agenda.crear(ids[4], de[4], manana.isoformat(), "09:00", 40, "Primera consulta")
        for pid, medico, items, pagado in [(ids[0], de[0], [("46", "Restauración compuesta", 250000), ("26", "Restauración simple", 180000)], 200000),
                                   (ids[3], de[3], [("", "Prótesis removible", 1800000)], 900000)]:
            pr = db.insertar("presupuestos", paciente_id=pid, profesional_id=medico, fecha=h.isoformat(), estado="aceptado")
            for pieza, d, precio in items:
                db.insertar("presupuesto_items", presupuesto_id=pr, pieza=pieza, descripcion=d, precio=precio)
            if not db.valor("SELECT COUNT(*) FROM cierres WHERE fecha=?", (h.isoformat(),)):
                caja.registrar_pago(pid, pagado, "efectivo", pr)


def borrar():
    """Borra de verdad solo los pacientes de ejemplo y lo que cuelga de ellos."""
    de = "(SELECT id FROM pacientes WHERE ejemplo = 1)"
    with db.lote():
        db.ejecutar(f"DELETE FROM pagos WHERE paciente_id IN {de}")
        db.ejecutar(f"DELETE FROM presupuesto_items WHERE presupuesto_id IN (SELECT id FROM presupuestos WHERE paciente_id IN {de})")
        for tabla in ("presupuestos", "citas", "consultas", "odontograma", "documentos", "conflictos"):
            db.ejecutar(f"DELETE FROM {tabla} WHERE paciente_id IN {de}")
        db.ejecutar("DELETE FROM pacientes WHERE ejemplo = 1")
