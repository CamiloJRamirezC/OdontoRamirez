// Permite instalar la app y abrir el modo sin conexión. Siempre intenta la red primero, así las
// actualizaciones se ven al instante. Las páginas con datos de pacientes NUNCA se guardan acá.
const CACHE = "odonto-v1";
const BASICOS = ["/sin-conexion", "/static/estilo.css", "/static/sin-conexion.js", "/static/iconos/icono-192.png",
  "/static/iconos/favicon-32.png", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(BASICOS)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

function conLimite(req, ms) {   // si la PC está apagada el Wi-Fi puede tardar mucho en avisar
  return new Promise((ok, mal) => {
    const t = setTimeout(() => mal(new Error("sin respuesta")), ms);
    fetch(req).then((r) => { clearTimeout(t); ok(r); }, (e) => { clearTimeout(t); mal(e); });
  });
}

self.addEventListener("fetch", (e) => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  const guardable = url.pathname.startsWith("/static/") || BASICOS.includes(url.pathname);
  if (guardable) {
    e.respondWith(conLimite(req, 6000).then((resp) => {
      if (resp.ok) { const copia = resp.clone(); caches.open(CACHE).then((c) => c.put(url.pathname, copia)); }
      return resp;
    }).catch(() => caches.match(url.pathname)));
  } else if (req.mode === "navigate" && !url.pathname.endsWith(".pdf")) {
    e.respondWith(conLimite(req, 8000).catch(() => caches.match("/sin-conexion")));
  }
});
