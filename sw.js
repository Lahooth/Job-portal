const CACHE_NAME = "kilck-v1";
const PRECACHE_URLS = [
"/static/manifest.json",
"/static/icons/staticicons192x192.png",
"/static/icons/staticicons512x512.png"
];

self.addEventListener("install", (event) => {
event.waitUntil(
caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS))
);
self.skipWaiting();
});

self.addEventListener("activate", (event) => {
event.waitUntil(
caches.keys().then((keys) =>
  Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
)
);
self.clients.claim();
});

self.addEventListener("fetch", (event) => {
if (event.request.method !== "GET") return;

if (event.request.mode === "navigate") {
event.respondWith(
  fetch(event.request).catch(
    () =>
      new Response(
        `<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>KILCK — Offline</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0d10;color:#f3f4f6;font-family:Inter,system-ui,sans-serif;padding:24px}.box{max-width:460px;background:#12161c;border:1px solid #262d38;border-top:3px solid #d5001c;border-radius:10px;padding:28px}h1{margin:0 0 8px;font-size:24px}p{margin:0 0 18px;color:#9ca3af}button{background:#d5001c;color:#fff;border:0;border-radius:6px;padding:10px 16px;font-weight:700;cursor:pointer}</style></head><body><div class="box"><h1>You are offline</h1><p>KILCK could not reach the jobs server. Reconnect and retry to browse roles or check your application status.</p><button onclick="location.reload()">Retry</button></div></body></html>`,
        { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } }
      )
  )
);
return;
}

if (new URL(event.request.url).pathname.startsWith("/static/")) {
event.respondWith(
  caches.match(event.request).then((cached) => cached || fetch(event.request))
);
}
});
