// Service worker minimal pour la PWA Météo sta-01.
// Met en cache uniquement la coquille (/meteo.html et assets du build).
// Les requêtes /api/ passent toujours par le réseau et ne sont jamais mises en cache.

const CACHE_NAME = "meteo-sta01-shell-v1";
const SHELL_URLS = [
  "/meteo.html",
  "/manifest.webmanifest",
  "/icons/meteo-192.png",
  "/icons/meteo-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_URLS))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== CACHE_NAME)
            .map((key) => caches.delete(key)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // Les données météo (/api/) passent toujours par le réseau, jamais en cache.
  if (url.pathname.startsWith("/api/")) return;

  if (request.mode === "navigate" && url.pathname === "/meteo.html") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
          }
          return response;
        })
        .catch(() => caches.match("/meteo.html")),
    );
    return;
  }

  if (
    url.pathname.startsWith("/assets/") ||
    SHELL_URLS.includes(url.pathname)
  ) {
    event.respondWith(
      caches.match(request).then(
        (cached) =>
          cached ||
          fetch(request).then((response) => {
            if (response.ok) {
              const copy = response.clone();
              caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
            }
            return response;
          }),
      ),
    );
  }
});
