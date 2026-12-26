// Comportamientos comunes. Se activan con atributos data-* en las plantillas.
"use strict";
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const CSRF = $("meta[name=csrf]")?.content || "";
const datosDe = (id) => JSON.parse(document.getElementById(id).textContent);
const gs = (n) => Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
const num = (t) => parseInt(String(t).replace(/\D/g, "") || "0", 10);

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// Instalar como aplicación
let instalacion = null;
window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); instalacion = e; $$("[data-instalar]").forEach((b) => (b.hidden = false)); });
$$("[data-instalar]").forEach((b) => b.addEventListener("click", async () => {
  if (!instalacion) return;
  instalacion.prompt(); await instalacion.userChoice; instalacion = null; $$("[data-instalar]").forEach((x) => (x.hidden = true));
}));

// Menú en el celular
const lateral = $(".lateral");
$("[data-mas]")?.addEventListener("click", () => {
  lateral.classList.add("abierto");
  const velo = document.createElement("div"); velo.className = "velo"; document.body.append(velo);
  const cerrar = () => { lateral.classList.remove("abierto"); velo.remove(); document.removeEventListener("keydown", tecla); $("[data-mas]").focus(); };
  const tecla = (e) => { if (e.key === "Escape") cerrar(); };
  velo.addEventListener("click", cerrar); document.addEventListener("keydown", tecla); $("a", lateral).focus();
});

document.addEventListener("submit", (e) => {
  const f = e.target;
  if (f.dataset.confirmar && !confirm(f.dataset.confirmar)) { e.preventDefault(); return; }
  if (f.method === "post") { sinGuardar = false; setTimeout(() => $$("button:not([type=button])", f).forEach((b) => (b.disabled = true))); }
});
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });   // no mostrar datos viejos al volver atrás

// Avisar si se sale con algo escrito sin guardar
let sinGuardar = false;
$$("form[data-cuidar]").forEach((f) => f.addEventListener("input", () => (sinGuardar = true)));
window.addEventListener("beforeunload", (e) => { if (sinGuardar) e.preventDefault(); });

// Mientras se escribe, la sesión no se cierra por inactividad
let ultimoPing = Date.now();
document.addEventListener("input", () => {
  if (Date.now() - ultimoPing > 120000 && CSRF) { ultimoPing = Date.now(); fetch("/api/vivo").catch(() => {}); }
});

// Montos con separador de miles
document.addEventListener("input", (e) => {
  if (!e.target.matches("[data-gs]")) return;
  e.target.value = e.target.value.replace(/\D/g, "") ? gs(num(e.target.value)) : "";
});

$$("[data-enviar-al-cambiar]").forEach((x) => x.addEventListener("change", () => x.form.requestSubmit()));

// Mostrar partes del formulario según una opción: data-si="campo=valor1|valor2"
function condicionales() {
  $$("[data-si]").forEach((x) => {
    const [campo, valores] = x.dataset.si.split("="), c = x.closest("form").elements[campo];
    x.hidden = !valores.split("|").includes(c.value);
    $$("input,select", x).forEach((i) => (i.disabled = x.hidden));
  });
}
if ($("[data-si]")) { condicionales(); document.addEventListener("change", condicionales); }

$$("[data-despliega]").forEach((x) => x.addEventListener("change", () => (document.getElementById(x.dataset.despliega).hidden = !x.checked)));

// Buscar paciente mientras se escribe
$$("[data-buscar-paciente]").forEach((input) => {
  const ul = input.closest("div").querySelector(".resultados"), destino = input.dataset.buscarPaciente;
  let t = 0, turno = 0;
  input.addEventListener("input", () => {
    clearTimeout(t);
    t = setTimeout(async () => {
      const q = input.value.trim(), n = ++turno;
      if (q.length < 2) { ul.hidden = true; return; }
      const r = await fetch("/api/pacientes?q=" + encodeURIComponent(q)).then((x) => x.json()).catch(() => null);
      if (!r || n !== turno) return;
      ul.replaceChildren(...(r.pacientes || []).map((p) => {
        const li = document.createElement("li"), a = document.createElement("a"), s = document.createElement("small");
        const u = new URL(destino, location.href); u.searchParams.set("paciente", p.id);
        a.href = u.pathname + u.search; a.textContent = p.nombre + " "; s.className = "nota"; s.textContent = p.cedula || p.telefono; a.append(s); li.append(a); return li;
      }));
      if (!ul.children.length) { const li = document.createElement("li"); li.className = "nota vacio"; li.textContent = "No hay pacientes con ese nombre, cédula o teléfono."; ul.append(li); }
      ul.hidden = false;
    }, 200);
  });
});

// Horarios libres de la agenda
const cita = $("form[data-cita]");
if (cita) {
  const caja = $(".horas-libres", cita), campo = cita.elements;
  let turno = 0;
  const cargar = async () => {
    const n = ++turno, q = new URLSearchParams({ prof: campo.profesional.value, dia: campo.dia.value, minutos: campo.minutos.value, excepto: cita.dataset.cita });
    if (!campo.dia.value) return;
    const r = await fetch("/api/agenda/libres?" + q).then((x) => x.json()).catch(() => null);
    if (!r || n !== turno) return;
    caja.replaceChildren(...(r.horas || []).map((h) => {
      const b = document.createElement("button"); b.type = "button"; b.textContent = h; b.className = h === campo.hora.value ? "activo" : "";
      b.addEventListener("click", () => { campo.hora.value = h; marcar(); }); return b;
    }));
    if (!caja.children.length) caja.textContent = r.mensaje || (r.atiende ? "No queda lugar ese día para esa duración." : "Ese día no hay atención según el horario del consultorio.");
  };
  const marcar = () => $$("button", caja).forEach((b) => b.classList.toggle("activo", b.textContent === campo.hora.value));
  ["profesional", "dia", "minutos"].forEach((c) => campo[c].addEventListener("change", cargar));
  campo.hora.addEventListener("input", marcar);
  cargar();
}

// Renglones de presupuestos y recetas
$$("[data-renglones]").forEach((tabla) => {
  const cuerpo = $("tbody", tabla), modelo = $("template", tabla.parentNode), precios = $("#precios") ? datosDe("precios") : {};
  const agregar = (foco) => { cuerpo.append(modelo.content.cloneNode(true)); if (foco) $("input", cuerpo.lastElementChild).focus(); };
  const total = () => {
    const salida = $("[data-total]"); if (!salida) return;
    let s = 0;
    $$("tr", cuerpo).forEach((tr) => {
      const v = num($("[name=precio]", tr).value) * Math.max(num($("[name=cantidad]", tr).value), 0); s += v;
      $("[data-sub]", tr).textContent = v ? gs(v) : "";
    });
    salida.textContent = gs(Math.max(s - num($("[name=descuento]").value), 0));
  };
  if (!cuerpo.children.length) agregar();
  $("[data-agregar]").addEventListener("click", () => agregar(true));
  cuerpo.addEventListener("click", (e) => { if (e.target.closest("[data-quitar]")) { e.target.closest("tr").remove(); if (!cuerpo.children.length) agregar(); total(); } });
  tabla.closest("form").addEventListener("input", total);
  cuerpo.addEventListener("change", (e) => {
    if (e.target.name !== "descripcion") return;
    const precio = $("[name=precio]", e.target.closest("tr"));
    if (precio && !precio.value && precios[e.target.value]) { precio.value = gs(precios[e.target.value]); total(); }
  });
  total();
});
const rapido = $("[data-rapido]");
if (rapido) {
  const precios = datosDe("precios");
  rapido.elements.descripcion.addEventListener("change", (e) => {
    const v = precios[e.target.value]; if (v && !rapido.elements.precio.value) { rapido.elements.precio.value = rapido.elements.pagado.value = gs(v); }
  });
}
$("[data-diferencia]")?.addEventListener("input", (e) => {
  const f = e.currentTarget, d = num(f.elements.contado.value) - (num(f.elements.inicial.value) + parseInt(f.dataset.diferencia, 10));
  $("[data-esperado]", f).textContent = gs(num(f.elements.inicial.value) + parseInt(f.dataset.diferencia, 10));
  $("[data-dif]", f).textContent = !f.elements.contado.value ? "" : d === 0 ? "Coincide" : (d > 0 ? "Sobran " : "Faltan ") + gs(Math.abs(d)) + " Gs";
});

// Pantalla de espera mientras se actualiza o reinicia
const espera = $("[data-espera]");
if (espera) {
  const { accion, rev, ini } = datosDe("espera"), titulo = $("h1", espera), detalle = $("p", espera), inicio = Date.now();
  let reinicio = accion !== "actualizar";
  const revisar = async () => {
    if (Date.now() - inicio > 180000) { titulo.textContent = "Está tardando más de lo normal"; detalle.textContent = "Revisá el registro: clic derecho en el ícono junto al reloj → Ver registro."; return; }
    try {
      const r = await fetch("/sistema/estado", { cache: "no-store" });
      if (r.ok) {
        const e = await r.json();
        if (!reinicio && e.ultima_revision !== rev && e.actualizacion !== "buscando") {
          detalle.textContent = e.mensaje_actualizacion || "";
          if (e.actualizacion === "aplicada") { titulo.textContent = "Actualización aplicada. Reiniciando…"; reinicio = true; }
          else { titulo.textContent = "Listo"; setTimeout(() => (location.href = "/configuracion#sistema"), 1800); return; }
        }
        if (reinicio && e.servidor === "corriendo" && e.servidor_iniciado && e.servidor_iniciado !== ini) { location.href = "/configuracion#sistema"; return; }
      }
    } catch { /* se está reiniciando */ }
    setTimeout(revisar, 1500);
  };
  setTimeout(revisar, 1500);
}

// Cambios guardados en este dispositivo que todavía no se enviaron
try {
  const n = parseInt(localStorage.getItem("odonto-pendientes") || "0", 10), aviso = $("#pendientes-dispositivo");
  if (n && aviso) { aviso.hidden = false; $("strong", aviso).textContent = n === 1 ? "1 cambio" : n + " cambios"; }
} catch { /* sin almacenamiento */ }
