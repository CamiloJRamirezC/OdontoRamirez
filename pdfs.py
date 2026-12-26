"""Armado de los PDF (A4) con membrete, datos profesionales, fecha y espacio para firma y sello."""
import io
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table,
                                TableStyle)

from comun import fecha_corta, fecha_larga
from odontograma import CONDICIONES, PERMANENTES, TEMPORALES
from utils import gs

TINTA, SUAVE, LINEA, VERDE = (colors.HexColor(c) for c in ("#16302b", "#5c6f6a", "#cfdbd7", "#0f6b5c"))
ROJO, AZUL, GRIS = colors.HexColor("#c62f2f"), colors.HexColor("#1d5fc2"), colors.HexColor("#8a9794")
ANCHO = A4[0] - 40 * mm

E = {
    "normal": ParagraphStyle("normal", fontName="Helvetica", fontSize=11, leading=16, textColor=TINTA),
    "titulo": ParagraphStyle("titulo", fontName="Helvetica-Bold", fontSize=15, leading=20, alignment=TA_CENTER, textColor=TINTA,
                             spaceAfter=5 * mm),
    "seccion": ParagraphStyle("seccion", fontName="Helvetica-Bold", fontSize=11, leading=15, textColor=VERDE, spaceBefore=4 * mm,
                              spaceAfter=1.5 * mm),
    "chico": ParagraphStyle("chico", fontName="Helvetica", fontSize=9, leading=12.5, textColor=SUAVE),
    "celda": ParagraphStyle("celda", fontName="Helvetica", fontSize=10, leading=13, textColor=TINTA),
    "num": ParagraphStyle("num", fontName="Helvetica", fontSize=10, leading=13, textColor=TINTA, alignment=TA_RIGHT),
    "firma": ParagraphStyle("firma", fontName="Helvetica", fontSize=9.5, leading=13, textColor=TINTA, alignment=TA_CENTER),
}
E["just"] = ParagraphStyle("just", parent=E["normal"], alignment=TA_JUSTIFY, spaceAfter=3 * mm)


def t(valor):
    """Texto seguro para el PDF: escapa marcas y reemplaza lo que la tipografía no tiene."""
    return escape(str(valor or "").encode("cp1252", "replace").decode("cp1252")).replace("\n", "<br/>")


def par(texto, estilo="normal"):
    return Paragraph(texto, E[estilo])


# ---------------------------------------------------------------- hoja

def _armar(partes, cons, titulo, anulado=False):
    buf = io.BytesIO()

    def hoja(c, doc):
        c.saveState()
        ancho, alto = A4
        c.setFillColor(VERDE)
        c.rect(20 * mm, alto - 17 * mm, 10 * mm, 1.2 * mm, stroke=0, fill=1)
        c.setFillColor(TINTA)
        c.setFont("Helvetica-Bold", 14)
        c.drawString(20 * mm, alto - 24 * mm, _llano(cons["consultorio"])[:60])
        c.setFont("Helvetica", 9)
        c.setFillColor(SUAVE)
        contacto = " · ".join(x for x in (cons.get("direccion"), cons.get("ciudad"), cons.get("telefono") and "Tel. " + cons["telefono"],
                                          cons.get("correo")) if x)
        c.drawString(20 * mm, alto - 29 * mm, _llano(contacto)[:115])
        c.setStrokeColor(LINEA)
        c.line(20 * mm, alto - 32 * mm, ancho - 20 * mm, alto - 32 * mm)
        c.setFont("Helvetica", 8)
        c.drawString(20 * mm, 10 * mm, _llano(titulo))
        c.drawRightString(ancho - 20 * mm, 10 * mm, f"Página {doc.page}")
        if anulado:
            c.setFillColor(colors.HexColor("#d9534f"), alpha=0.25)
            c.setFont("Helvetica-Bold", 90)
            c.translate(ancho / 2, alto / 2)
            c.rotate(45)
            c.drawCentredString(0, -30, "ANULADO")
        c.restoreState()

    doc = BaseDocTemplate(buf, pagesize=A4, title=titulo, author=cons["consultorio"])
    marco = Frame(20 * mm, 16 * mm, ANCHO, A4[1] - 54 * mm, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates(PageTemplate(id="hoja", frames=[marco], onPage=hoja))
    doc.build(partes)
    return buf.getvalue()


def _llano(x):
    return str(x or "").encode("cp1252", "replace").decode("cp1252")


def _paciente(p):
    datos = [f"<b>Paciente:</b> {t(p['nombre'])}"]
    if p.get("cedula"):
        datos.append(f"<b>C.I.:</b> {t(p['cedula'])}")
    if p.get("edad") is not None:
        datos.append(f"<b>Edad:</b> {p['edad']} años")
    return par(" &nbsp;&nbsp; ".join(datos))


def _firma(prof, extra=None):
    """Bloque de firma y sello; `extra` agrega una segunda firma (paciente o responsable)."""
    def bloque(lineas):
        return [Spacer(1, 22 * mm), Table([[""]], colWidths=[68 * mm], rowHeights=[1], style=[("LINEABOVE", (0, 0), (-1, 0), .7, TINTA)]),
                *(par(x, "firma") for x in lineas if x)]
    derecha = bloque([f"<b>{t(prof['nombre'])}</b>", t(prof.get("especialidad")),
                      f"Reg. Prof. N.º {t(prof['registro'])}" if prof.get("registro") else "", "Firma y sello"])
    tabla = Table([[bloque(extra) if extra else "", derecha]], colWidths=[ANCHO / 2] * 2)
    tabla.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return KeepTogether([Spacer(1, 8 * mm), tabla])


def _lugar(cons, fecha):
    lugar = f"{t(cons['ciudad'])}, " if cons.get("ciudad") else ""
    return Paragraph(f"{lugar}{fecha_larga(fecha)}", ParagraphStyle("f", parent=E["normal"], alignment=TA_RIGHT))


def _tabla(filas, anchos, encabezado=True):
    tb = Table(filas, colWidths=anchos, repeatRows=int(encabezado))
    estilo = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), .5, LINEA), ("TOPPADDING", (0, 0), (-1, -1), 5),
              ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    if encabezado:
        estilo += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf1ef"))]
    tb.setStyle(TableStyle(estilo))
    return tb


# ---------------------------------------------------------------- recetas, certificados, consentimientos

def documento(tipo, numero, fecha, d, anulado=False):
    p, prof, cons = d["paciente"], d["profesional"], d["consultorio"]
    ci = f", con C.I. N.º {t(p['cedula'])}" if p.get("cedula") else ""
    destino = f" a los efectos de ser presentado ante {t(d['destino'])}" if d.get("destino") else " a pedido del interesado"
    if tipo == "receta":
        titulo = f"Receta N.º {numero}"
        partes = [par("RECETA ODONTOLÓGICA", "titulo"), _paciente(p), Spacer(1, 6 * mm),
                  Paragraph("Rp.", ParagraphStyle("rp", parent=E["normal"], fontName="Helvetica-Bold", fontSize=14, leading=20))]
        for i, m in enumerate(d["medicamentos"], 1):
            partes.append(KeepTogether([par(f"<b>{i}. {t(m['medicamento'])}</b>"),
                                        Paragraph(t(m["indicacion"]), ParagraphStyle("i", parent=E["normal"], leftIndent=6 * mm)),
                                        Spacer(1, 4 * mm)]))
        if d.get("indicaciones"):
            partes += [par("Indicaciones", "seccion"), par(t(d["indicaciones"]))]
        partes += [Spacer(1, 6 * mm), _lugar(cons, fecha), _firma(prof)]
    elif tipo == "atencion":
        titulo = f"Certificado de atención N.º {numero}"
        horario = f", de {d['hora']} a {d['hora_fin']} horas" if d.get("hora") and d.get("hora_fin") else (f", a las {d['hora']} horas" if d.get("hora") else "")
        motivo = f" por {t(d['motivo'])}" if d.get("motivo") else ""
        partes = [par("CERTIFICADO DE ATENCIÓN ODONTOLÓGICA", "titulo"), Spacer(1, 6 * mm),
                  par(f"Certifico que <b>{t(p['nombre'])}</b>{ci}, recibió atención odontológica en este consultorio el día "
                      f"{fecha_larga(fecha)}{horario}{motivo}.", "just"),
                  par(f"Se extiende el presente certificado{destino}.", "just"), Spacer(1, 6 * mm), _lugar(cons, fecha), _firma(prof)]
    elif tipo == "reposo":
        titulo = f"Certificado de reposo N.º {numero}"
        n = d["dias"]
        dias = f"{n} ({letras(n)}) {'día' if n == 1 else 'días'}"
        periodo = f"el día {fecha_larga(d['desde'])}" if n == 1 else f"desde el {fecha_larga(d['desde'])} hasta el {fecha_larga(d['hasta'])}, ambos inclusive"
        motivo = f" por {t(d['motivo'])}" if d.get("motivo") else ""
        partes = [par("CERTIFICADO DE REPOSO", "titulo"), Spacer(1, 6 * mm),
                  par(f"Certifico que <b>{t(p['nombre'])}</b>{ci}, fue atendido/a en este consultorio{motivo} y debe guardar reposo por "
                      f"<b>{dias}</b>, {periodo}.", "just"),
                  par(f"Se extiende el presente certificado{destino}.", "just"), Spacer(1, 6 * mm), _lugar(cons, fecha), _firma(prof)]
    else:
        titulo = f"Consentimiento informado N.º {numero}"
        pieza = f" &nbsp;&nbsp; <b>Pieza/s:</b> {t(d['pieza'])}" if d.get("pieza") else ""
        partes = [par("CONSENTIMIENTO INFORMADO", "titulo"), _paciente(p), par(f"<b>Procedimiento:</b> {t(d['procedimiento'])}{pieza}"),
                  Spacer(1, 4 * mm)]
        partes += [par(t(x), "just") for x in d["texto"].split("\n\n") if x.strip()]
        partes.append(par(f"Autorizo a {t(prof['nombre'])} a realizar el procedimiento indicado.", "just"))
        firmante = d.get("firmante")
        partes += [_lugar(cons, fecha), _firma(prof, [f"<b>{t(firmante or p['nombre'])}</b>", f"Responsable de {t(p['nombre'])}" if firmante
                                                     else (f"C.I. {t(p['cedula'])}" if p.get("cedula") else ""),
                                                     "Firma del responsable / C.I." if firmante else "Firma del paciente"])]
    return _armar(partes, cons, titulo, anulado)


# ---------------------------------------------------------------- presupuestos y recibos

def presupuesto(pre, p, cons, prof):
    filas = [[par(f"<b>{x}</b>", e) for x, e in (("Pieza", "celda"), ("Tratamiento", "celda"), ("Cant.", "num"), ("Precio Gs.", "num"),
                                                 ("Subtotal Gs.", "num"))]]
    for i in pre["items"]:
        filas.append([par(t(i["pieza"]), "celda"), par(t(i["descripcion"]), "celda"), par(str(i["cantidad"]), "num"),
                      par(gs(i["precio"]), "num"), par(gs(i["precio"] * i["cantidad"]), "num")])
    if pre["descuento"]:
        filas.append(["", par("Subtotal", "celda"), "", "", par(gs(pre["subtotal"]), "num")])
        filas.append(["", par("Descuento", "celda"), "", "", par("-" + gs(pre["descuento"]), "num")])
    filas.append(["", par("<b>TOTAL</b>", "celda"), "", "", par(f"<b>{gs(pre['total'])}</b>", "num")])
    partes = [par(f"PRESUPUESTO N.º {pre['id']}", "titulo"), _paciente(p),
              par(f"<b>Fecha:</b> {fecha_corta(pre['fecha'])} &nbsp;&nbsp; <b>Válido hasta:</b> {fecha_corta(pre['vence'])}"), Spacer(1, 5 * mm),
              _tabla(filas, [20 * mm, ANCHO - 105 * mm, 15 * mm, 33 * mm, 37 * mm]), Spacer(1, 3 * mm),
              par(f"Son guaraníes {letras(pre['total'])}.", "chico")]
    if pre["notas"]:
        partes += [par("Observaciones", "seccion"), par(t(pre["notas"]))]
    partes += [Spacer(1, 3 * mm), par("Los precios pueden cambiar si durante el tratamiento aparece una necesidad distinta; en ese caso se "
                                      "informa antes de continuar.", "chico"),
               _firma(prof, [f"<b>{t(p['nombre'])}</b>", "Conformidad del paciente"])]
    return _armar(partes, cons, f"Presupuesto N.º {pre['id']}")


def recibo(x, metodo, pre, saldo, p, cons):
    concepto = f"Pago a cuenta del presupuesto N.º {pre['id']}" if pre else "Entrega a cuenta de tratamientos odontológicos"
    if pre and saldo <= 0:
        concepto = f"Cancelación del presupuesto N.º {pre['id']}"
    if pre and len(pre["items"]) == 1:
        concepto += f": {pre['items'][0]['descripcion']}"
    filas = [[par("Recibí de", "celda"), par(f"<b>{t(p['nombre'])}</b>" + (f" · C.I. {t(p['cedula'])}" if p.get("cedula") else ""), "celda")],
             [par("La suma de", "celda"), par(f"<b>Gs. {gs(x['monto'])}</b> (guaraníes {letras(x['monto'])})", "celda")],
             [par("En concepto de", "celda"), par(t(concepto), "celda")],
             [par("Forma de pago", "celda"), par(t(metodo + (f" · {x['referencia']}" if x["referencia"] else "")), "celda")]]
    if pre:
        filas.append([par("Saldo pendiente", "celda"), par(f"Gs. {gs(max(saldo, 0))}", "celda")])
    partes = [par(f"RECIBO DE PAGO N.º {x['id']}", "titulo"), _lugar(cons, x["fecha"]), Spacer(1, 4 * mm),
              _tabla(filas, [38 * mm, ANCHO - 38 * mm], False),
              _firma({"nombre": x["cobrador"], "registro": "", "especialidad": ""}), Spacer(1, 6 * mm),
              par("Comprobante interno de pago. No reemplaza a la factura legal.", "chico")]
    return _armar(partes, cons, f"Recibo N.º {x['id']}", bool(x["anulado"]))


UNIDADES = ("cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciséis diecisiete dieciocho "
            "diecinueve veinte veintiuno veintidós veintitrés veinticuatro veinticinco veintiséis veintisiete veintiocho veintinueve").split()
DECENAS = "  treinta cuarenta cincuenta sesenta setenta ochenta noventa".split(" ")
CENTENAS = " ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos".split(" ")


def letras(n):
    n = int(n)
    if n < 30:
        return UNIDADES[n]
    if n < 100:
        return DECENAS[n // 10 - 1] + (f" y {UNIDADES[n % 10]}" if n % 10 else "")
    if n < 1000:
        return "cien" if n == 100 else CENTENAS[n // 100] + (f" {letras(n % 100)}" if n % 100 else "")

    def apocope(x):   # veintiuno mil -> veintiún mil
        s = letras(x)
        return s[:-9] + "veintiún" if s.endswith("veintiuno") else (s[:-1] if s.endswith("uno") else s)
    if n < 10 ** 6:
        miles = "mil" if n // 1000 == 1 else f"{apocope(n // 1000)} mil"
        return miles + (f" {letras(n % 1000)}" if n % 1000 else "")
    if n < 10 ** 12:
        m = n // 10 ** 6
        return ("un millón" if m == 1 else f"{apocope(m)} millones") + (f" {letras(n % 10 ** 6)}" if n % 10 ** 6 else "")
    b = n // 10 ** 12
    return ("un billón" if b == 1 else f"{apocope(b)} billones") + (f" {letras(n % 10 ** 12)}" if n % 10 ** 12 else "")


# ---------------------------------------------------------------- odontograma

class Boca(Flowable):
    """Dibuja las dos denticiones con sus superficies. Rojo = a tratar, azul = realizado."""

    def __init__(self, estado):
        super().__init__()
        self.estado = estado
        self.width, self.height = ANCHO, 118 * mm

    def draw(self):
        filas = [PERMANENTES[0], TEMPORALES[0], TEMPORALES[1], PERMANENTES[1]]
        paso = ANCHO / 16.6
        for n, fila in enumerate(filas):
            y = self.height - (n + 1) * 28 * mm
            inicio = (ANCHO - paso * len(fila) - 4 * mm) / 2
            for i, pieza in enumerate(fila):
                x = inicio + i * paso + (4 * mm if i >= len(fila) / 2 else 0)
                self._pieza(x, y, paso - 1.6 * mm, pieza, n < 2)
        c = self.canv
        c.setStrokeColor(LINEA)
        c.line(ANCHO / 2, self.height - 2 * mm, ANCHO / 2, 2 * mm)

    def _pieza(self, x, y, s, pieza, superior):
        c = self.canv
        d = self.estado.get(pieza, {"sup": {}, "pieza": {}})
        izquierda = pieza // 10 in (1, 4, 5, 8)     # lado derecho del paciente: mesial mira al centro
        q = s * .28
        V, L = ("arriba", "abajo") if superior else ("abajo", "arriba")
        lado = {"V": V, "L": L, "M": "der" if izquierda else "izq", "D": "izq" if izquierda else "der", "O": "centro"}
        forma = {"arriba": [(x, y + s), (x + s, y + s), (x + s - q, y + s - q), (x + q, y + s - q)],
                 "abajo": [(x, y), (x + s, y), (x + s - q, y + q), (x + q, y + q)],
                 "izq": [(x, y), (x, y + s), (x + q, y + s - q), (x + q, y + q)],
                 "der": [(x + s, y), (x + s, y + s), (x + s - q, y + s - q), (x + s - q, y + q)],
                 "centro": [(x + q, y + q), (x + s - q, y + q), (x + s - q, y + s - q), (x + q, y + s - q)]}
        c.setLineWidth(.6)
        for sup, donde in lado.items():
            marca = d["sup"].get(sup)
            c.setFillColor(colors.white if not marca else (ROJO if marca["estado"] == "pendiente" else AZUL))
            c.setStrokeColor(GRIS)
            camino = c.beginPath()
            puntos = forma[donde]
            camino.moveTo(*puntos[0])
            for pt in puntos[1:]:
                camino.lineTo(*pt)
            camino.close()
            c.drawPath(camino, fill=1, stroke=1)
        c.setFillColor(TINTA)
        c.setFont("Helvetica-Bold", 7.5)
        c.drawCentredString(x + s / 2, y + s + 2 if superior else y - 8, str(pieza))
        c.setLineWidth(1.3)
        abrev = []
        for cond, est in d["pieza"].items():
            c.setStrokeColor(ROJO if est == "pendiente" else AZUL)
            if cond in ("ausente", "extraccion"):
                if cond == "ausente":
                    c.setStrokeColor(TINTA)
                c.line(x, y, x + s, y + s)
                c.line(x, y + s, x + s, y)
            elif cond == "corona":
                c.circle(x + s / 2, y + s / 2, s * .62, fill=0)
            abrev.append((CONDICIONES[cond][2], est))
        for marca in d["sup"].values():
            a = (CONDICIONES[marca["condicion"]][2], marca["estado"])
            if a not in abrev:
                abrev.append(a)
        c.setFont("Helvetica-Bold", 6)
        for i, (a, est) in enumerate(abrev[:4]):
            c.setFillColor(ROJO if est == "pendiente" else AZUL)
            yy = y - 8 - (i // 2) * 7 if superior else y + s + 3 + (i // 2) * 7
            c.drawCentredString(x + s * (.25 if i % 2 == 0 and len(abrev) > 1 else (.5 if len(abrev) == 1 else .78)), yy, a)


def _odontograma(estado, historial, limite=None):
    leyenda = " · ".join(f"<b>{a}</b> {n}" for n, _, a in CONDICIONES.values())
    partes = [Boca(estado), par('<font color="#c62f2f"><b>Rojo:</b></font> a tratar &nbsp; <font color="#1d5fc2"><b>Azul:</b></font> realizado o '
                                f"existente &nbsp; <b>X:</b> ausente o a extraer &nbsp; <b>Círculo:</b> corona<br/>{leyenda}", "chico")]
    if historial:
        filas = [[par(f"<b>{x}</b>", "celda") for x in ("Fecha", "Pieza", "Registro", "Profesional")]]
        for h in historial[:limite]:
            detalle = t(h["que"]) + (f" ({t(h['superficies'])})" if h["superficies"] else "") + (f" · {h['estado']}" if h["estado"] else "")
            filas.append([par(fecha_corta(h["fecha"]), "celda"), par(str(h["pieza"]), "celda"),
                          par(detalle + (f"<br/>{t(h['nota'])}" if h["nota"] else ""), "celda"), par(t(h["profesional"]), "celda")])
        partes += [par("Historial", "seccion"), _tabla(filas, [24 * mm, 16 * mm, ANCHO - 80 * mm, 40 * mm])]
    return partes


def odontograma(estado, historial, fecha, p, cons):
    return _armar([par("ODONTOGRAMA", "titulo"), _paciente(p), par(f"<b>Estado al:</b> {fecha_corta(fecha)}"), Spacer(1, 4 * mm),
                   *_odontograma(estado, historial)], cons, f"Odontograma · {p['nombre']}")


# ---------------------------------------------------------------- historia clínica completa

def ficha(p, consultas, estado, historial, cons, clave):
    from pacientes import CONSULTA, MEDICOS, PERSONALES
    filas = [[par(n, "celda"), par(t(fecha_corta(p[k]) if k == "nacimiento" else p[k]), "celda")] for k, n in PERSONALES.items() if p[k]]
    partes = [par("HISTORIA CLÍNICA ODONTOLÓGICA", "titulo"), _tabla(filas, [55 * mm, ANCHO - 55 * mm], False), par("Ficha médica", "seccion")]
    partes += [par(f"<b>{n}:</b> {t(p['medico'][k]) or 'Sin datos'}") for k, n in MEDICOS.items()]
    partes.append(par("Consultas", "seccion"))
    for c in consultas:
        partes.append(par(f"<b>{fecha_corta(c['fecha'])}</b> · {t(c['profesional'])}" + (" · <b>ANULADA</b>" if c["anulada"] else "")))
        partes += [par(f"<b>{n}:</b> {t(fecha_corta(c['d'][k]) if k == 'control' else c['d'][k])}", "celda") for k, n in CONSULTA.items() if c["d"][k]]
        partes.append(Spacer(1, 3 * mm))
    if not consultas:
        partes.append(par("Sin consultas registradas."))
    partes += [par("Odontograma", "seccion"), *_odontograma(estado, historial),
               Spacer(1, 4 * mm), par(f"Copia emitida el {fecha_corta(date.today().isoformat())}.", "chico")]
    return proteger(_armar(partes, cons, f"Historia clínica · {p['completo']}"), clave)


def proteger(pdf, clave):
    """Cifra el PDF con contraseña (AES-256)."""
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    w.encrypt(clave, algorithm="AES-256")
    salida = io.BytesIO()
    w.write(salida)
    return salida.getvalue()
