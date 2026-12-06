/* Service worker dell'accesso remoto: rende l'applicazione installabile e tiene in cache solo
 * l'interfaccia (HTML, script, stili, icone). Dati, sessione e immagini del progetto non vengono
 * mai salvati: senza collegamento al server non si vede nessun valore. */
"use strict";
const CACHE = "scada-remote-v1";
const SHELL = ["/", "/static/app.js", "/static/style.css", "/static/icons/icon.svg", "/static/icons/icon-192.png", "/manifest.webmanifest"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/") || url.pathname === "/ws") return;
  if (!SHELL.includes(url.pathname)) return;
  // prima la rete (versione aggiornata), la cache solo se il server non risponde
  event.respondWith(fetch(event.request).then((response) => {
    if (response.ok) {
      const copy = response.clone();
      caches.open(CACHE).then((cache) => cache.put(event.request, copy));
    }
    return response;
  }).catch(() => caches.match(event.request)));
});
