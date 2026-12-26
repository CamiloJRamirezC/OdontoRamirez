"""Lo que usan todas las pantallas: permisos por rol, auditoría, fechas y fusión de cambios."""
import re
from datetime import date, datetime
from functools import wraps

from flask import abort, g, request

import cifrado
import db
from utils import parse_num

ROLES = {"admin": "Administrador", "odontologo": "Odontólogo", "recepcion": "Recepción"}

# Qué puede hacer cada rol. El administrador puede todo.
PERMISOS = {
    "pacientes": "Ver y cargar datos personales de pacientes",
    "clinica": "Ver y editar ficha médica, consultas y odontograma",
    "agenda": "Ver y editar la agenda",
    "presupuestos": "Presupuestos, pagos y saldos",
    "caja": "Caja diaria, gastos y cierre",
    "documentos": "Recetas, certificados y consentimientos",
    "informes": "Informes mensuales y anuales",
    "admin": "Usuarios, configuración, respaldos y registro de accesos",
}
POR_ROL = {
    "admin": set(PERMISOS),
    "odontologo": {"pacientes", "clinica", "agenda", "presupuestos", "documentos"},
    "recepcion": {"pacientes", "agenda", "presupuestos", "caja"},
}

METODOS = {"efectivo": "Efectivo", "transferencia": "Transferencia", "debito": "Tarjeta de débito",
           "credito": "Tarjeta de crédito", "qr": "QR / billetera", "cheque": "Cheque"}


def puede(permiso):
    return bool(g.get("usuario")) and permiso in POR_ROL.get(g.usuario["rol"], ())


def requiere(*permisos):
    """Exige alguno de los permisos indicados."""
    def decorador(f):
        @wraps(f)
        def envuelta(*a, **kw):
            if not any(puede(p) for p in permisos):
                auditar("acceso denegado", detalle=request.path)
                abort(403)
            return f(*a, **kw)
        return envuelta
    return decorador


def auditar(accion, paciente_id=None, detalle=None, usuario=None):
    """Registro de accesos y modificaciones. El detalle se guarda cifrado."""
    u = usuario or g.get("usuario") or {}
    db.insertar("auditoria", fecha=ahora(), usuario_id=u.get("id"), usuario=u.get("usuario", ""), accion=accion,
                paciente_id=paciente_id, ip=(request.remote_addr or "") if request else "",
                detalle=cifrado.cifrar(detalle, "auditoria") if detalle else None)


# ---------------------------------------------------------------- fechas

def ahora():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hoy():
    return date.today().isoformat()


def leer_fecha(texto, defecto=None, nombre="fecha"):
    if not texto:
        if defecto is not None:
            return defecto
        raise ValueError(f"Falta la {nombre}")
    try:
        f = date.fromisoformat(str(texto))
    except ValueError:
        raise ValueError(f"La {nombre} no es válida")
    if not 1900 <= f.year <= 2100:
        raise ValueError(f"La {nombre} no es válida")
    return f.isoformat()


def fecha_corta(iso):
    """2026-12-26 -> 26/12/2026. Acepta también fecha y hora."""
    if not iso:
        return ""
    partes = str(iso)[:10].split("-")
    return "/".join(reversed(partes)) if len(partes) == 3 else str(iso)


def fecha_hora(iso):
    return f"{fecha_corta(iso)} {str(iso)[11:16]}".strip() if iso else ""


DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre"]


def fecha_larga(iso):
    f = date.fromisoformat(str(iso)[:10])
    return f"{f.day} de {MESES[f.month - 1]} de {f.year}"


def edad(nacimiento, al=None):
    if not nacimiento:
        return None
    n, h = date.fromisoformat(nacimiento), date.fromisoformat(al) if al else date.today()
    return h.year - n.year - ((h.month, h.day) < (n.month, n.day))


def edad_texto(nacimiento):
    a = edad(nacimiento)
    if a is None:
        return ""
    if a >= 2:
        return f"{a} años"
    n, h = date.fromisoformat(nacimiento), date.today()
    meses = (h.year - n.year) * 12 + h.month - n.month - (h.day < n.day)
    return f"{meses} meses"


# ---------------------------------------------------------------- formularios

def texto(campo, obligatorio=False, nombre=None, largo=4000, origen=None):
    v = str((origen if origen is not None else request.form).get(campo) or "").replace("\r\n", "\n").strip()
    if obligatorio and not v:
        raise ValueError(f"Falta completar «{nombre or campo}»")
    if len(v) > largo:
        raise ValueError(f"«{nombre or campo}» es demasiado largo (máximo {largo} caracteres)")
    return v


def guaranies(valor, nombre="monto", minimo=0, obligatorio=True):
    n = parse_num(valor)
    if n is None:
        if obligatorio:
            raise ValueError(f"Falta el {nombre}")
        return 0
    if n != int(n):
        raise ValueError(f"El {nombre} tiene que ser en guaraníes enteros")
    if n < minimo or n > 10 ** 12:
        raise ValueError(f"El {nombre} no es válido")
    return int(n)


def opcion(valor, validas, nombre):
    if valor not in validas:
        raise ValueError(f"Elegí {nombre}")
    return valor


def telefono_wa(telefono):
    """Número para wa.me: 0981 123 456 -> 595981123456."""
    n = re.sub(r"\D", "", telefono or "")
    if str(telefono or "").strip().startswith("+"):
        return n
    if n.startswith("595"):
        return n
    return "595" + n.lstrip("0") if n else ""


def fusionar(actual, base, nuevo):
    """Junta los cambios de dos equipos campo por campo.

    base = lo que se veía al empezar a editar; nuevo = lo que quedó al guardar.
    Devuelve (resultado, conflictos). Solo hay conflicto si los dos cambiaron el MISMO campo a
    valores distintos; en ese caso se conserva el valor actual hasta que alguien decida.
    """
    resultado, conflictos = dict(actual), {}
    for campo, valor in nuevo.items():
        previo, vigente = base.get(campo, ""), actual.get(campo, "")
        if valor == previo or valor == vigente:
            continue
        if vigente == previo:
            resultado[campo] = valor
        else:
            conflictos[campo] = {"actual": vigente, "nuevo": valor}
    return resultado, conflictos
