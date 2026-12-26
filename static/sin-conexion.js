// Modo sin conexión: consulta y carga básica con los datos cifrados en este dispositivo.
// La clave sale del PIN (PBKDF2, 600.000 vueltas) y solo vive en memoria mientras la página está abierta.
"use strict";
(() => {
  const $ = (s, r = document) => r.querySelector(s), pantalla = $("#pantalla");
  const el = (n, p = {}, ...h) => { const e = Object.assign(document.createElement(n), p); e.append(...h.filter((x) => x !== null && x !== undefined && x !== "")); return e; };
  const uuid = () => crypto.randomUUID ? crypto.randomUUID() : ([1e7] + -1e3 + -4e3 + -8e3 + -1e11).replace(/[018]/g, (c) => (c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
  const isoLocal = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const hoy = () => isoLocal(new Date()), corta = (f) => f ? f.slice(0, 10).split("-").reverse().join("/") : "";
  const plano = (t) => String(t || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const ESTADOS = { agendada: "Agendada", confirmada: "Confirmada", atendida: "Atendida", cancelada: "Cancelada", ausente: "Ausente" };
  let clave = null, copia = null, cola = [], enLinea = false, sincronizando = false, dia = hoy(), arriba = null, medico = null;

  // ---------- almacenamiento cifrado
  const base = () => new Promise((ok, mal) => { const r = indexedDB.open("odonto", 1); r.onupgradeneeded = () => r.result.createObjectStore("caja"); r.onsuccess = () => ok(r.result); r.onerror = () => mal(r.error); });
  const usar = async (modo, f) => { const db = await base(); try { return await new Promise((ok, mal) => { const t = db.transaction("caja", modo), r = f(t.objectStore("caja")); t.oncomplete = () => ok(r && r.result); t.onerror = t.onabort = () => mal(t.error); }); } finally { db.close(); } };
  const leer = (k) => usar("readonly", (s) => s.get(k));
  const cifrar = async (v) => { const iv = crypto.getRandomValues(new Uint8Array(12)); return { iv, d: await crypto.subtle.encrypt({ name: "AES-GCM", iv }, clave, new TextEncoder().encode(JSON.stringify(v))) }; };
  const descifrar = async (c) => JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: c.iv }, clave, c.d)));
  const derivar = async (pin, sal) => crypto.subtle.deriveKey({ name: "PBKDF2", salt: sal, iterations: 600000, hash: "SHA-256" }, await crypto.subtle.importKey("raw", new TextEncoder().encode(pin), "PBKDF2", false, ["deriveKey"]), { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
  async function guardar(extra = {}) {   // copia y cola se escriben juntas: nunca queda una sin la otra
    const c = await cifrar(copia), q = await cifrar(cola);
    await usar("readwrite", (s) => { s.put(c, "copia"); s.put(q, "cola"); for (const k in extra) s.put(extra[k], k); return null; });
    try { localStorage.setItem("odonto-pendientes", cola.length); } catch { /* */ }
  }
  const decir = (t, tipo = "info") => { const m = $("#mensaje"); m.textContent = t; m.className = "aviso aviso-" + tipo; m.hidden = !t; if (t) m.scrollIntoView({ block: "nearest" }); };

  // ---------- red
  const pedir = async (url, op = {}) => {
    const c = new AbortController(), t = setTimeout(() => c.abort(), 45000);
    try { const r = await fetch(url, { cache: "no-store", ...op, signal: c.signal }); const j = await r.json().catch(() => ({})); if (!r.ok) { const e = new Error(j.mensaje || "El programa respondió con un error."); e.codigo = r.status; throw e; } return j; } finally { clearTimeout(t); }
  };
  async function comprobar() {
    const c = new AbortController(), t = setTimeout(() => c.abort(), 4000);
    const antes = enLinea;
    try { enLinea = (await fetch("/salud", { cache: "no-store", signal: c.signal })).ok; } catch { enLinea = false; } finally { clearTimeout(t); }
    $("#conexion").textContent = enLinea ? "Conectado con el consultorio" : "Sin conexión con el consultorio";
    if (enLinea !== antes) { if (copia && enLinea && cola.length) sincronizar(true); else if (!copia) inicio(); else if (arriba) arriba(); }
  }

  async function sincronizar(auto) {
    if (sincronizando) return; sincronizando = true;
    try {
      const s = await pedir("/api/sincro/sesion");
      if (copia && s.uid !== copia.uid) throw new Error(`Este dispositivo guarda los datos de ${copia.usuario}, pero la sesión abierta es de ${s.usuario}. Entrá con el usuario correcto.`);
      let conflictos = 0;
      while (cola.some((o) => !o.error)) {
        const tanda = cola.filter((o) => !o.error).slice(0, 100);
        const { resultados } = await pedir("/api/sincro/cambios", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": s.csrf }, body: JSON.stringify({ ops: tanda.map(({ texto, ...o }) => o) }) });
        const por = new Map(resultados.map((r) => [r.id, r]));
        conflictos += resultados.filter((r) => r.resultado === "conflicto").length;
        cola = cola.filter((o) => { const r = por.get(o.id); if (!r) return true; if (r.resultado === "error") { o.error = r.mensaje; return true; } return false; });
        await guardar();
        if (!resultados.length) break;
      }
      const nueva = await pedir("/api/sincro/datos");
      copia = nueva; cola.forEach(aplicarLocal); await guardar();
      const malos = cola.length;
      decir(conflictos ? `Enviado. ${conflictos} cambio(s) chocaron con otro equipo: se resuelven en el programa, en «Conflictos».` : malos ? `${malos} cambio(s) no se pudieron aplicar. Revisalos abajo.` : "Todo al día.", conflictos || malos ? "error" : "ok");
    } catch (e) {
      if (e.codigo === 401) decir("La sesión se cerró. Entrá al programa y volvé a esta pantalla para sincronizar. Tus cambios siguen guardados acá.", "info");
      else if (e.codigo) decir(e.message, "error");
      else if (e.name === "TypeError" || e.name === "AbortError") { enLinea = false; if (!auto) decir("No se pudo conectar. Los cambios siguen guardados en este dispositivo.", "info"); }
      else decir(e.message, "error");
    } finally { sincronizando = false; }
    if (copia && arriba) arriba();
  }

  // ---------- operaciones
  function aplicarLocal(o) {   // refleja lo pendiente en la copia para verlo enseguida
    if (o.tipo === "paciente_nuevo" && !copia.pacientes.some((p) => p.uuid === o.uuid)) copia.pacientes.push({ uuid: o.uuid, medico: {}, consultas: [], ...o.datos });
    if (o.tipo === "paciente_editar") Object.assign(copia.pacientes.find((p) => p.uuid === o.uuid) || {}, o.datos);
    if (o.tipo === "cita_nueva" && !copia.citas.some((c) => c.uuid === o.uuid)) copia.citas.push({ uuid: o.uuid, paciente: o.paciente, estado: "agendada", ...o.datos });
    if (o.tipo === "cita_editar") Object.assign(copia.citas.find((c) => c.uuid === o.uuid) || {}, o.datos);
    if (o.tipo === "consulta_nueva") { const p = copia.pacientes.find((x) => x.uuid === o.paciente); if (p) (p.consultas ||= []).unshift({ profesional: copia.usuario, ...o.datos }); }
  }
  async function anotar(o, texto) {
    const op = { id: uuid(), ...o, texto }; cola.push(op); aplicarLocal(op); await guardar();
    decir("Guardado en este dispositivo." + (enLinea ? "" : " Se envía cuando vuelva la conexión."), "ok"); if (enLinea) sincronizar(true);
  }

  // ---------- pantallas
  const campo = (t, n, p = {}, tipo = "input") => el("label", {}, t, el(tipo, { name: n, autocomplete: "off", ...p }));
  const formulario = (campos, boton, f, cancelar) => {
    const b = el("button", { className: "boton", textContent: boton }), x = el("form", {}, ...campos, el("div", { className: "acciones" }, b, cancelar ? el("button", { type: "button", className: "enlace", textContent: "Cancelar", onclick: cancelar }) : null));
    x.addEventListener("submit", async (e) => { e.preventDefault(); b.disabled = true; try { await f(Object.fromEntries(new FormData(x))); } catch (err) { decir(err.message || "No se pudo guardar.", "error"); } b.disabled = false; }); return x;
  };
  const tarjeta = (...h) => el("section", { className: "tarjeta" }, ...h);
  const mostrar = (f, ...h) => { arriba = f; pantalla.replaceChildren(...h.filter(Boolean)); };

  async function inicio() {
    if (copia) return;
    if (!window.isSecureContext || !crypto.subtle) { mostrar(null, tarjeta(el("h1", { textContent: "Falta el certificado" }), el("p", { textContent: "Para trabajar sin conexión, este equipo necesita el certificado del consultorio." }), el("a", { className: "boton", href: "/conectar", textContent: "Ver cómo instalarlo" }))); return; }
    let sal = null; try { sal = await leer("sal"); } catch { decir("Este navegador no permite guardar datos (¿ventana privada?).", "error"); return; }
    if (sal) {
      mostrar(null, tarjeta(el("h1", { textContent: "Trabajar sin conexión" }), el("p", { className: "nota", textContent: "Escribí el PIN de este dispositivo para abrir los datos guardados." }),
        formulario([campo("PIN", "pin", { type: "password", required: true, autofocus: true })], "Abrir", async ({ pin }) => {
          clave = await derivar(pin, sal);
          try { copia = await descifrar(await leer("copia")); cola = await descifrar(await leer("cola")); } catch { clave = copia = null; throw new Error("El PIN no es correcto."); }
          decir(""); agenda(); if (enLinea) sincronizar(true);
        })), enLinea ? el("p", {}, el("a", { href: "/", textContent: "Entrar al programa completo" })) : ayuda(), olvidar());
    } else if (enLinea) {
      mostrar(null, tarjeta(el("h1", { textContent: "Activar el modo sin conexión" }), el("p", { textContent: "Guarda en este dispositivo una copia cifrada de los pacientes y la agenda, para consultarla y cargar datos aunque se corte la red. Hacelo solo en equipos del consultorio." }),
        el("h2", { textContent: "Sin conexión se puede" }), el("ul", {}, ...["Ver pacientes, alergias, últimas consultas y agenda (hasta 60 días)", "Registrar pacientes y corregir sus datos", "Agendar citas y cambiar su estado", "Registrar consultas"].map((t) => el("li", { textContent: t }))),
        el("p", { className: "nota", textContent: "El odontograma, la caja, los presupuestos y los PDF necesitan conexión con la PC del consultorio." }),
        formulario([campo("Elegí un PIN (6 caracteres o más)", "pin", { type: "password", required: true, minLength: 6, autocomplete: "new-password" }), campo("Repetir PIN", "otra", { type: "password", required: true, autocomplete: "new-password" })], "Activar en este dispositivo", async ({ pin, otra }) => {
          if (pin.length < 6 || new Set(pin).size < 3) throw new Error("Elegí un PIN más difícil, de 6 caracteres o más.");
          if (pin !== otra) throw new Error("Los dos PIN no son iguales.");
          let datos; try { datos = await pedir("/api/sincro/datos"); } catch (e) { if (e.codigo === 401) { location.href = "/entrar?siguiente=/sin-conexion"; return; } throw e; }
          const nueva = crypto.getRandomValues(new Uint8Array(16)); clave = await derivar(pin, nueva); copia = datos; cola = [];
          await guardar({ sal: nueva }); navigator.storage?.persist?.(); decir("Listo. Para usarlo sin red, abrí la app como siempre: esta pantalla aparece sola.", "ok"); agenda();
        }, () => (location.href = "/"))));
    } else mostrar(null, tarjeta(el("h1", { textContent: "El programa no responde" }), ayuda(), el("p", { className: "nota", textContent: "Se vuelve a intentar solo cada pocos segundos." })));
  }
  const ayuda = () => el("ul", { className: "pasos" }, el("li", { textContent: "En la PC del consultorio: abrí el acceso directo Odonto Ramirez, o clic derecho en el ícono junto al reloj → Iniciar." }), el("li", { textContent: "En el celular: fijate que esté en el Wi-Fi del consultorio y que la PC esté prendida." }));
  const olvidar = () => el("details", {}, el("summary", { textContent: "Borrar los datos de este dispositivo" }), el("p", { className: "nota", textContent: "Usalo si olvidaste el PIN o el equipo cambia de dueño. Lo que no se haya enviado se pierde." }), el("button", { className: "boton rojo", textContent: "Borrar datos del dispositivo", onclick: async () => {
    if (!confirm("¿Borrar los datos guardados en este dispositivo? Los cambios sin enviar se pierden.")) return;
    await usar("readwrite", (s) => s.clear()); try { localStorage.removeItem("odonto-pendientes"); } catch { /* */ } clave = copia = null; cola = []; decir("Datos borrados de este dispositivo.", "ok"); inicio(); } }));

  function cabecera(activa) {
    const b = (t, k, f) => el("button", { type: "button", textContent: t, className: activa === k ? "activo" : "", onclick: () => { decir(""); f(); } });
    return el("div", {}, el("div", { className: "herramientas" }, el("div", { className: "segmentos" }, b("Agenda", "a", agenda), b("Pacientes", "p", pacientes), b(`Pendientes${cola.length ? ` (${cola.length})` : ""}`, "c", pendientes)), enLinea ? el("a", { className: "boton claro chico", href: "/", textContent: "Programa completo" }) : null),
      el("p", { className: "nota", textContent: `Copia del ${corta(copia.generado)} ${copia.generado.slice(11, 16)}` }));
  }
  const pac = (u) => copia.pacientes.find((p) => p.uuid === u) || { nombre: "(sin datos)", apellido: "" };
  const nombre = (p) => `${p.nombre} ${p.apellido}`.trim();

  function agenda() {
    const mover = (n) => { const d = new Date(dia + "T12:00"); d.setDate(d.getDate() + n); dia = isoLocal(d); agenda(); };
    const profs = copia.profesionales, medicoDe = (id) => profs.find((x) => x.id === +id)?.nombre || "";
    if (medico === null) medico = copia.atiende && profs.length > 1 ? copia.uid : 0;
    const elegir = profs.length > 1 ? el("select", { onchange: (e) => { medico = +e.target.value; agenda(); } }, new Option("Todos los médicos", 0, false, !medico), ...profs.map((x) => new Option(x.nombre, x.id, false, x.id === medico))) : null;
    if (elegir) { elegir.style.cssText = "margin:0 0 .75rem"; elegir.setAttribute("aria-label", "Médico"); }
    const citas = copia.citas.filter((c) => c.dia === dia && (!medico || +c.profesional === medico)).sort((a, b) => a.hora.localeCompare(b.hora));
    const fecha = el("input", { type: "date", value: dia, onchange: (e) => { if (e.target.value) { dia = e.target.value; agenda(); } } }); fecha.style.cssText = "margin:0;width:auto;min-height:36px"; fecha.setAttribute("aria-label", "Día");
    mostrar(agenda, cabecera("a"), el("div", { className: "herramientas" }, el("div", { className: "acciones" }, el("button", { className: "boton claro chico", textContent: "‹", ariaLabel: "Día anterior", onclick: () => mover(-1) }), fecha, el("button", { className: "boton claro chico", textContent: "›", ariaLabel: "Día siguiente", onclick: () => mover(1) })), el("button", { className: "boton chico", textContent: "Agendar cita", onclick: () => elegirPaciente() })), elegir,
      tarjeta(citas.length ? el("ul", { className: "lista" }, ...citas.map((c) => {
        const s = el("select", { onchange: async (e) => { const antes = c.estado; await anotar({ tipo: "cita_editar", uuid: c.uuid, base: { estado: antes }, datos: { estado: e.target.value } }, `Cita de ${nombre(pac(c.paciente))}: ${ESTADOS[e.target.value]}`); agenda(); } }, ...Object.entries(ESTADOS).map(([k, t]) => new Option(t, k, false, k === c.estado)));
        s.style.cssText = "margin:0;width:auto;min-height:38px"; s.setAttribute("aria-label", "Estado");
        return el("li", {}, el("div", { className: "encabezado", style: "margin:0" }, el("span", {}, el("strong", { textContent: `${c.hora} ` }), el("button", { className: "enlace", textContent: nombre(pac(c.paciente)), onclick: () => ficha(c.paciente) }), el("br"), el("span", { className: "nota", textContent: [`${c.minutos} min`, profs.length > 1 && !medico ? medicoDe(c.profesional) : "", c.motivo].filter(Boolean).join(" · ") })), s));
      })) : el("p", { className: "vacio", textContent: "Sin citas este día en la copia guardada." })));
  }
  function buscador(alElegir) {
    const ul = el("ul", { className: "lista" }), i = el("input", { type: "search", placeholder: "Nombre, cédula o teléfono", ariaLabel: "Buscar paciente" });
    const ver = () => {
      const q = plano(i.value).split(/\s+/).filter(Boolean), dig = i.value.replace(/\D/g, "");
      const r = copia.pacientes.filter((p) => q.every((x) => plano(nombre(p)).includes(x)) || (dig.length > 2 && (p.cedula + " " + p.telefono).replace(/[^\d ]/g, "").includes(dig))).sort((a, b) => plano(a.apellido).localeCompare(plano(b.apellido)));
      ul.replaceChildren(...(r.length ? r.slice(0, 60).map((p) => { const b = el("button", { type: "button", className: "enlace", textContent: `${p.apellido}, ${p.nombre}`, onclick: () => alElegir(p.uuid) }); b.style.minHeight = "40px"; return el("li", {}, b, el("span", { className: "nota", textContent: ` ${p.cedula || ""}` })); }) : [el("li", { className: "vacio", textContent: "No hay pacientes que coincidan." })]));
    };
    i.addEventListener("input", ver); ver(); return [el("div", { className: "buscador" }, i), tarjeta(ul)];
  }
  function pacientes() { mostrar(pacientes, cabecera("p"), el("p", {}, el("button", { className: "boton chico", textContent: "Nuevo paciente", onclick: () => formPaciente() })), ...buscador(ficha)); }
  function elegirPaciente() { mostrar(null, cabecera("a"), el("h1", { textContent: "¿Para quién es la cita?" }), el("p", {}, el("button", { className: "enlace", textContent: "Registrar paciente nuevo", onclick: () => formPaciente() })), ...buscador(formCita)); }

  const DATOS = [["cedula", "Cédula"], ["nacimiento", "Nacimiento"], ["telefono", "Teléfono"], ["correo", "Correo"], ["direccion", "Dirección"], ["emergencia_nombre", "Contacto de emergencia"], ["emergencia_telefono", "Teléfono de emergencia"], ["responsable", "Responsable"], ["notas", "Notas"]];
  const MED = [["alergias", "Alergias"], ["antecedentes", "Antecedentes"], ["medicamentos", "Medicamentos"], ["observaciones", "Observaciones"]];
  const CONS = [["motivo", "Motivo"], ["examen", "Examen clínico"], ["diagnostico", "Diagnóstico"], ["plan", "Plan"], ["evolucion", "Evolución"], ["indicaciones", "Indicaciones"], ["control", "Próximo control"]];
  const lista = (def, o) => el("dl", { className: "datos" }, ...def.filter(([k]) => o[k]).flatMap(([k, t]) => [el("dt", { textContent: t }), el("dd", { textContent: ["nacimiento", "control"].includes(k) ? corta(o[k]) : o[k] })]));
  function ficha(u) {
    const p = pac(u), v = () => ficha(u);
    mostrar(v, cabecera("p"), el("h1", { textContent: nombre(p) }), p.medico?.alergias ? el("p", { className: "alerta-medica", textContent: "Alergias: " + p.medico.alergias }) : null,
      el("div", { className: "acciones", style: "margin:.75rem 0 1rem" }, copia.clinica ? el("button", { className: "boton chico", textContent: "Registrar consulta", onclick: () => formConsulta(u) }) : null, el("button", { className: "boton claro chico", textContent: "Agendar cita", onclick: () => formCita(u) }), el("button", { className: "boton claro chico", textContent: "Editar datos", onclick: () => formPaciente(u) })),
      tarjeta(el("h2", { textContent: "Datos personales" }), lista(DATOS, p)), copia.clinica && MED.some(([k]) => p.medico?.[k]) ? tarjeta(el("h2", { textContent: "Ficha médica" }), lista(MED, p.medico)) : null,
      copia.clinica ? tarjeta(el("h2", { textContent: "Últimas consultas" }), ...(p.consultas?.length ? p.consultas.map((c) => el("article", { className: "consulta" }, el("header", {}, el("strong", { textContent: corta(c.fecha) }), el("span", { className: "nota", textContent: c.profesional })), lista(CONS, c))) : [el("p", { className: "nota", textContent: "Sin consultas en la copia." })])) : null);
  }
  function formPaciente(u) {
    const p = u ? pac(u) : {}, D = [["nombre", "Nombre"], ["apellido", "Apellido"], ...DATOS], tipos = { nacimiento: "date", telefono: "tel", emergencia_telefono: "tel", correo: "email" };
    mostrar(null, cabecera("p"), tarjeta(el("h1", { textContent: u ? "Editar datos" : "Nuevo paciente" }), formulario(D.map(([k, t]) => campo(t, k, { value: p[k] || "", type: tipos[k] || "text", required: k === "nombre" || k === "apellido", ...(k === "nacimiento" ? { max: hoy() } : {}) })), "Guardar paciente", async (d) => {
      for (const k in d) d[k] = d[k].trim();
      if (!u) { const id = uuid(); await anotar({ tipo: "paciente_nuevo", uuid: id, datos: d }, "Paciente nuevo: " + nombre(d)); ficha(id); return; }
      const cambios = Object.fromEntries(Object.entries(d).filter(([k, v]) => v !== (p[k] || ""))), b = Object.fromEntries(Object.keys(cambios).map((k) => [k, p[k] || ""]));
      if (Object.keys(cambios).length) await anotar({ tipo: "paciente_editar", uuid: u, base: b, datos: cambios }, "Datos de " + nombre(d)); ficha(u);
    }, () => (u ? ficha(u) : pacientes()))));
  }
  function formCita(u) {
    const profs = copia.profesionales, sel = (t, n, ops, v) => el("label", {}, t, el("select", { name: n }, ...ops.map(([k, x]) => new Option(x, k, false, String(k) === String(v)))));
    mostrar(null, cabecera("a"), tarjeta(el("h1", { textContent: "Agendar cita" }), el("p", { className: "elegido", textContent: nombre(pac(u)) }), formulario([sel("Médico", "profesional", profs.map((x) => [x.id, x.nombre]), medico || copia.uid), campo("Día", "dia", { type: "date", value: dia, required: true }), campo("Hora", "hora", { type: "time", required: true }), sel("Duración", "minutos", [15, 30, 45, 60, 90, 120].map((m) => [m, m + " minutos"]), 30), campo("Motivo", "motivo", { maxLength: 500 })], "Guardar cita", async (d) => {
      const min = (h) => +h.slice(0, 2) * 60 + +h.slice(3, 5), a = min(d.hora), b = a + +d.minutos;
      const choque = copia.citas.find((c) => c.dia === d.dia && String(c.profesional) === d.profesional && !["cancelada", "ausente"].includes(c.estado) && min(c.hora) < b && min(c.hora) + +c.minutos > a);
      if (choque) throw new Error(`Ese horario se superpone con la cita de ${nombre(pac(choque.paciente))} (${choque.hora}).`);
      await anotar({ tipo: "cita_nueva", uuid: uuid(), paciente: u, datos: { ...d, profesional: +d.profesional, minutos: +d.minutos, nota: "" } }, `Cita de ${nombre(pac(u))}, ${corta(d.dia)} ${d.hora}`); dia = d.dia; agenda();
    }, agenda)));
  }
  function formConsulta(u) {
    mostrar(null, cabecera("p"), tarjeta(el("h1", { textContent: "Registrar consulta" }), el("p", { className: "elegido", textContent: nombre(pac(u)) }), formulario([campo("Fecha", "fecha", { type: "date", value: hoy(), max: hoy(), required: true }), ...CONS.map(([k, t]) => k === "control" ? campo(t, k, { type: "date" }) : campo(t, k, {}, "textarea"))], "Guardar consulta", async (d) => {
      if (!CONS.some(([k]) => k !== "control" && d[k].trim())) throw new Error("Escribí al menos un dato de la consulta.");
      await anotar({ tipo: "consulta_nueva", uuid: uuid(), paciente: u, datos: d }, "Consulta de " + nombre(pac(u))); ficha(u);
    }, () => ficha(u))));
  }
  function pendientes() {
    mostrar(pendientes, cabecera("c"), tarjeta(el("h2", { textContent: "Cambios sin enviar" }), cola.length ? el("ul", { className: "lista" }, ...cola.map((o) => el("li", {}, o.texto, o.error ? el("p", { className: "rojo-texto", textContent: o.error }) : null, o.error ? el("div", { className: "acciones" }, el("button", { className: "enlace", textContent: "Reintentar", onclick: () => { delete o.error; sincronizar(); } }), el("button", { className: "enlace rojo", textContent: "Descartar", onclick: async () => { if (confirm("¿Descartar este cambio? No se puede recuperar.")) { cola = cola.filter((x) => x !== o); await guardar(); pendientes(); } } })) : null))) : el("p", { className: "vacio", textContent: "No hay nada pendiente." }),
      el("button", { className: "boton", textContent: "Sincronizar ahora", disabled: !enLinea, onclick: async (e) => { e.target.disabled = true; e.target.textContent = "Sincronizando…"; await sincronizar(); } }), enLinea ? null : el("p", { className: "nota", textContent: "Se habilita cuando haya conexión con el consultorio." })), olvidar());
  }

  // Cerrar la copia si queda abierta y sin uso 10 minutos
  let uso = Date.now(); ["pointerdown", "keydown"].forEach((t) => document.addEventListener(t, () => (uso = Date.now())));
  setInterval(() => { if (copia && Date.now() - uso > 600000) location.reload(); }, 15000);
  window.addEventListener("online", comprobar); window.addEventListener("offline", comprobar); setInterval(comprobar, 8000);
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  comprobar().then(() => { if (!pantalla.children.length) inicio(); });
})();
