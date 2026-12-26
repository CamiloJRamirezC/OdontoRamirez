// Odontograma interactivo. Tocar un diente lo abre abajo; ahí se eligen las caras y qué registrar.
"use strict";
(() => {
  const D = datosDe("datos-odontograma"), boca = $("#boca"), panel = $("#panel"), histo = $("#historial"), dia = $("#hasta");
  let vista = D.vista, denticion = D.denticion, pieza = null, caras = new Set(), cond = "caries", est = "pendiente", viendo = "";
  const NS = "http://www.w3.org/2000/svg";
  const svg = (n, a) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); return e; };
  const el = (n, p = {}, ...h) => { const e = Object.assign(document.createElement(n), p); e.append(...h); return e; };
  const cuad = (p) => Math.floor(p / 10), superior = (p) => [1, 2, 5, 6].includes(cuad(p)), izq = (p) => [1, 4, 5, 8].includes(cuad(p));
  const FORMAS = { arriba: "0,0 100,0 72,28 28,28", abajo: "0,100 100,100 72,72 28,72", izq: "0,0 28,28 28,72 0,100", der: "100,0 72,28 72,72 100,100", centro: "28,28 72,28 72,72 28,72" };
  const CENTRO = { arriba: [50, 14], abajo: [50, 86], izq: [14, 50], der: [86, 50], centro: [50, 50] };
  const lados = (p) => ({ V: superior(p) ? "arriba" : "abajo", L: superior(p) ? "abajo" : "arriba", M: izq(p) ? "der" : "izq", D: izq(p) ? "izq" : "der", O: "centro" });
  const nombreCara = (p, s) => ({ V: "Vestibular", M: "Mesial", D: "Distal", L: superior(p) ? "Palatina" : "Lingual", O: p % 10 <= 3 ? "Incisal" : "Oclusal" })[s];

  function dibujar(p, grande) {
    const e = vista.estado[p] || { sup: {}, pieza: {} }, s = svg("svg", { viewBox: grande ? "-4 -4 108 108" : "-6 -6 112 112", "aria-hidden": grande ? "false" : "true" });
    for (const [cara, lugar] of Object.entries(lados(p))) {
      const m = e.sup[cara], g = svg("polygon", { points: FORMAS[lugar], class: "cara " + (m ? m.estado : "") + (grande && caras.has(cara) ? " marcada" : "") });
      s.append(g);
      if (grande) {
        g.setAttribute("tabindex", "0"); g.setAttribute("role", "checkbox"); g.setAttribute("aria-checked", caras.has(cara)); g.setAttribute("aria-label", nombreCara(p, cara));
        const alternar = () => { caras.has(cara) ? caras.delete(cara) : caras.add(cara); if (!porCara() && cond !== "sano") cond = "caries"; pintarPanel(cara); };
        g.addEventListener("click", alternar); g.addEventListener("keydown", (ev) => { if (ev.key === " " || ev.key === "Enter") { ev.preventDefault(); alternar(); } });
        const [x, y] = CENTRO[lugar], tx = svg("text", { x, y, class: m ? "sobre" : "" }); tx.textContent = cara === "L" && superior(p) ? "P" : cara; s.append(tx);
      }
    }
    if (grande) [...s.querySelectorAll(".marcada")].forEach((x) => { const t = x.nextSibling; s.append(x, t); });
    for (const [c, estado] of Object.entries(e.pieza)) {
      if (c === "ausente" || c === "extraccion") s.append(svg("path", { d: "M0 0L100 100M100 0L0 100", fill: "none", "stroke-width": 6, class: c === "ausente" ? "m-ausente" : "m-" + estado, "pointer-events": "none" }));
      if (c === "corona") s.append(svg("circle", { cx: 50, cy: 50, r: 55, fill: "none", "stroke-width": 6, class: "m-" + estado, "pointer-events": "none" }));
    }
    return s;
  }
  function resumen(p) {
    const e = vista.estado[p]; if (!e) return [];
    const v = new Map(); Object.entries(e.pieza).forEach(([c, x]) => v.set(c, x)); Object.values(e.sup).forEach((m) => { if (!v.has(m.condicion) || m.estado === "pendiente") v.set(m.condicion, m.estado); });
    return [...v];
  }
  function boton(p) {
    const r = resumen(p), abrev = el("i"), n = el("b", { textContent: p });
    r.slice(0, 3).forEach(([c, e]) => abrev.append(el("span", { className: "t-" + e, textContent: D.condiciones[c][2] }), " "));
    const texto = r.length ? r.map(([c, e]) => D.condiciones[c][0] + " " + D.estados[e].toLowerCase()).join(", ") : "sin registros";
    const b = el("button", { type: "button", className: "diente" + (p === pieza ? " elegida" : ""), title: `${p}: ${texto}` });
    b.setAttribute("aria-label", `Pieza ${p}, ${texto}`);
    b.append(...(superior(p) ? [n, dibujar(p), abrev] : [abrev, dibujar(p), n]));
    b.addEventListener("click", () => { pieza = p; caras = new Set(); pintar(); panel.scrollIntoView({ block: "nearest" }); });
    return b;
  }
  function pintarBoca() {
    const filas = denticion === "permanente" ? D.permanentes : denticion === "temporal" ? D.temporales : [D.permanentes[0], D.temporales[0], D.temporales[1], D.permanentes[1]];
    boca.replaceChildren(...filas.map((f) => {
      const m = f.length / 2, mitad = (x, t) => el("div", {}, el("div", { className: "lado", textContent: t }), el("div", { className: "mitad" }, ...x.map(boton)));
      const a = el("div", { className: "arcada" }, mitad(f.slice(0, m), "Lado derecho del paciente"), mitad(f.slice(m), "Lado izquierdo del paciente"));
      return a;
    }));
    $$("[data-denticion]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.denticion === denticion));
  }
  const porCara = () => cond !== "sano" && D.condiciones[cond][1] === "superficie";
  function pintarPanel(foco) {
    panel.hidden = !pieza; if (!pieza) return;
    const soloVer = !!viendo, actual = vista.estado[pieza], cont = el("div");
    const lista = el("div");
    if (actual) {
      const ul = el("ul", { className: "lista" });
      const item = (txt, e, c, s) => {
        const li = el("li", {}, el("span", { className: "t-" + e, textContent: "● " }), txt + " · " + D.estados[e] + " ");
        if (!soloVer) {
          if (e === "pendiente") li.append(el("button", { type: "button", className: "enlace", textContent: "Marcar realizado", onclick: () => enviar({ condicion: c, superficies: s ? [s] : [], estado: "realizado" }) }), " · ");
          li.append(el("button", { type: "button", className: "enlace rojo", textContent: "Quitar", onclick: () => enviar({ condicion: c, superficies: s ? [s] : [], accion: "quitar" }) }));
        }
        return li;
      };
      Object.entries(actual.pieza).forEach(([c, e]) => ul.append(item(D.condiciones[c][0], e, c)));
      Object.entries(actual.sup).forEach(([s, m]) => ul.append(item(`${D.condiciones[m.condicion][0]}, ${nombreCara(pieza, s).toLowerCase()}`, m.estado, m.condicion, s)));
      lista.append(ul);
    } else lista.append(el("p", { className: "nota", textContent: "Sin registros en esta pieza." }));
    cont.append(el("h2", { textContent: "Pieza " + pieza }), lista);
    if (!soloVer) {
      const chip = (txt, on, f, k) => { const b = el("button", { type: "button", textContent: txt, onclick: f }); b.setAttribute("aria-pressed", on); b.dataset.k = k; return b; };
      const nota = panel.querySelector("[name=nota]")?.value || "", fecha = panel.querySelector("[name=fecha]")?.value || D.hoy;
      const btn = el("button", { type: "button", className: "boton", textContent: "Registrar" });
      const falta = porCara() && !caras.size; btn.disabled = falta;
      btn.addEventListener("click", () => enviar({ condicion: cond, superficies: porCara() || cond === "sano" ? [...caras] : [], estado: est }));
      cont.append(el("h3", { textContent: "Agregar" }),
        el("div", { className: "fichas" }, ...Object.entries(D.condiciones).map(([k, c]) => chip(c[0], cond === k, () => { cond = k; if (["ausente", "implante"].includes(k)) est = "realizado"; pintarPanel(k); }, k)),
          chip("Sano (limpiar)", cond === "sano", () => { cond = "sano"; pintarPanel("sano"); }, "sano")),
        ...(cond === "sano" ? [] : [el("div", { className: "fichas" }, ...Object.entries(D.estados).map(([k, t]) => chip(t, est === k, () => { est = k; pintarPanel(k); }, k)))]),
        el("div", { className: "fila" }, el("label", {}, "Nota (opcional)", el("input", { name: "nota", value: nota, maxLength: 500 })), el("label", {}, "Fecha", el("input", { name: "fecha", type: "date", value: fecha, max: D.hoy }))),
        el("div", { className: "acciones" }, btn, el("span", { className: "nota", textContent: falta ? "Tocá en el dibujo las caras afectadas." : porCara() ? [...caras].map((s) => nombreCara(pieza, s)).join(", ") : cond === "sano" ? (caras.size ? "Se limpian solo las caras elegidas." : "Se limpia toda la pieza.") : "Se aplica a toda la pieza." })));
    }
    panel.replaceChildren(el("div", { className: "dibujo" }, dibujar(pieza, true)), cont);
    if (foco) (panel.querySelector(`[data-k="${foco}"]`) || panel.querySelector(`[aria-label="${nombreCara(pieza, foco)}"]`))?.focus();
  }
  function pintarHistorial() {
    histo.replaceChildren(...vista.historial.filter((h) => !pieza || !$("#solo-pieza").checked || h.pieza === pieza).map((h) => {
      const tr = el("tr");
      [["Fecha", h.fecha.split("-").reverse().join("/")], ["Pieza", h.pieza], ["Registro", h.que + (h.superficies ? ", " + h.superficies : "") + (h.nota ? " — " + h.nota : "")], ["Estado", h.estado], ["Profesional", h.profesional]]
        .forEach(([l, v]) => { const td = el("td", { textContent: v }); td.dataset.l = l; if (l === "Estado" && v) td.className = "t-" + h.clase; tr.append(td); });
      return tr;
    }));
    $("#sin-historial").hidden = !!histo.children.length;
    dia.replaceChildren(new Option("Hoy (actual)", ""), ...vista.fechas.map((f) => new Option("Al " + f.split("-").reverse().join("/"), f)));
    dia.value = viendo;
    $("#imprimir").href = $("#imprimir").dataset.base + (viendo ? "?hasta=" + viendo : "");
    $("#viendo").hidden = !viendo;
  }
  const pintar = () => { pintarBoca(); pintarPanel(); pintarHistorial(); };
  const avisar = (t) => { const a = $("#aviso-odonto"); a.textContent = t; a.hidden = !t; };
  async function enviar(d) {
    const extra = { nota: panel.querySelector("[name=nota]")?.value, fecha: panel.querySelector("[name=fecha]")?.value };
    $$("button", panel).forEach((b) => (b.disabled = true));
    try {
      const r = await fetch(D.url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF }, body: JSON.stringify({ pieza, ...extra, ...d }) });
      if (r.status === 401) { location.reload(); return; }
      const j = await r.json();
      if (!r.ok) avisar(j.mensaje || "No se pudo guardar."); else { vista = j; caras = new Set(); const n = panel.querySelector("[name=nota]"); if (n) n.value = ""; avisar(""); }
    } catch { avisar("No hay conexión con el programa: el cambio no se guardó. Probá de nuevo."); }
    pintar();
  }
  $$("[data-denticion]").forEach((b) => b.addEventListener("click", () => { denticion = b.dataset.denticion; pintar(); }));
  $("#solo-pieza").addEventListener("change", pintarHistorial);
  dia.addEventListener("change", async () => {
    viendo = dia.value;
    try { vista = await fetch(D.url + (viendo ? "?hasta=" + viendo : "")).then((r) => r.json()); } catch { avisar("No hay conexión con el programa."); }
    pintar();
  });
  pintar();
})();
